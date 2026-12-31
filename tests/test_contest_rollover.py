from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from cogs import alerts, admin
from lib import config_store as store, contest_rollover as rollover, tadoku_client as tadoku
from tests.conftest import make_interaction

NOW = datetime(2027, 1, 1, tzinfo=timezone.utc)


def test_participation_badges_use_guild_and_stable_user_id():
    for year in (2025, 2026, 2028, 2029):
        store.archive_yearly_participants(999, year, {"participants": [
            {"user_id": "a", "user_display_name": "Old Name", "score": 10},
            {"user_id": "zero", "score": 0},
        ]})
    assert store.get_participation_years(999, "a", 2028) == [2026, 2028]
    assert store.get_participation_years(111, "a", 2028) == []
    assert store.get_participation_years(999, "Old Name", 2028) == []
    assert store.get_participation_years(999, "zero", 2028) == []
    assert store.get_participation_years(999, None, 2028) == []


def setup_guild(gid=999):
    store.set_guild_contest(gid, "old", "2026 Board")
    store.initialize_contest_year(gid, 2026)
    store.schedule_guild_contest(gid, 2027, "new", "2027 Board")


def participant(uid, score):
    return {"user_id": uid, "user_display_name": uid.upper(), "score": score}


@pytest.fixture
def board(monkeypatch):
    api = AsyncMock(return_value={"entries": [participant("a", 10), participant("b", 0), participant("c", -1)], "total_size": 3})
    monkeypatch.setattr(tadoku, "get_contest_leaderboard", api)
    return api


async def test_prepare_archives_positive_cumulative_scores_once_without_switching(fake_bot, board):
    setup_guild()
    assert await rollover.prepare(fake_bot, 999, NOW)
    snapshot = store.get_yearly_participants(999, 2026)
    assert snapshot["contest_id"] == "old"
    assert snapshot["participants"] == [participant("a", 10)]
    assert store.get_guild_contest(999)["contest_id"] == "old"
    board.side_effect = AssertionError("Must reuse archived snapshot after restart")
    assert await rollover.prepare(fake_bot, 999, NOW)
    assert store.get_yearly_participants(999, 2026) == snapshot


async def test_archive_reads_all_pages_and_deduplicates(fake_bot, board):
    setup_guild()
    entries = [participant(str(i), i) for i in range(100)]
    board.side_effect = [{"entries": entries, "total_size": 102}, {"entries": [entries[-1], participant("last", 5)], "total_size": 102}]
    await rollover.prepare(fake_bot, 999, NOW)
    people = store.get_yearly_participants(999, 2026)["participants"]
    assert len(people) == 100
    assert people[-1]["user_id"] == "last"
    assert all(c.args[1] == "old" for c in board.call_args_list)


async def test_failure_or_scan_limit_never_archives_partial_roster(fake_bot, board, monkeypatch):
    setup_guild()
    board.side_effect = tadoku.TadokuAPIError("offline")
    with pytest.raises(tadoku.TadokuAPIError):
        await rollover.prepare(fake_bot, 999, NOW)
    assert store.get_yearly_participants(999, 2026) is None
    monkeypatch.setattr(rollover, "MAX_PAGES", 1)
    board.side_effect = None
    board.return_value = {"entries": [participant(str(i), 1) for i in range(100)], "total_size": 101}
    with pytest.raises(tadoku.TadokuAPIError, match="scan limit"):
        await rollover.prepare(fake_bot, 999, NOW)
    assert store.get_yearly_participants(999, 2026) is None
    assert store.get_guild_contest(999)["contest_id"] == "old"


async def test_hourly_rollover_runs_without_alerts_and_preserves_other_settings(fake_bot, board):
    setup_guild()
    store.set_claim(999, 111, "A")
    store.set_guild_logfeed(999, enabled=True, channel_id=55)
    cog = alerts.Alerts(fake_bot)
    await cog._run_due_alerts(datetime(2026, 12, 31, 23, tzinfo=timezone.utc))
    board.assert_not_awaited()
    await cog._run_due_alerts(NOW)
    assert store.get_guild_contest(999)["contest_id"] == "new"
    assert store.get_contest_year(999) == 2027
    assert store.get_guild_claims(999) == {"111": "A"}
    assert store.get_guild_logfeed(999)["channel_id"] == 55
    assert store.get_scheduled_contests(999) == {}
    await alerts.Alerts(fake_bot)._run_due_alerts(NOW)
    assert board.await_count == 1


async def test_year_end_and_monthly_finish_on_old_board_before_switch(monkeypatch, fake_bot, board):
    setup_guild()
    store.set_guild_alert(999, "yearly", enabled=True, channel_id=5, last_period=[2026])
    store.set_guild_alert(999, "monthly", enabled=True, channel_id=5, last_period=[2026, 12])
    store.set_guild_logfeed(999, channel_id=6)
    fake_bot.get_channel = lambda cid: SimpleNamespace(send=AsyncMock())
    events = []
    async def send(*args, **kwargs):
        events.append(("yearly", store.get_guild_contest(999)["contest_id"]))
        assert store.get_yearly_participants(999, 2026) is not None
    async def period(*args, **kwargs):
        events.append(("monthly", store.get_guild_contest(999)["contest_id"]))
        return {}, None
    monkeypatch.setattr(alerts, "send_sequence", send)
    monkeypatch.setattr(alerts.leaderboard, "build_period_leaderboard_card", period)
    await alerts.Alerts(fake_bot)._run_due_alerts(NOW)
    assert events == [("yearly", "old"), ("monthly", "old")]
    assert store.get_guild_contest(999)["contest_id"] == "new"


async def test_failed_year_end_keeps_old_board_and_retries_without_rearchiving(monkeypatch, fake_bot, board):
    setup_guild()
    store.set_guild_alert(999, "yearly", enabled=True, channel_id=5, last_period=[2026])
    store.set_guild_logfeed(999, channel_id=6)
    fake_bot.get_channel = lambda cid: SimpleNamespace(send=AsyncMock())
    send = AsyncMock(side_effect=RuntimeError("Discord offline"))
    monkeypatch.setattr(alerts, "send_sequence", send)
    await alerts.Alerts(fake_bot)._run_due_alerts(NOW)
    assert store.get_guild_contest(999)["contest_id"] == "old"
    assert store.get_yearly_participants(999, 2026) is not None
    send.side_effect = None
    await alerts.Alerts(fake_bot)._run_due_alerts(NOW)
    assert store.get_guild_contest(999)["contest_id"] == "new"
    assert board.await_count == 1


async def test_next_year_archive_keeps_previous_year_and_does_not_require_new_assignment(fake_bot, board):
    setup_guild()
    await alerts.Alerts(fake_bot)._run_due_alerts(NOW)
    old = store.get_yearly_participants(999, 2026)
    board.return_value = {"entries": [participant("d", 42)], "total_size": 1}
    await alerts.Alerts(fake_bot)._run_due_alerts(datetime(2028, 1, 1, tzinfo=timezone.utc))
    assert store.get_yearly_participants(999, 2026) == old
    assert store.get_yearly_participants(999, 2027)["participants"] == [participant("d", 42)]
    assert store.get_guild_contest(999)["contest_id"] == "new"


async def test_legacy_yearly_marker_recovers_rollover_after_restart(fake_bot, board):
    store.set_guild_contest(999, "old", "2026 Board")
    store.set_guild_alert(999, "yearly", last_period=[2026])
    assert await rollover.prepare(fake_bot, 999, NOW)
    assert store.get_yearly_participants(999, 2026)["contest_id"] == "old"


async def test_future_set_contest_preserves_pin_and_displays_schedule(monkeypatch, fake_bot):
    current = datetime.now(timezone.utc).year
    store.set_guild_contest(999, "old", "Current Board")
    monkeypatch.setattr(tadoku, "get_contest", AsyncMock(return_value={"id": "future", "title": "Future Board"}))
    interaction = make_interaction(guild_id=999)
    cog = admin.Admin(fake_bot)
    await cog.set_contest.callback(cog, interaction, "future", year=current + 1)
    assert store.get_guild_contest(999)["contest_id"] == "old"
    assert store.get_scheduled_contests(999)[str(current + 1)]["contest_id"] == "future"
    assert store.get_contest_year(999) == current
    await cog.current_contest.callback(cog, interaction)
    assert "Future Board" in interaction.response.send_message.call_args.args[0]


async def test_current_year_updates_now_but_past_year_is_rejected(monkeypatch, fake_bot):
    current = datetime.now(timezone.utc).year
    monkeypatch.setattr(tadoku, "get_contest", AsyncMock(return_value={"id": "current", "title": "Current"}))
    cog = admin.Admin(fake_bot)
    interaction = make_interaction(guild_id=999)
    await cog.set_contest.callback(cog, interaction, "current", year=current - 1)
    assert store.get_guild_contest(999) is None
    await cog.set_contest.callback(cog, interaction, "current", year=current)
    assert store.get_guild_contest(999)["contest_id"] == "current"
    assert store.get_contest_year(999) == current


async def test_empty_archive_is_saved_and_retained(fake_bot, board):
    setup_guild()
    board.return_value = {"entries": [], "total_size": 0}
    await alerts.Alerts(fake_bot)._run_due_alerts(NOW)
    assert store.get_yearly_participants(999, 2026)["participants"] == []
    assert store.get_guild_contest(999)["contest_id"] == "new"


async def test_archive_failure_prevents_recap_and_activation(monkeypatch, fake_bot, board):
    setup_guild()
    board.side_effect = tadoku.TadokuAPIError("offline")
    cog = alerts.Alerts(fake_bot)
    cog._maybe_post = AsyncMock()
    await cog._run_due_alerts(NOW)
    cog._maybe_post.assert_not_awaited()
    assert store.get_guild_contest(999)["contest_id"] == "old"
    assert store.get_yearly_participants(999, 2026) is None


async def test_pending_rollover_cannot_be_overwritten_by_current_assignment(monkeypatch, fake_bot):
    year = datetime.now(timezone.utc).year
    store.set_guild_contest(999, "outgoing", "Outgoing")
    store.initialize_contest_year(999, year - 1)
    monkeypatch.setattr(tadoku, "get_contest", AsyncMock(return_value={"id": "replacement", "title": "Replacement"}))
    cog = admin.Admin(fake_bot)
    interaction = make_interaction(guild_id=999)
    await cog.set_contest.callback(cog, interaction, "replacement", year=year)
    assert store.get_guild_contest(999)["contest_id"] == "outgoing"
    assert "rollover is still pending" in interaction.followup.send.call_args.args[0]


async def test_future_lookup_error_preserves_active_and_scheduled_assignments(monkeypatch, fake_bot):
    setup_guild()
    before = store._read()
    monkeypatch.setattr(tadoku, "get_contest", AsyncMock(side_effect=tadoku.TadokuAPIError("offline")))
    cog = admin.Admin(fake_bot)
    await cog.set_contest.callback(cog, make_interaction(guild_id=999), "bad", year=datetime.now(timezone.utc).year + 1)
    assert store._read() == before


async def test_future_assignment_without_pin_freezes_current_official(monkeypatch, fake_bot):
    monkeypatch.setattr(tadoku, "get_contest", AsyncMock(return_value={"id": "future", "title": "Future"}))
    monkeypatch.setattr(tadoku, "get_latest_official_contest", AsyncMock(return_value={"id": "official", "title": "Current Official"}))
    year = datetime.now(timezone.utc).year
    cog = admin.Admin(fake_bot)
    await cog.set_contest.callback(cog, make_interaction(guild_id=999), "future", year=year + 1)
    assert store.get_guild_contest(999)["contest_id"] == "official"
    assert store.get_scheduled_contests(999)[str(year + 1)]["contest_id"] == "future"


def test_schedule_and_archive_are_isolated_by_server_and_activation_requires_archive():
    setup_guild()
    store.schedule_guild_contest(111, 2027, "other", "Other")
    assert store.get_scheduled_contests(999)["2027"]["contest_id"] == "new"
    assert store.get_scheduled_contests(111)["2027"]["contest_id"] == "other"
    with pytest.raises(ValueError, match="Archive"):
        store.activate_scheduled_contest(999, 2027)
    store.archive_yearly_participants(999, 2026, {"contest_id": "old", "participants": []})
    assert store.get_yearly_participants(111, 2026) is None
    store.schedule_guild_contest(999, 2028, "later", "Later")
    store.activate_scheduled_contest(999, 2027)
    assert store.get_scheduled_contests(999) == {"2028": {"contest_id": "later", "contest_title": "Later"}}
