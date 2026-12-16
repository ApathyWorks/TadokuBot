"""Tests for the alerts cog (the /alerts command group + the scheduler).

The weekly workflow uses the loopback Tadoku server and real PNG renderer.
The other scheduler tests stub card builders to exercise timing, command
settings, API retries and Discord channel failures with a fixed clock.
"""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import discord
import pytest

import cogs.alerts as alerts_cog
import cogs.leaderboard as leaderboard_cog
import lib.config_store as config_store
import lib.leaderboard_card as leaderboard_card
import lib.tadoku_client as tadoku_client
from tests.conftest import make_interaction

CONTEST = {"id": "c1", "title": "2026 Round 4"}
CARD = leaderboard_card.LeaderboardCard(title="wrap", entries=[], footer="")


def _fake_channel(cid=555, mention="#general", can_send=True):
    perms = SimpleNamespace(send_messages=can_send)
    return SimpleNamespace(
        id=cid, mention=mention, send=AsyncMock(), permissions_for=lambda member: perms
    )


def _bot_with_channel(channel):
    """A minimal bot whose get_channel returns ``channel`` for its own id."""
    bot = SimpleNamespace(session=AsyncMock())
    bot.get_channel = lambda cid, ch=channel: ch if (ch is not None and cid == ch.id) else None
    bot.fetch_channel = AsyncMock()
    return bot


def _http_error():
    """A discord.HTTPException instance for exercising the error branches."""
    return discord.HTTPException(SimpleNamespace(status=503, reason="err"), "boom")


@pytest.fixture
def rendered(monkeypatch):
    renderer = AsyncMock(wraps=leaderboard_card.render)
    monkeypatch.setattr(leaderboard_card, "render", renderer)
    return renderer


@pytest.fixture
def patched_card(monkeypatch):
    """Make build_period_leaderboard_card return a ready card by default."""
    builder = AsyncMock(return_value=(CONTEST, CARD))
    monkeypatch.setattr(leaderboard_cog, "build_period_leaderboard_card", builder)
    return builder


# ---------------------------------------------------------------------------
# _period_key / _window_for
# ---------------------------------------------------------------------------


def test_period_key_weekly_uses_iso_year_week():
    now = datetime(2026, 7, 1, 12, tzinfo=timezone.utc)
    iso = now.isocalendar()
    assert alerts_cog._period_key("weekly", now) == [iso[0], iso[1]]


def test_period_key_monthly_uses_year_month():
    now = datetime(2026, 7, 15, tzinfo=timezone.utc)
    assert alerts_cog._period_key("monthly", now) == [2026, 7]


def test_period_key_yearly_uses_year():
    now = datetime(2026, 12, 31, 23, tzinfo=timezone.utc)
    assert alerts_cog._period_key("yearly", now) == [2026]


def test_late_weekly_recap_across_new_year():
    now = datetime(2027, 1, 6, 16, 35, tzinfo=timezone.utc)
    cutoff, until, title, _ = alerts_cog._window_for("weekly", now)
    assert cutoff == datetime(2026, 12, 28, tzinfo=timezone.utc)
    assert until == datetime(2027, 1, 4, tzinfo=timezone.utc)
    assert title == "28 Dec 2026 – 03 Jan 2027"


def test_window_for_monthly_is_the_previous_month():
    now = datetime(2026, 7, 1, 0, 30, tzinfo=timezone.utc)
    cutoff, until, title, phrase = alerts_cog._window_for("monthly", now)

    assert cutoff == datetime(2026, 6, 1, tzinfo=timezone.utc)
    assert until == datetime(2026, 7, 1, tzinfo=timezone.utc)
    assert title == "June 2026"
    assert phrase == "June 2026"


def test_window_for_monthly_in_january_rolls_back_to_december():
    now = datetime(2026, 1, 5, tzinfo=timezone.utc)
    cutoff, until, title, _ = alerts_cog._window_for("monthly", now)

    assert cutoff == datetime(2025, 12, 1, tzinfo=timezone.utc)
    assert until == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert title == "December 2025"


# ---------------------------------------------------------------------------
# /alerts on|off|status (one switch for all kinds)
# ---------------------------------------------------------------------------


def _guild_interaction(guild_id=999):
    interaction = make_interaction(guild_id=guild_id)
    interaction.guild = SimpleNamespace(me=object())  # for channel.permissions_for
    return interaction


async def test_alerts_on_enables_all_kinds_in_one_channel(fake_bot):
    cog = alerts_cog.Alerts(fake_bot)
    interaction = _guild_interaction()
    interaction.channel = _fake_channel(cid=555)

    await cog.alerts_on.callback(cog, interaction, channel=None)

    now = datetime.now(timezone.utc)
    for kind in config_store.ALERT_KINDS:
        settings = config_store.get_guild_alert(999, kind)
        assert settings["enabled"] is True
        assert settings["channel_id"] == 555
        # Seeded to the current period so the first post lands at the next boundary.
        assert settings["last_period"] == alerts_cog._period_key(kind, now)
    args, kwargs = interaction.response.send_message.await_args
    assert kwargs.get("ephemeral") is True
    assert "on" in args[0]


async def test_alerts_on_uses_explicit_channel_over_current(fake_bot):
    cog = alerts_cog.Alerts(fake_bot)
    interaction = _guild_interaction()
    interaction.channel = _fake_channel(cid=1)  # should be ignored
    chosen = _fake_channel(cid=777, mention="#logs")

    await cog.alerts_on.callback(cog, interaction, channel=chosen)

    for kind in config_store.ALERT_KINDS:
        assert config_store.get_guild_alert(999, kind)["channel_id"] == 777


async def test_alerts_on_refuses_channel_it_cannot_post_to(fake_bot):
    cog = alerts_cog.Alerts(fake_bot)
    interaction = _guild_interaction()
    interaction.channel = _fake_channel(cid=555, can_send=False)

    await cog.alerts_on.callback(cog, interaction, channel=None)

    # Nothing enabled, and the reply explains why.
    for kind in config_store.ALERT_KINDS:
        assert config_store.get_guild_alert(999, kind)["enabled"] is False
    args, _ = interaction.response.send_message.await_args
    assert "permission" in args[0].lower()


async def test_alerts_off_disables_all_kinds(fake_bot):
    for kind in config_store.ALERT_KINDS:
        config_store.set_guild_alert(999, kind, enabled=True, channel_id=555)
    cog = alerts_cog.Alerts(fake_bot)
    interaction = _guild_interaction()

    await cog.alerts_off.callback(cog, interaction)

    for kind in config_store.ALERT_KINDS:
        assert config_store.get_guild_alert(999, kind)["enabled"] is False
    args, _ = interaction.response.send_message.await_args
    assert "off" in args[0]


async def test_alerts_status_reports_on(fake_bot):
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=555)
    cog = alerts_cog.Alerts(fake_bot)
    interaction = _guild_interaction()

    await cog.alerts_status.callback(cog, interaction)

    args, kwargs = interaction.response.send_message.await_args
    assert "on" in args[0]
    assert "555" in args[0]  # rendered as the <#555> channel mention
    assert kwargs.get("ephemeral") is True


async def test_alerts_status_reports_off(fake_bot):
    cog = alerts_cog.Alerts(fake_bot)
    interaction = _guild_interaction()

    await cog.alerts_status.callback(cog, interaction)

    args, _ = interaction.response.send_message.await_args
    assert "off" in args[0]


def test_alerts_group_gates_at_runtime_not_via_default_permissions():
    # Access is enforced by is_admin() on each subcommand (see test_permissions.py),
    # so the group must NOT carry a static default_permissions gate (which can't
    # express "Manage Server OR an authorized role").
    assert alerts_cog.Alerts.alerts_group.default_permissions is None
    for cmd in (alerts_cog.Alerts.alerts_on, alerts_cog.Alerts.alerts_off, alerts_cog.Alerts.alerts_status):
        assert len(cmd.checks) == 1


# ---------------------------------------------------------------------------
# scheduler: _maybe_post
# ---------------------------------------------------------------------------


async def test_maybe_post_weekly_posts_when_period_advanced(patched_card):
    channel = _fake_channel(cid=555)
    bot = _bot_with_channel(channel)
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=555, last_period=[2020, 1])
    cog = alerts_cog.Alerts(bot)
    now = datetime(2026, 7, 6, 0, 30, tzinfo=timezone.utc)  # a Monday

    await cog._maybe_post(999, "weekly", now)

    channel.send.assert_awaited_once()
    assert isinstance(channel.send.await_args.kwargs["file"], discord.File)
    assert config_store.get_guild_alert(999, "weekly")["last_period"] == alerts_cog._period_key("weekly", now)
    bkwargs = patched_card.await_args.kwargs
    assert bkwargs["cutoff"] == datetime(2026, 6, 29, tzinfo=timezone.utc)
    assert bkwargs["until"] == datetime(2026, 7, 6, tzinfo=timezone.utc)
    assert bkwargs["exclude_backlog"] is True


async def test_maybe_post_skips_when_already_posted_this_period(patched_card):
    channel = _fake_channel()
    bot = _bot_with_channel(channel)
    now = datetime(2026, 7, 6, tzinfo=timezone.utc)
    period = alerts_cog._period_key("weekly", now)
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=channel.id, last_period=period)
    cog = alerts_cog.Alerts(bot)

    await cog._maybe_post(999, "weekly", now)

    channel.send.assert_not_awaited()
    patched_card.assert_not_awaited()


async def test_maybe_post_skips_when_disabled(patched_card):
    channel = _fake_channel()
    bot = _bot_with_channel(channel)
    config_store.set_guild_alert(999, "weekly", enabled=False, channel_id=channel.id)
    cog = alerts_cog.Alerts(bot)

    await cog._maybe_post(999, "weekly", datetime(2026, 7, 6, tzinfo=timezone.utc))

    channel.send.assert_not_awaited()
    patched_card.assert_not_awaited()


async def test_maybe_post_monthly_posts_previous_month(patched_card):
    channel = _fake_channel(cid=555)
    bot = _bot_with_channel(channel)
    config_store.set_guild_alert(999, "monthly", enabled=True, channel_id=555, last_period=[2026, 6])
    cog = alerts_cog.Alerts(bot)
    now = datetime(2026, 7, 1, 0, 15, tzinfo=timezone.utc)

    await cog._maybe_post(999, "monthly", now)

    channel.send.assert_awaited_once()
    bkwargs = patched_card.await_args.kwargs
    assert bkwargs["cutoff"] == datetime(2026, 6, 1, tzinfo=timezone.utc)
    assert bkwargs["until"] == datetime(2026, 7, 1, tzinfo=timezone.utc)
    assert bkwargs["title_suffix"] == "June 2026"
    assert bkwargs["exclude_backlog"] is True
    assert config_store.get_guild_alert(999, "monthly")["last_period"] == [2026, 7]


async def test_maybe_post_yearly_posts_final_standings(monkeypatch):
    channel = _fake_channel(cid=555)
    bot = _bot_with_channel(channel)
    # Yearly uses the cumulative-standings builder, not the period one.
    yearend = AsyncMock(return_value=(CONTEST, CARD))
    monkeypatch.setattr(leaderboard_cog, "build_yearend_card", yearend)
    config_store.set_guild_alert(999, "yearly", enabled=True, channel_id=555, last_period=[2025])
    cog = alerts_cog.Alerts(bot)
    now = datetime(2026, 1, 1, 0, 15, tzinfo=timezone.utc)

    await cog._maybe_post(999, "yearly", now)

    channel.send.assert_awaited_once()
    yearend.assert_awaited_once_with(bot, 999)
    assert config_store.get_guild_alert(999, "yearly")["last_period"] == [2026]


async def test_maybe_post_marks_done_when_nothing_to_post(monkeypatch):
    monkeypatch.setattr(
        leaderboard_cog, "build_period_leaderboard_card", AsyncMock(return_value=(CONTEST, None))
    )
    channel = _fake_channel()
    bot = _bot_with_channel(channel)
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=channel.id, last_period=[2020, 1])
    cog = alerts_cog.Alerts(bot)
    now = datetime(2026, 7, 6, tzinfo=timezone.utc)

    await cog._maybe_post(999, "weekly", now)

    channel.send.assert_not_awaited()
    # Marker still advances so an empty period isn't re-checked every hour.
    assert config_store.get_guild_alert(999, "weekly")["last_period"] == alerts_cog._period_key("weekly", now)


async def test_maybe_post_does_not_advance_marker_on_api_error(monkeypatch):
    monkeypatch.setattr(
        leaderboard_cog,
        "build_period_leaderboard_card",
        AsyncMock(side_effect=tadoku_client.TadokuAPIError("boom")),
    )
    channel = _fake_channel()
    bot = _bot_with_channel(channel)
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=channel.id, last_period=[2020, 1])
    cog = alerts_cog.Alerts(bot)

    await cog._maybe_post(999, "weekly", datetime(2026, 7, 6, tzinfo=timezone.utc))

    channel.send.assert_not_awaited()
    # Left unchanged so the next tick retries.
    assert config_store.get_guild_alert(999, "weekly")["last_period"] == [2020, 1]


# ---------------------------------------------------------------------------
# scheduler: _run_due_alerts
# ---------------------------------------------------------------------------


async def test_run_due_alerts_posts_for_all_enabled_kinds(patched_card):
    channel = _fake_channel(cid=555)
    bot = _bot_with_channel(channel)
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=555, last_period=[2020, 1])
    config_store.set_guild_alert(999, "monthly", enabled=True, channel_id=555, last_period=[2020, 1])
    cog = alerts_cog.Alerts(bot)

    await cog._run_due_alerts(datetime(2026, 7, 6, tzinfo=timezone.utc))

    assert channel.send.await_count == 2


async def test_run_due_alerts_isolates_a_failing_guild(monkeypatch):
    # A non-API error inside one post must not stop the loop from finishing.
    monkeypatch.setattr(
        leaderboard_cog,
        "build_period_leaderboard_card",
        AsyncMock(side_effect=RuntimeError("kaboom")),
    )
    bot = _bot_with_channel(_fake_channel())
    config_store.set_guild_alert(999, "weekly", enabled=True, channel_id=555, last_period=[2020, 1])
    cog = alerts_cog.Alerts(bot)

    # Should not raise.
    await cog._run_due_alerts(datetime(2026, 7, 6, tzinfo=timezone.utc))


# ---------------------------------------------------------------------------
# scheduler: _post
# ---------------------------------------------------------------------------


async def test_post_sends_to_configured_channel():
    channel = _fake_channel(cid=555)
    bot = _bot_with_channel(channel)
    cog = alerts_cog.Alerts(bot)

    await cog._post(999, 555, b"PNGDATA")

    channel.send.assert_awaited_once()
    assert isinstance(channel.send.await_args.kwargs["file"], discord.File)


async def test_post_is_a_noop_when_channel_id_is_none():
    bot = _bot_with_channel(None)
    cog = alerts_cog.Alerts(bot)

    await cog._post(999, None, b"PNGDATA")  # must not raise


async def test_post_swallows_send_errors():
    channel = _fake_channel(cid=555)
    channel.send = AsyncMock(side_effect=_http_error())
    bot = _bot_with_channel(channel)
    cog = alerts_cog.Alerts(bot)

    await cog._post(999, 555, b"PNGDATA")  # must not raise


async def test_post_handles_a_missing_channel():
    bot = SimpleNamespace(session=AsyncMock())
    bot.get_channel = lambda cid: None
    bot.fetch_channel = AsyncMock(side_effect=_http_error())
    cog = alerts_cog.Alerts(bot)

    await cog._post(999, 555, b"PNGDATA")  # must not raise


# ---------------------------------------------------------------------------
# Weekly recap from a saved server configuration through the Discord attachment
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", ["winner", "tie", "backlog", "zero"])
async def test_weekly_recap(tadoku_server, rendered, tmp_path, scenario):
    channel = _fake_channel()
    bot = _bot_with_channel(channel)
    config_store._write({"999": {"alerts": {
        "daily": {"enabled": True, "channel_id": 555, "last_period": [2026, 7, 11]},
        "weekly": {"enabled": True, "channel_id": 555, "last_period": [2026, 28]},
    }, "claims": {"111": "former"}}})
    missing = discord.NotFound(SimpleNamespace(status=404, reason="Missing"),
                               {"code": 10007, "message": "Unknown Member"})
    bot.get_guild = lambda gid: SimpleNamespace(fetch_member=AsyncMock(side_effect=missing))
    tadoku_server.set_response("/contests/latest-official", 200, CONTEST)
    tadoku_server.set_response("/contests/c1/leaderboard", 200, {
        "entries": [{"user_id": "idle", "user_display_name": "Idle", "score": 20}],
    })

    def log(name, score, when, title="", **fields):
        return dict(user_id=name, user_display_name=name, score=score, description=title,
                    created_at=f"2026-07-{when}Z", **fields)

    logs = [
        log("Late", 999, "13T00:00:00"),
        log("former", 900, "12T23:59:59"),
        log("Rin", 800, "12T16:00:00", "Backlog", tags=[" BackLog "]),
        log("Deleted", 700, "12T15:00:00", deleted=True),
        log("Rin", 30, "12T14:00:00", "Summer Pockets"),
        log("Kai", 60, "11T15:00:00"),
        log("Rin", 10, "09T17:00:00", "よつばと！"),
        log("Rin", 5, "08T17:00:00", "   "),
        log("Rin", 1, "07T17:00:00", "Fourth title"),
        log("Rin", 20, "06T00:00:00", "summer   pockets"),
        log("Early", 999, "05T23:59:59"),
    ]
    if scenario == "tie":
        logs = [log("Rin", 0.1, "12T12:00:00"), log("Kai", 0.3, "08T12:00:00"),
                log("Rin", 0.2, "06T12:00:00")]
    elif scenario == "backlog":
        logs = [log("Kai", 99, "12T12:00:00", tags=["backlog"])]
    elif scenario == "zero":
        logs = [log("Kai", 0, "12T12:00:00")]

    async with aiohttp.ClientSession() as bot.session:
        cog = alerts_cog.Alerts(bot)
        tadoku_server.set_response("/contests/c1/logs", 200, {"logs": logs})
        await cog._run_due_alerts(datetime(2026, 7, 12, tzinfo=timezone.utc))
        channel.send.assert_not_awaited()  # retired daily post
        tadoku_server.set_response("/contests/c1/logs", 503, {})
        await cog._run_due_alerts(datetime(2026, 7, 13, tzinfo=timezone.utc))
        channel.send.assert_not_awaited()
        tadoku_server.set_response("/contests/c1/logs", 200, {"logs": logs})
        await cog._run_due_alerts(datetime(2026, 7, 14, 9, tzinfo=timezone.utc))
        await alerts_cog.Alerts(bot)._run_due_alerts(datetime(2026, 7, 15, tzinfo=timezone.utc))

    assert config_store.get_guild_alert(999, "weekly")["last_period"] == [2026, 29]
    if scenario in ("backlog", "zero"):
        channel.send.assert_not_awaited()
        return

    channel.send.assert_awaited_once()
    attachment = channel.send.await_args.kwargs["file"]
    (tmp_path / f"{scenario}.png").write_bytes(attachment.fp.read())
    card = rendered.await_args.args[0]
    assert card.subtitle == "06 Jul 2026 – 12 Jul 2026"
    assert card.note_body == "Idle"
    if scenario == "tie":
        assert [(row["name"], row["rank"]) for row in card.entries] == [("Rin", 1), ("Kai", 1)]
        assert card.weekly_titles == []
    else:
        assert [(row["name"], row["score"]) for row in card.entries] == [("Rin", 66), ("Kai", 60)]
        assert card.weekly_titles == [("Summer Pockets", 50), ("よつばと！", 10), ("Untitled", 5)]
