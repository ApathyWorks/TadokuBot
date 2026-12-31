from datetime import datetime, timezone
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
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
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026) == 25
    names = [c.kwargs["file"].filename for c in channel.send.call_args_list]
    assert names[:3] == ["podium.png", "standings-1.png", "standings-2.png"]
    assert names[3:] == [f"review-u{i}.png" for i in range(22)]
    assert config_store.get_guild_alert(999, "yearly")["last_period"] is None
    assert "year_end_progress" not in config_store.get_guild_alert(999, "yearly")


async def test_sequence_retries_after_last_success_and_pins_contest(sequence, fake_bot):
    channel = SimpleNamespace(send=AsyncMock(side_effect=[None, RuntimeError("failed")]))
    with pytest.raises(RuntimeError):
        await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True)
    channel.send = AsyncMock()
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=True) == 24
    assert channel.send.call_args_list[0].kwargs["file"].filename == "standings-1.png"
    assert sequence.call_args.args[-1] == "c1"


async def test_daily_disabled_even_with_legacy_setting(fake_bot):
    config_store.set_guild_alert(999, "daily", enabled=True, last_period=[2026, 12, 30])
    await alerts.Alerts(fake_bot)._maybe_post(999, "daily", datetime(2027, 1, 1, tzinfo=timezone.utc))
    assert config_store.get_guild_alert(999, "daily")["last_period"] == [2026, 12, 30]


async def test_scheduler_runs_year_end_first_and_marks_only_success(monkeypatch, fake_bot):
    channel = SimpleNamespace(send=AsyncMock())
    fake_bot.get_channel = lambda _: channel
    config_store.set_guild_alert(999, "yearly", enabled=True, channel_id=5, last_period=[2026])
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
    interaction = make_interaction(guild_id=999)
    interaction.guild = SimpleNamespace(me=object())
    interaction.channel = SimpleNamespace(send=AsyncMock(), permissions_for=lambda _: SimpleNamespace(send_messages=True, attach_files=True))
    cog = year_end.YearEnd(fake_bot)
    await cog.eoytest.callback(cog, interaction)
    assert sequence.call_args.args[2] == datetime.now(timezone.utc).year
    assert interaction.channel.send.await_count == 25
    assert not cog.running
    assert config_store.get_guild_alert(999, "yearly")["last_period"] is None


@pytest.mark.parametrize("checkpoint", [False, True])
async def test_zero_point_reviews_skipped_but_standings_include_everyone(sequence, fake_bot, checkpoint):
    _, rows, reviews = sequence.return_value
    # A participant with zero-point logs and one with no logs both skip reviews.
    reviews["u0"]["points"] = 0
    reviews["u1"] = year_review.summarize([], leaderboard._parse_timestamp)
    channel = SimpleNamespace(send=AsyncMock())
    assert await year_end.send_sequence(fake_bot, 999, channel, 2026, checkpoint=checkpoint) == 23
    names = [call.kwargs["file"].filename for call in channel.send.call_args_list]
    assert names[:3] == ["podium.png", "standings-1.png", "standings-2.png"]
    assert names[3:] == [f"review-u{i}.png" for i in range(2, 22)]
    cards = [call.args[0] for call in year_end.leaderboard_card.render.call_args_list]
    assert [entry["user_id"] for card in cards for entry in card.entries] == [row["user_id"] for row in rows]
