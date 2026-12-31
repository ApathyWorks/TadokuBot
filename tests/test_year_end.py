from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import discord
from PIL import Image

from cogs import year_end, alerts, leaderboard
from lib import config_store, year_review, year_end_card
from lib.permissions import NotAdmin
from tests.conftest import make_interaction


def log(day, **kw):
    return dict(created_at=f"2026-12-{day:02}T12:00:00Z", user_id="u0", score=10,
                description="Book Vol. 1", amount=20, unit_name="Page", activity="Reading",
                tags=["ln"], **kw)


def test_review_quantities_streak_favorites_and_media():
    logs = [log(d) for d in (1, 2, 2, 4)]
    logs += [dict(log(5), description="Anime", tags=["anime"], activity={"name": "Listening"}, duration_seconds=3600, score=100)]
    logs += [dict(log(6), description="Manga", tags=["manga"], amount=30)]
    review = year_review.summarize(logs, leaderboard._parse_timestamp)
    assert review["streak"] == 3
    assert review["totals"] == {"pages": 80, "comic pages": 30, "listening hours": 1}
    assert review["favorite"]["title"] == "Book"
    assert review["favorite"]["count"] == 4
    assert review["best"]["score"] == 100
    assert review["media"] == {"LN / Novel": 4, "Anime": 1, "Manga": 1}
    assert review["points"] == 150


async def test_collect_all_pages_and_only_selected_contest_year(monkeypatch, fake_bot):
    entries = [dict(user_id=f"u{i}", user_display_name=f"User {i}", rank=i+1, score=200-i) for i in range(101)]
    monkeypatch.setattr(year_end.tadoku, "get_contest", AsyncMock(return_value={"id": "selected", "title": "Board"}))
    config_store.set_guild_contest(999, "selected", "Board")
    api = AsyncMock(side_effect=[{"entries": entries[:100], "total_size": 101}, {"entries": entries[100:], "total_size": 101}])
    monkeypatch.setattr(year_end.tadoku, "get_contest_leaderboard", api)
    logs = [dict(log(1), created_at="2027-01-01T00:00:00Z"), log(3), dict(log(2), deleted=True),
            dict(log(1), created_at="2025-12-31T23:59:59Z")]
    log_api = AsyncMock(return_value=logs)
    monkeypatch.setattr(year_end.tadoku, "list_contest_logs", log_api)
    monkeypatch.setattr(year_end.tadoku, "list_user_logs", AsyncMock(side_effect=AssertionError("Cross-contest history forbidden")))
    _, rows, reviews = await year_end.collect(fake_bot, 999, 2026)
    assert len(rows) == 101
    assert reviews["u0"]["points"] == 10
    assert reviews["u100"]["count"] == 0
    assert all(c.args[1] == "selected" for c in api.call_args_list + log_api.call_args_list)


@pytest.fixture
def sequence(monkeypatch):
    rows = [dict(user_id=f"u{i}", name=f"User {i}", rank=i+1, score=30-i) for i in range(22)]
    reviews = {r["user_id"]: year_review.summarize([log(1)], leaderboard._parse_timestamp) for r in rows}
    collect = AsyncMock(return_value=({"id": "c1", "title": "Board"}, rows, reviews))
    monkeypatch.setattr(year_end, "collect", collect)
    for module, name in [(year_end_card, "render_podium"), (year_end_card, "render_review"), (year_end.leaderboard_card, "render")]:
        monkeypatch.setattr(module, name, AsyncMock(return_value=b"png"))
    return collect


async def test_sequence_order_all_users_and_preview_leaves_state_unchanged(sequence, fake_bot):
    channel = SimpleNamespace(send=AsyncMock())
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026) == 27
    names = [c.kwargs["file"].filename for c in channel.send.call_args_list]
    assert names[-5:] == ["standings-1.png", "standings-2.png", "standings-3.png", "standings-4.png", "podium.png"]
    assert names[:-5] == [f"review-u{i}.png" for i in range(22)]
    assert config_store.get_guild_alert(999, "yearly")["last_period"] is None
    assert "year_end_progress" not in config_store.get_guild_alert(999, "yearly")
    assert config_store.get_yearly_participants(999, 2026) is None


async def test_existing_standings_checkpoint_keeps_old_page_boundaries(sequence, fake_bot):
    config_store.set_guild_alert(999, "yearly", year_end_progress={
        "year": 2026, "contest_id": "c1",
        "sent": [f"review-u{i}" for i in range(22)] + ["standings-1"],
    })
    channel = SimpleNamespace(send=AsyncMock())
    await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True)
    assert [call.kwargs["file"].filename for call in channel.send.call_args_list] == [
        "standings-2.png", "podium.png",
    ]
    card = year_end.leaderboard_card.render.call_args.args[0]
    assert [entry["user_id"] for entry in card.entries] == ["u20", "u21"]


async def test_sequence_retries_after_last_success_and_pins_contest(sequence, fake_bot):
    channel = SimpleNamespace(send=AsyncMock(side_effect=[None, RuntimeError("failed")]))
    with pytest.raises(RuntimeError):
        await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True)
    channel.send = AsyncMock()
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True) == 26
    assert channel.send.call_args_list[0].kwargs["file"].filename == "review-u1.png"
    assert sequence.call_args.args[-1] == "c1"


async def test_daily_disabled_even_with_legacy_setting(fake_bot):
    config_store.set_guild_alert(999, "daily", enabled=True, last_period=[2026, 12, 30])
    await alerts.Alerts(fake_bot)._maybe_post(999, "daily", datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert config_store.get_guild_alert(999, "daily")["last_period"] == [2026, 12, 30]


async def test_scheduler_runs_year_end_first_and_marks_only_success(monkeypatch, fake_bot):
    channel = SimpleNamespace(send=AsyncMock())
    fake_bot.get_channel = lambda _: channel
    config_store.set_guild_alert(999, "yearly", enabled=True, channel_id=5, last_period=[2026])
    config_store.set_guild_logfeed(999, channel_id=6)
    send = AsyncMock(side_effect=RuntimeError("failure"))
    monkeypatch.setattr(alerts, "send_sequence", send)
    cog = alerts.Alerts(fake_bot)
    now = datetime(2027, 1, 1, tzinfo=timezone.utc)
    await cog._run_due_alerts(now)
    assert config_store.get_guild_alert(999, "yearly")["last_period"] == [2026]
    send.side_effect = None
    await cog._run_due_alerts(now)
    assert send.call_args.args[3] == 2026
    assert config_store.get_guild_alert(999, "yearly")["last_period"] == [2027]
    cog._maybe_post = AsyncMock()
    await cog._run_due_alerts(now)
    assert [c.args[1] for c in cog._maybe_post.call_args_list] == ["yearly", "weekly", "monthly"]


async def test_eoytest_is_admin_only():
    interaction = make_interaction(guild_id=999)
    interaction.user.guild_permissions = SimpleNamespace(manage_guild=False)
    interaction.user.roles = []
    interaction.client = SimpleNamespace(admin_roles=set())
    with pytest.raises(NotAdmin):
        await year_end.YearEnd.eoytest.checks[0](interaction)


async def test_actual_renderers_support_empty_reviews_and_long_japanese_titles():
    row = dict(name="読書家", user_id="u0", avatar=None)
    review = year_review.summarize([dict(log(1), description="日本語の長いタイトル" * 20)], leaderboard._parse_timestamp)
    png = await year_end_card.render_review("Board", 2026, row, review)
    image = Image.open(BytesIO(png))
    assert image.width == 1120 and image.height > 800
    empty = year_review.summarize([], leaderboard._parse_timestamp)
    assert Image.open(BytesIO(await year_end_card.render_review("Board", 2026, row, empty))).format == "PNG"
    assert Image.open(BytesIO(await year_end_card.render_podium("Board", 2026, [row], {"u0": review}))).size == (1500, 835)


@pytest.mark.parametrize("changes, expected", [
    ({"unit_name": "Character", "amount": 1500}, {"characters": 1500}),
    ({"unit_name": "Minute", "activity": "Listening", "amount": 90}, {"listening hours": 1.5}),
    ({"unit_name": "Minute", "activity": "Listening", "amount": 90, "duration_seconds": 120}, {"listening hours": 1 / 30}),
    ({"unit_name": "Comic Page", "tags": [], "amount": 7}, {"comic pages": 7}),
])
def test_review_measurements(changes, expected):
    assert year_review.quantities(dict(log(1), **changes)) == expected


async def test_scan_limit_refuses_partial_review(monkeypatch, fake_bot):
    monkeypatch.setattr(year_end.leaderboard, "MAX_LOG_PAGES", 1)
    monkeypatch.setattr(year_end.leaderboard, "_resolve_contest", AsyncMock(return_value={"id": "c1"}))
    monkeypatch.setattr(year_end.tadoku, "get_contest_leaderboard", AsyncMock(return_value={"entries": []}))
    monkeypatch.setattr(year_end.tadoku, "list_contest_logs", AsyncMock(return_value=[log(1)] * 100))
    with pytest.raises(year_end.tadoku.TadokuAPIError, match="scan limit"):
        await year_end.collect(fake_bot, 999, 2026)


async def test_admin_preview_uses_current_year_and_channel(sequence, fake_bot):
    config_store.set_guild_logfeed(999, channel_id=456)
    config_store.set_guild_alert(999, "yearly", channel_id=789)
    interaction = make_interaction(guild_id=999)
    interaction.guild = SimpleNamespace(me=object())
    interaction.channel = SimpleNamespace(send=AsyncMock(), permissions_for=lambda _: SimpleNamespace(send_messages=True, attach_files=True))
    cog = year_end.YearEnd(fake_bot)
    await cog.eoytest.callback(cog, interaction)
    assert sequence.call_args.args[2] == datetime.now(timezone.utc).year
    assert interaction.channel.send.await_count == 27
    assert not cog.running
    assert config_store.get_guild_alert(999, "yearly")["last_period"] is None


@pytest.mark.parametrize("checkpoint", [False, True])
async def test_zero_point_reviews_skipped_but_standings_include_everyone(sequence, fake_bot, checkpoint):
    _, rows, reviews = sequence.return_value
    # A participant with zero-point logs and one with no logs both skip reviews.
    reviews["u0"]["points"] = 0
    reviews["u1"] = year_review.summarize([], leaderboard._parse_timestamp)
    channel = SimpleNamespace(send=AsyncMock())
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=checkpoint) == 25
    names = [call.kwargs["file"].filename for call in channel.send.call_args_list]
    assert names[-5:] == ["standings-1.png", "standings-2.png", "standings-3.png", "standings-4.png", "podium.png"]
    assert names[:-5] == [f"review-u{i}.png" for i in range(2, 22)]
    cards = [call.args[0] for call in year_end.leaderboard_card.render.call_args_list]
    assert [entry["user_id"] for card in cards for entry in card.entries] == [row["user_id"] for row in rows]


async def test_linked_member_ping_precedes_review_and_only_allows_that_user(sequence, fake_bot):
    config_store.set_claim(999, 123, " USER 0 ")
    member = SimpleNamespace(id=123)
    guild = SimpleNamespace(fetch_member=AsyncMock(return_value=member))
    fake_bot.get_guild = lambda _: guild
    channel = SimpleNamespace(send=AsyncMock())
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026) == 27
    calls = channel.send.call_args_list
    assert calls[0].args == ("<@123>",)
    mentions = calls[0].kwargs["allowed_mentions"].to_dict()
    assert mentions == {"parse": [], "users": [123]}
    assert calls[0].kwargs["allowed_mentions"].replied_user is False
    assert calls[1].kwargs["file"].filename == "review-u0.png"
    guild.fetch_member.assert_awaited_once_with(123)
    assert len(calls) == 28


@pytest.mark.parametrize("status", [404, 403, 503])
async def test_unconfirmed_members_receive_review_without_ping(sequence, fake_bot, status):
    config_store.set_claim(999, 123, "User 0")
    response = SimpleNamespace(status=status, reason="lookup failed")
    error = discord.NotFound(response, "Unknown Member") if status == 404 else discord.HTTPException(response, "unavailable")
    fake_bot.get_guild = lambda _: SimpleNamespace(fetch_member=AsyncMock(side_effect=error))
    channel = SimpleNamespace(send=AsyncMock())
    await year_end.send_sequence(fake_bot, 999, channel, 2026)
    assert len(channel.send.call_args_list) == 27
    assert all("file" in call.kwargs for call in channel.send.call_args_list)
    assert channel.send.call_args_list[0].kwargs["file"].filename == "review-u0.png"


async def test_retry_failed_card_does_not_repeat_successful_ping(sequence, fake_bot):
    config_store.set_claim(999, 123, "User 0")
    fake_bot.get_guild = lambda _: SimpleNamespace(fetch_member=AsyncMock(return_value=SimpleNamespace(id=123)))
    channel = SimpleNamespace(send=AsyncMock(side_effect=[None, RuntimeError("upload failed")]))
    with pytest.raises(RuntimeError):
        await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True)
    progress = config_store.get_guild_alert(999, "yearly")["year_end_progress"]
    assert progress["sent"] == ["ping-review-u0"]
    channel.send = AsyncMock()
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True) == 27
    assert all("file" in call.kwargs for call in channel.send.call_args_list)
    assert channel.send.call_args_list[0].kwargs["file"].filename == "review-u0.png"


async def test_failed_ping_leaves_review_pending(sequence, fake_bot):
    config_store.set_claim(999, 123, "User 0")
    fake_bot.get_guild = lambda _: SimpleNamespace(fetch_member=AsyncMock(return_value=SimpleNamespace(id=123)))
    channel = SimpleNamespace(send=AsyncMock(side_effect=RuntimeError("send failed")))
    with pytest.raises(RuntimeError):
        await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True)
    assert config_store.get_guild_alert(999, "yearly")["year_end_progress"]["sent"] == []
    channel.send = AsyncMock()
    await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True)
    assert channel.send.call_args_list[0].args == ("<@123>",)
    assert channel.send.call_args_list[1].kwargs["file"].filename == "review-u0.png"


async def test_automatic_sequence_routes_reviews_and_pings_to_log_channel(sequence, fake_bot):
    config_store.set_claim(999, 123, "User 0")
    fake_bot.get_guild = lambda _: SimpleNamespace(fetch_member=AsyncMock(return_value=SimpleNamespace(id=123)))
    log_channel = SimpleNamespace(send=AsyncMock())
    alert_channel = SimpleNamespace(send=AsyncMock())
    assert await year_end.send_sequence(fake_bot, 999, alert_channel, 2026,
                                       checkpoint=True, review_channel=log_channel) == 27
    assert log_channel.send.call_args_list[0].args == ("<@123>",)
    assert [c.kwargs["file"].filename for c in log_channel.send.call_args_list[1:]] == [f"review-u{i}.png" for i in range(22)]
    assert [c.kwargs["file"].filename for c in alert_channel.send.call_args_list] == ["standings-1.png", "standings-2.png", "standings-3.png", "standings-4.png", "podium.png"]


async def test_scheduler_resolves_log_channel_even_when_polling_disabled(monkeypatch, fake_bot):
    alert_channel = SimpleNamespace(send=AsyncMock())
    log_channel = SimpleNamespace(send=AsyncMock())
    fake_bot.get_channel = lambda cid: alert_channel if cid == 5 else None
    fake_bot.fetch_channel = AsyncMock(return_value=log_channel)
    config_store.set_guild_alert(999, "yearly", enabled=True, channel_id=5, last_period=[2026])
    config_store.set_guild_logfeed(999, enabled=False, channel_id=6)
    send = AsyncMock()
    monkeypatch.setattr(alerts, "send_sequence", send)
    await alerts.Alerts(fake_bot)._maybe_post(999, "yearly", datetime(2027, 1, 1, tzinfo=timezone.utc))
    fake_bot.fetch_channel.assert_awaited_once_with(6)
    send.assert_awaited_once_with(fake_bot, 999, alert_channel, 2026, checkpoint=True, review_channel=log_channel)


@pytest.mark.parametrize("configured", [False, True])
async def test_missing_or_unreachable_log_channel_keeps_year_end_pending(monkeypatch, fake_bot, configured):
    fake_bot.get_channel = lambda cid: SimpleNamespace(send=AsyncMock()) if cid == 5 else None
    fake_bot.fetch_channel = AsyncMock(side_effect=discord.NotFound(SimpleNamespace(status=404, reason="missing"), "missing"))
    config_store.set_guild_alert(999, "yearly", enabled=True, channel_id=5, last_period=[2026])
    if configured:
        config_store.set_guild_logfeed(999, channel_id=6)
    send = AsyncMock()
    monkeypatch.setattr(alerts, "send_sequence", send)
    await alerts.Alerts(fake_bot)._run_due_alerts(datetime(2027, 1, 1, tzinfo=timezone.utc))
    send.assert_not_awaited()
    assert config_store.get_guild_alert(999, "yearly")["last_period"] == [2026]
