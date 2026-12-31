"""Weekly spotlight integration scenarios adapted from antonve's PR #8."""
from datetime import datetime, timezone, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import aiohttp
import discord
import pytest

from cogs import alerts as alerts_cog, leaderboard as leaderboard_cog
from lib import config_store, leaderboard_card
from tests.test_alerts_cog import _fake_channel, _bot_with_channel, CONTEST


@pytest.fixture
def rendered(monkeypatch):
    renderer = AsyncMock(wraps=leaderboard_card.render)
    monkeypatch.setattr(leaderboard_card, "render", renderer)
    return renderer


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


@pytest.mark.parametrize("now", [
    datetime(2027, 1, 4, tzinfo=timezone.utc),
    datetime(2027, 1, 6, 23, 59, tzinfo=timezone.utc),
    datetime(2027, 1, 11, 1, tzinfo=timezone(timedelta(hours=9))),
])
def test_week_window_is_stable_across_year_boundary_and_late_retry(now):
    start, end, title, _ = alerts_cog._window_for("weekly", now)
    assert start == datetime(2026, 12, 28, tzinfo=timezone.utc)
    assert end == datetime(2027, 1, 4, tzinfo=timezone.utc)
    assert title == "28 Dec 2026 – 03 Jan 2027"


async def test_manual_period_card_keeps_rolling_window_without_award(monkeypatch):
    bot = SimpleNamespace(session=AsyncMock(), get_guild=lambda _: None)
    monkeypatch.setattr(leaderboard_cog, "_resolve_contest", AsyncMock(return_value=CONTEST))
    tally = AsyncMock(return_value={"u1": ["Rin", 10]})
    monkeypatch.setattr(leaderboard_cog, "_tally_scores_since", tally)
    config_store.set_guild_shame(999, False)
    start = datetime(2026, 7, 7, 12, 30, tzinfo=timezone.utc)
    _, card = await leaderboard_cog.build_period_leaderboard_card(
        bot, 999, cutoff=start, until=None, title_suffix="last 7 days",
        window_phrase="the last 7 days", exclude_backlog=True,
    )
    assert card.weekly_titles is None
    assert tally.call_args.args[2] == start
    assert tally.call_args.kwargs["until"] is None
