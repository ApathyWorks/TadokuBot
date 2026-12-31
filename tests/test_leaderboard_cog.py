"""Tests for the /leaderboard cog.

Monkeypatches the tadoku client functions with AsyncMocks (the HTTP contract is
covered separately in test_tadoku_client.py) so these can focus on the cog's
own logic: contest resolution (pinned vs latest-official fallback), embed
rendering (medals, ties, filter footer, 1-based paging), the empty-page and
API-error messages, and the language autocomplete. Cog commands are exercised
by calling their ``.callback(...)`` directly with a fake interaction.
"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
import pytest
from discord.app_commands import Choice

import cogs.leaderboard as leaderboard_cog
import lib.config_store as config_store
import lib.leaderboard_card as leaderboard_card
import lib.tadoku_client as tadoku_client
from tests.conftest import make_interaction

LATEST_OFFICIAL = {
    "id": "latest-id",
    "title": "2026 Round 4",
    "contest_start": "2026-07-01",
    "contest_end": "2026-07-31",
}

CONFIGURED_CONTEST = {
    "id": "configured-id",
    "title": "Configured Contest",
    "contest_start": "2026-01-01",
    "contest_end": "2026-01-31",
}


@pytest.fixture(autouse=True)
def patched_tadoku(monkeypatch):
    monkeypatch.setattr(tadoku_client, "get_latest_official_contest", AsyncMock(return_value=LATEST_OFFICIAL))
    monkeypatch.setattr(tadoku_client, "get_contest", AsyncMock(return_value=CONFIGURED_CONTEST))
    monkeypatch.setattr(
        tadoku_client,
        "get_contest_leaderboard",
        AsyncMock(return_value={"entries": [], "total_size": 0}),
    )
    monkeypatch.setattr(tadoku_client, "list_contest_logs", AsyncMock(return_value=[]))
    # Stub the (Pillow) card renderer so cog tests assert on the card model passed
    # to it, not on real PNG bytes; the renderer is covered in test_leaderboard_card.py.
    monkeypatch.setattr(leaderboard_card, "render", AsyncMock(return_value=b"PNGDATA"))
    return tadoku_client


def _rendered_card():
    """The LeaderboardCard the cog handed to the (mocked) renderer."""
    return leaderboard_card.render.await_args.args[0]


# ---------------------------------------------------------------------------
# _resolve_contest
# ---------------------------------------------------------------------------

async def test_resolve_contest_falls_back_to_latest_official_when_unconfigured(fake_bot):
    contest = await leaderboard_cog._resolve_contest(fake_bot, guild_id=999)

    assert contest == LATEST_OFFICIAL
    tadoku_client.get_latest_official_contest.assert_awaited_once_with(fake_bot.session)
    tadoku_client.get_contest.assert_not_called()


async def test_resolve_contest_falls_back_to_latest_official_when_no_guild(fake_bot):
    contest = await leaderboard_cog._resolve_contest(fake_bot, guild_id=None)

    assert contest == LATEST_OFFICIAL
    tadoku_client.get_latest_official_contest.assert_awaited_once()


async def test_resolve_contest_uses_configured_contest(fake_bot):
    config_store.set_guild_contest(999, "configured-id", "Configured Contest")

    contest = await leaderboard_cog._resolve_contest(fake_bot, guild_id=999)

    assert contest == CONFIGURED_CONTEST
    tadoku_client.get_contest.assert_awaited_once_with(fake_bot.session, "configured-id")
    tadoku_client.get_latest_official_contest.assert_not_called()


# ---------------------------------------------------------------------------
# /leaderboard command
# ---------------------------------------------------------------------------

def _entry(rank, name, score, is_tie=False):
    return {"rank": rank, "user_id": f"u{rank}", "user_display_name": name, "score": score, "is_tie": is_tie}


def _departed_member(bot, name="ruby"):
    config_store.set_claim(999, 111, name)
    missing = discord.NotFound(SimpleNamespace(status=404, reason="Not Found"),
                               {"code": 10007, "message": "Unknown Member"})
    guild = SimpleNamespace(fetch_member=AsyncMock(side_effect=missing))
    bot.get_guild = lambda gid: guild
    return guild


async def test_cumulative_membership_filter_repages_reranks_and_rejoins(fake_bot, monkeypatch):
    guild = _departed_member(fake_bot)
    monkeypatch.setattr(leaderboard_cog, "LOOKUP_PAGE_SIZE", 2)
    monkeypatch.setattr(leaderboard_cog, "PAGE_SIZE", 2)
    rows = [_entry(1, "ruby", 100), _entry(2, "ryun", 50),
            _entry(2, "anja", 50), _entry(4, "unlinked", 10)]

    async def fetch(session, contest_id, *, page, page_size, **filters):
        assert filters == {"language_code": "jpn", "activity_id": 1}
        return {"entries": rows[page * page_size:(page + 1) * page_size], "total_size": 4}

    tadoku_client.get_contest_leaderboard.side_effect = fetch
    first = await leaderboard_cog._guild_leaderboard(
        fake_bot, 999, "c1", language_code="jpn", activity_id=1
    )
    assert first["total_size"] == 3
    assert [(e["user_display_name"], e["rank"], e["is_tie"]) for e in first["entries"]] == [
        ("ryun", 1, True), ("anja", 1, True),
    ]
    second = await leaderboard_cog._guild_leaderboard(
        fake_bot, 999, "c1", page=1, language_code="jpn", activity_id=1
    )
    assert [(e["user_display_name"], e["rank"]) for e in second["entries"]] == [("unlinked", 3)]
    guild.fetch_member.side_effect = None
    guild.fetch_member.return_value = object()
    rejoined = await leaderboard_cog._guild_leaderboard(
        fake_bot, 999, "c1", language_code="jpn", activity_id=1
    )
    assert rejoined["total_size"] == 4
    assert rejoined["entries"][0]["user_display_name"] == "ruby"


async def test_leaderboard_command_filters_departed_members(fake_bot):
    _departed_member(fake_bot)
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100), _entry(2, "ryun", 10)], "total_size": 2,
    }
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)
    await cog.leaderboard.callback(cog, interaction)
    embed = interaction.followup.send.await_args.kwargs["embed"]
    assert "ruby" not in embed.description
    assert "🥇 ryun" in embed.description
    assert "1 participants" in embed.footer.text


@pytest.mark.parametrize("weekly", [True, False])
async def test_period_rankings_and_shame_exclude_departed_members(fake_bot, weekly):
    _departed_member(fake_bot)
    logs = _recent_logs(("u1", "ruby", 100), ("u2", "ryun", 10))
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: logs})
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100), _entry(2, "ryun", 10)], "total_size": 2,
    }
    _, card = await leaderboard_cog.build_period_leaderboard_card(
        fake_bot, 999, cutoff=CUTOFF, title_suffix="period", window_phrase="period",
        exclude_backlog=weekly,
    )
    assert [(e["name"], e["rank"]) for e in card.entries] == [("ryun", 1)]
    assert not card.note_body
    assert "1 of 1" in card.footer


async def test_yearend_excludes_departed_members_before_podium(fake_bot):
    _departed_member(fake_bot)
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100), _entry(2, "ryun", 10)], "total_size": 2,
    }
    _, card = await leaderboard_cog.build_yearend_card(fake_bot, 999)
    assert [(e["name"], e["rank"], e["score"]) for e in card.entries] == [("ryun", 1, 10)]
    assert "ruby" not in card.note_body
    assert "1 participants" in card.footer


async def test_daily_winner_excludes_departed_members(fake_bot):
    _departed_member(fake_bot)
    _serve_day(_day_log("u1", "ruby", 100, 12), _day_log("u2", "ryun", 10, 10))
    _, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)
    assert (card.name, card.score) == ("ryun", 10)
    assert "1 person logged" in card.footer
    _serve_day(_day_log("u1", "ruby", 100, 12))
    _, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)
    assert card is None


async def test_leaderboard_defers_before_calling_the_api(fake_bot):
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=1, language=None, activity=None)

    interaction.response.defer.assert_awaited_once()


async def test_leaderboard_builds_embed_with_medals_and_plain_ranks(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [
            _entry(1, "ruby", 177.16249),
            _entry(2, "tampopoi", 89.7575),
            _entry(3, "ryun", 75.0),
            _entry(4, "eebeejay", 57.000004),
        ],
        "total_size": 27,
    }
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=1, language=None, activity=None)

    embed = interaction.followup.send.await_args.kwargs["embed"]
    assert embed.title == "🏆 2026 Round 4"
    lines = embed.description.split("\n")
    assert lines[0] == "🥇 ruby — 177.2"
    assert lines[1] == "🥈 tampopoi — 89.8"
    assert lines[2] == "🥉 ryun — 75.0"
    assert lines[3] == "`#  4` eebeejay — 57.0"
    assert "27 participants" in embed.footer.text
    assert "Page 1" in embed.footer.text
    assert "2026-07-01 – 2026-07-31" in embed.footer.text


async def test_leaderboard_marks_ties(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100.0, is_tie=True)],
        "total_size": 1,
    }
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=1, language=None, activity=None)

    embed = interaction.followup.send.await_args.kwargs["embed"]
    assert "(tie)" in embed.description


async def test_leaderboard_appends_filter_note_when_filters_used(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100.0)],
        "total_size": 1,
    }
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(
        cog, interaction, page=1, language="jpa", activity=Choice(name="Reading", value=1)
    )

    embed = interaction.followup.send.await_args.kwargs["embed"]
    assert "language: jpa" in embed.footer.text
    assert "activity: Reading" in embed.footer.text


async def test_leaderboard_omits_filter_note_when_no_filters(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100.0)],
        "total_size": 1,
    }
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=1, language=None, activity=None)

    embed = interaction.followup.send.await_args.kwargs["embed"]
    assert "(" not in embed.footer.text.split("participants")[-1]


async def test_leaderboard_page_is_zero_indexed_for_the_api_call(fake_bot):
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=3, language=None, activity=None)

    tadoku_client.get_contest_leaderboard.assert_awaited_once_with(
        fake_bot.session, LATEST_OFFICIAL["id"], page=2, page_size=leaderboard_cog.PAGE_SIZE,
    )


async def test_leaderboard_passes_activity_id_from_choice_value(fake_bot):
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(
        cog, interaction, page=1, language=None, activity=Choice(name="Listening", value=2)
    )

    _, kwargs = tadoku_client.get_contest_leaderboard.await_args
    assert kwargs["activity_id"] == 2


async def test_leaderboard_sends_empty_message_when_no_entries(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {"entries": [], "total_size": 0}
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=2, language=None, activity=None)

    interaction.followup.send.assert_awaited_once()
    args, kwargs = interaction.followup.send.await_args
    assert "embed" not in kwargs
    assert "page 2" in args[0].lower()
    assert "2026 Round 4" in args[0]


async def test_leaderboard_sends_friendly_message_on_api_error(fake_bot):
    tadoku_client.get_contest_leaderboard.side_effect = tadoku_client.TadokuAPIError("boom")
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=1, language=None, activity=None)

    args, kwargs = interaction.followup.send.await_args
    assert "embed" not in kwargs
    assert "tadoku.app" in args[0]


async def test_leaderboard_sends_friendly_message_when_resolve_contest_fails(fake_bot):
    tadoku_client.get_latest_official_contest.side_effect = tadoku_client.TadokuAPIError("boom")
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.leaderboard.callback(cog, interaction, page=1, language=None, activity=None)

    tadoku_client.get_contest_leaderboard.assert_not_called()
    args, kwargs = interaction.followup.send.await_args
    assert "tadoku.app" in args[0]


# ---------------------------------------------------------------------------
# language autocomplete
# ---------------------------------------------------------------------------

async def test_language_autocomplete_filters_by_code_or_name(fake_bot):
    tadoku_client.get_latest_official_contest.return_value = {
        **LATEST_OFFICIAL,
        "allowed_languages": [
            {"code": "jpa", "name": "Japanese"},
            {"code": "zho", "name": "Chinese"},
        ],
    }
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    choices = await cog._language_autocomplete(interaction, "jap")

    assert [c.value for c in choices] == ["jpa"]


async def test_language_autocomplete_empty_when_contest_allows_all_languages(fake_bot):
    tadoku_client.get_latest_official_contest.return_value = {**LATEST_OFFICIAL, "allowed_languages": None}
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    choices = await cog._language_autocomplete(interaction, "")

    assert choices == []


async def test_language_autocomplete_returns_empty_list_on_api_error(fake_bot):
    tadoku_client.get_latest_official_contest.side_effect = tadoku_client.TadokuAPIError("boom")
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    choices = await cog._language_autocomplete(interaction, "jap")

    assert choices == []


# ---------------------------------------------------------------------------
# _find_leaderboard_entry (the paging scan behind /card and /claim)
# ---------------------------------------------------------------------------

def _full_page(start_rank):
    """A leaderboard page of exactly LOOKUP_PAGE_SIZE non-target entries, so the
    scan treats it as "more pages may follow" and keeps going."""
    return [
        _entry(start_rank + i, f"user{start_rank + i}", 100.0 - i)
        for i in range(leaderboard_cog.LOOKUP_PAGE_SIZE)
    ]


def _pager(pages):
    """Build a side_effect that serves ``pages`` (a {page_number: entries} map)
    and records nothing beyond what the AsyncMock already tracks."""
    def _serve(session, contest_id, *, page, page_size):
        return {"entries": pages.get(page, []), "total_size": 0}
    return _serve


async def test_find_entry_matches_on_first_page(fake_bot):
    tadoku_client.get_contest_leaderboard.side_effect = _pager(
        {0: [_entry(1, "ruby", 177.1), _entry(2, "ryun", 89.7)]}
    )

    entry = await leaderboard_cog._find_leaderboard_entry(fake_bot, "c1", "ryun")

    assert entry["user_id"] == "u2"
    # A short first page (< LOOKUP_PAGE_SIZE) means no second request.
    assert tadoku_client.get_contest_leaderboard.await_count == 1


async def test_find_entry_pages_until_match_found(fake_bot):
    # Page 0 is full (forces a second request); the target is on page 1.
    tadoku_client.get_contest_leaderboard.side_effect = _pager(
        {0: _full_page(1), 1: [_entry(101, "target", 5.0)]}
    )

    entry = await leaderboard_cog._find_leaderboard_entry(fake_bot, "c1", "target")

    assert entry["rank"] == 101
    assert tadoku_client.get_contest_leaderboard.await_count == 2


async def test_find_entry_stops_paging_once_found(fake_bot):
    # Target sits on the first (full) page; the scan must not fetch page 1.
    page0 = _full_page(1)
    page0[50] = _entry(51, "target", 42.0)
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: page0, 1: _full_page(101)})

    entry = await leaderboard_cog._find_leaderboard_entry(fake_bot, "c1", "target")

    assert entry["rank"] == 51
    assert tadoku_client.get_contest_leaderboard.await_count == 1


async def test_find_entry_returns_none_when_absent(fake_bot):
    tadoku_client.get_contest_leaderboard.side_effect = _pager(
        {0: [_entry(1, "ruby", 177.1)]}
    )

    entry = await leaderboard_cog._find_leaderboard_entry(fake_bot, "c1", "nobody")

    assert entry is None
    # A short page ends the scan immediately -- it must not keep paging into the
    # (empty) beyond.
    assert tadoku_client.get_contest_leaderboard.await_count == 1


async def test_find_entry_match_is_case_and_whitespace_insensitive(fake_bot):
    # Leaderboard spells it "Ruby " (capital, trailing space); user types "ruby".
    tadoku_client.get_contest_leaderboard.side_effect = _pager(
        {0: [_entry(1, "Ruby ", 177.1)]}
    )

    entry = await leaderboard_cog._find_leaderboard_entry(fake_bot, "c1", "ruby")

    assert entry["rank"] == 1


async def test_find_entry_respects_max_page_cap(fake_bot):
    # Every page is full and never contains the target: the scan must give up at
    # the page cap rather than looping forever.
    tadoku_client.get_contest_leaderboard.side_effect = (
        lambda session, contest_id, *, page, page_size: {
            "entries": _full_page(page * leaderboard_cog.LOOKUP_PAGE_SIZE + 1),
            "total_size": 0,
        }
    )

    entry = await leaderboard_cog._find_leaderboard_entry(fake_bot, "c1", "target")

    assert entry is None
    assert tadoku_client.get_contest_leaderboard.await_count == leaderboard_cog.MAX_LOOKUP_PAGES


# ---------------------------------------------------------------------------
# _tally_scores_since / _rank_by_score (the maths behind the period leaderboards)
# ---------------------------------------------------------------------------

# A fixed cutoff used by the tally tests; timestamps below are placed relative
# to it so "inside" vs "outside" the window is explicit and deterministic.
CUTOFF = datetime(2026, 7, 1, tzinfo=timezone.utc)


def _iso(dt: datetime) -> str:
    """Render a datetime as the API's Z-suffixed UTC timestamp."""
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + "Z"


def _log(user_id, name, score, created_at, deleted=False):
    return {
        "user_id": user_id,
        "user_display_name": name,
        "score": score,
        "created_at": created_at,
        "deleted": deleted,
    }


def _log_pager(pages):
    """side_effect serving {page_number: [logs]} for list_contest_logs."""
    def _serve(session, contest_id, *, page, page_size):
        return pages.get(page, [])
    return _serve


async def test_weekly_tally_sums_scores_per_user_within_window(fake_bot):
    inside = _iso(CUTOFF + timedelta(hours=1))
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [
        _log("u1", "ruby", 10, inside),
        _log("u2", "ryun", 5, inside),
        _log("u1", "ruby", 7, inside),
    ]})

    totals = await leaderboard_cog._tally_scores_since(fake_bot, "c1", CUTOFF)

    assert totals["u1"] == ["ruby", 17.0]
    assert totals["u2"] == ["ryun", 5.0]


async def test_weekly_tally_stops_at_first_log_older_than_cutoff(fake_bot):
    # Newest-first order: a log before the cutoff ends the scan, so the older
    # in-list entry after it is never counted even though it's the same user.
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [
        _log("u1", "ruby", 10, _iso(CUTOFF + timedelta(hours=1))),
        _log("u1", "ruby", 99, _iso(CUTOFF - timedelta(seconds=1))),  # older -> stop here
        _log("u2", "ryun", 50, _iso(CUTOFF + timedelta(hours=2))),    # never reached
    ]})

    totals = await leaderboard_cog._tally_scores_since(fake_bot, "c1", CUTOFF)

    assert totals == {"u1": ["ruby", 10.0]}


async def test_weekly_tally_skips_deleted_logs(fake_bot):
    inside = _iso(CUTOFF + timedelta(hours=1))
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [
        _log("u1", "ruby", 10, inside),
        _log("u1", "ruby", 100, inside, deleted=True),
    ]})

    totals = await leaderboard_cog._tally_scores_since(fake_bot, "c1", CUTOFF)

    assert totals["u1"] == ["ruby", 10.0]


async def test_weekly_tally_pages_until_short_page(fake_bot):
    inside = _iso(CUTOFF + timedelta(hours=1))
    full_page = [_log(f"u{i}", f"user{i}", 1, inside) for i in range(leaderboard_cog.LOG_PAGE_SIZE)]
    tadoku_client.list_contest_logs.side_effect = _log_pager({
        0: full_page,
        1: [_log("late", "latecomer", 3, inside)],
    })

    totals = await leaderboard_cog._tally_scores_since(fake_bot, "c1", CUTOFF)

    assert "late" in totals
    assert tadoku_client.list_contest_logs.await_count == 2


async def test_weekly_tally_display_name_from_newest_log(fake_bot):
    # The user renamed themselves; the newest (first) log should win.
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [
        _log("u1", "NewName", 5, _iso(CUTOFF + timedelta(hours=2))),
        _log("u1", "OldName", 5, _iso(CUTOFF + timedelta(hours=1))),
    ]})

    totals = await leaderboard_cog._tally_scores_since(fake_bot, "c1", CUTOFF)

    assert totals["u1"][0] == "NewName"


async def test_tally_scores_since_skips_logs_at_or_after_until(fake_bot):
    # A bounded (past-month) window [CUTOFF, until): a newer log is skipped, an
    # in-window log is counted, and an older-than-cutoff log stops the scan. The
    # display name comes from the newest *in-window* log, not the skipped one.
    until = CUTOFF + timedelta(days=30)
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [
        _log("u1", "TooNew", 99, _iso(until + timedelta(hours=1))),     # >= until -> skip
        _log("u1", "InWindow", 10, _iso(CUTOFF + timedelta(hours=1))),  # in window -> count
        _log("u2", "TooOld", 50, _iso(CUTOFF - timedelta(seconds=1))),  # < cutoff -> stop
    ]})

    totals = await leaderboard_cog._tally_scores_since(fake_bot, "c1", CUTOFF, until=until)

    assert totals == {"u1": ["InWindow", 10.0]}


def test_rank_weekly_orders_by_score_descending():
    totals = {"u1": ["ruby", 10.0], "u2": ["ryun", 30.0], "u3": ["anja", 20.0]}

    ranked = leaderboard_cog._rank_by_score(totals)

    assert [(e["rank"], e["user_display_name"]) for e in ranked] == [
        (1, "ryun"), (2, "anja"), (3, "ruby"),
    ]


def test_rank_weekly_shares_rank_on_ties_and_skips():
    totals = {"a": ["a", 10.0], "b": ["b", 10.0], "c": ["c", 5.0]}

    ranked = leaderboard_cog._rank_by_score(totals)

    # Two tied at 10 -> both rank 1 (is_tie), next is rank 3.
    assert ranked[0]["rank"] == 1 and ranked[0]["is_tie"] is True
    assert ranked[1]["rank"] == 1 and ranked[1]["is_tie"] is True
    assert ranked[2]["rank"] == 3 and ranked[2]["is_tie"] is False


def test_rank_weekly_empty_is_empty():
    assert leaderboard_cog._rank_by_score({}) == []


# ---------------------------------------------------------------------------
# /weeklyleaderboard command
# ---------------------------------------------------------------------------

def _recent_logs(*rows):
    """Logs timestamped 'now' so they always fall inside the command's real
    (now - 7 days) window regardless of when the test runs."""
    now = _iso(datetime.now(timezone.utc))
    return [_log(uid, name, score, now) for uid, name, score in rows]


@pytest.mark.parametrize("tags", [["backlog"], ["book", " BackLog "], ["BACKLOG"]])
async def test_weekly_command_excludes_backlog_points(fake_bot, tags):
    logs = _recent_logs(("u1", "ruby", 1000), ("u1", "ruby", 5), ("u2", "ryun", 10))
    logs[0]["tags"] = tags
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: logs})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    await cog.weeklyleaderboard.callback(cog, make_interaction(guild_id=999))
    assert [(e["name"], e["score"]) for e in _rendered_card().entries] == [
        ("ryun", 10), ("ruby", 5),
    ]


async def test_weekly_command_backlog_only_is_empty(fake_bot):
    logs = _recent_logs(("u1", "ruby", 1000))
    logs[0]["tags"] = ["backlog"]
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: logs})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)
    await cog.weeklyleaderboard.callback(cog, interaction)
    assert "No points logged" in interaction.followup.send.await_args.args[0]


@pytest.mark.parametrize("tag", ["backlog", " BackLog ", "BACKLOG"])
async def test_monthly_command_excludes_backlog_points(fake_bot, tag):
    log = _log("u1", "ruby", 1000, "2026-07-05T12:00:00Z")
    log["tags"] = ["book", tag]
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [
        log,
        _log("u1", "ruby", 5, "2026-07-04T12:00:00Z"),
        _log("u2", "ryun", 10, "2026-07-03T12:00:00Z"),
    ]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    await cog.monthlyleaderboard.callback(
        cog, make_interaction(guild_id=999), month=Choice(name="July", value=7), year=2026
    )
    assert [(e["name"], e["score"], e["rank"]) for e in _rendered_card().entries] == [
        ("ryun", 10, 1), ("ruby", 5, 2),
    ]


async def test_monthly_command_backlog_only_is_empty(fake_bot):
    log = _log("u1", "ruby", 1000, "2026-07-05T12:00:00Z")
    log["tags"] = ["backlog"]
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: [log]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)
    await cog.monthlyleaderboard.callback(
        cog, interaction, month=Choice(name="July", value=7), year=2026
    )
    assert "No points logged" in interaction.followup.send.await_args.args[0]


async def test_weekly_command_defers(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 5))})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    interaction.response.defer.assert_awaited_once()


async def test_weekly_command_renders_ranked_card(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(
        ("u1", "ruby", 30), ("u2", "ryun", 10), ("u3", "anja", 20),
    )})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    # Posted as a rendered image, not an embed.
    assert isinstance(interaction.followup.send.await_args.kwargs["file"], discord.File)
    card = _rendered_card()
    assert card.title == "2026 Round 4" and card.subtitle == "last 7 days"
    ranked = [(e["rank"], e["name"], e["score"]) for e in card.entries]
    assert ranked[:3] == [(1, "ruby", 30.0), (2, "anja", 20.0), (3, "ryun", 10.0)]
    assert "3 of 3" in card.footer
    assert card.accent == "purple"


async def test_weekly_command_reports_empty_window(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: []})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    args, kwargs = interaction.followup.send.await_args
    assert "embed" not in kwargs
    assert "No points logged" in args[0]
    assert "2026 Round 4" in args[0]


async def test_weekly_command_sends_friendly_message_on_api_error(fake_bot):
    tadoku_client.list_contest_logs.side_effect = tadoku_client.TadokuAPIError("boom")
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    args, kwargs = interaction.followup.send.await_args
    assert "embed" not in kwargs
    assert "tadoku.app" in args[0]


async def test_weekly_command_uses_configured_contest(fake_bot):
    config_store.set_guild_contest(999, "configured-id", "Configured Contest")
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 5))})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    called_contest_id = tadoku_client.list_contest_logs.await_args.args[1]
    assert called_contest_id == "configured-id"
    assert "Configured Contest" in _rendered_card().title


# ---------------------------------------------------------------------------
# shame helpers (_scored_participants / _shame_slackers / _format_shame_list)
# ---------------------------------------------------------------------------


async def test_scored_participants_collects_positive_scores_and_stops_at_zero(fake_bot):
    # Leaderboard is score-descending, so the first zero ends the scan; entries
    # after it (including later zeros) are never collected.
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: [
        _entry(1, "ruby", 100.0),
        _entry(2, "ryun", 50.0),
        _entry(3, "ghost", 0.0),
        _entry(4, "also-ghost", 0.0),
    ]})

    participants = await leaderboard_cog._scored_participants(fake_bot, "c1")

    assert [p["user_display_name"] for p in participants] == ["ruby", "ryun"]


async def test_scored_participants_pages_until_short_page(fake_bot):
    tadoku_client.get_contest_leaderboard.side_effect = _pager({
        0: _full_page(1),
        1: [_entry(101, "late", 5.0)],
    })

    participants = await leaderboard_cog._scored_participants(fake_bot, "c1")

    assert len(participants) == leaderboard_cog.LOOKUP_PAGE_SIZE + 1
    assert tadoku_client.get_contest_leaderboard.await_count == 2


def test_shame_slackers_lists_participants_absent_from_weekly_totals():
    participants = [_entry(1, "ruby", 100.0), _entry(2, "ryun", 50.0), _entry(3, "anja", 10.0)]
    totals = {"u1": ["ruby", 20.0]}  # only ruby logged this week

    # ruby matched by user id and dropped; the rest kept in cumulative-rank order.
    assert leaderboard_cog._shame_slackers(participants, totals) == ["ryun", "anja"]


def test_shame_slackers_matches_by_display_name_when_ids_differ():
    # Same person logged under a different user id but the same name -> not shamed.
    participants = [_entry(1, "Ruby ", 100.0)]
    totals = {"different-id": ["ruby", 5.0]}

    assert leaderboard_cog._shame_slackers(participants, totals) == []


def test_shame_slackers_empty_when_everyone_logged():
    participants = [_entry(1, "ruby", 100.0)]
    totals = {"u1": ["ruby", 5.0]}

    assert leaderboard_cog._shame_slackers(participants, totals) == []


def test_format_shame_list_joins_names():
    assert leaderboard_cog._format_shame_list(["a", "b", "c"]) == "a, b, c"


def test_format_shame_list_caps_and_summarises_overflow():
    names = [f"n{i}" for i in range(leaderboard_cog.SHAME_LIST_LIMIT + 3)]

    out = leaderboard_cog._format_shame_list(names)

    assert out.startswith("n0, n1")
    assert "…and 3 more" in out
    # Only SHAME_LIST_LIMIT names are spelled out.
    assert f"n{leaderboard_cog.SHAME_LIST_LIMIT}" not in out


# ---------------------------------------------------------------------------
# /weeklyleaderboard shame section
# ---------------------------------------------------------------------------


async def test_weekly_command_appends_shame_field_for_slackers(fake_bot):
    # ruby logged this week; slacker has contest points but nothing this week.
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 30))})
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: [
        _entry(1, "ruby", 100.0),
        _entry(2, "slacker", 40.0),
    ]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)  # shame on by default

    await cog.weeklyleaderboard.callback(cog, interaction)

    card = _rendered_card()
    assert "Shame" in card.note_title
    assert "slacker" in card.note_body
    assert "ruby" not in card.note_body


async def test_weekly_command_omits_shame_field_when_disabled(fake_bot):
    config_store.set_guild_shame(999, False)
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 30))})
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: [
        _entry(1, "ruby", 100.0),
        _entry(2, "slacker", 40.0),
    ]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    assert _rendered_card().note_body is None
    # With shame off we don't even fetch the cumulative leaderboard.
    tadoku_client.get_contest_leaderboard.assert_not_called()


async def test_weekly_command_omits_shame_field_when_no_slackers(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 30))})
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: [_entry(1, "ruby", 100.0)]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    assert _rendered_card().note_body is None


async def test_weekly_command_still_renders_when_shame_lookup_fails(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 30))})
    tadoku_client.get_contest_leaderboard.side_effect = tadoku_client.TadokuAPIError("boom")
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    # The main ranking (from logs) still went out; only the shame section is skipped.
    card = _rendered_card()
    assert "last 7 days" in card.subtitle
    assert card.note_body is None


# ---------------------------------------------------------------------------
# /monthlyleaderboard command
# ---------------------------------------------------------------------------


async def test_monthly_command_defers(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 5))})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(cog, interaction)

    interaction.response.defer.assert_awaited_once()


async def test_monthly_command_tallies_from_start_of_month(fake_bot, monkeypatch):
    # With no args the window is the current month: cutoff is the 1st at
    # 00:00:00 UTC and until is the 1st of next month.
    captured = {}

    async def fake_tally(bot, contest_id, cutoff, until=None, *, exclude_backlog=False, titles_by_user=None):
        captured["cutoff"] = cutoff
        captured["until"] = until
        return {"u1": ["ruby", 5.0]}

    monkeypatch.setattr(leaderboard_cog, "_tally_scores_since", fake_tally)
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(cog, interaction, month=None, year=None)

    cutoff = captured["cutoff"]
    now = datetime.now(timezone.utc)
    assert (cutoff.year, cutoff.month) == (now.year, now.month)
    assert (cutoff.day, cutoff.hour, cutoff.minute, cutoff.second, cutoff.microsecond) == (1, 0, 0, 0, 0)
    assert cutoff.tzinfo == timezone.utc
    # until is the first of the following month.
    expected_until_month = (now.month % 12) + 1
    expected_until_year = now.year + (1 if now.month == 12 else 0)
    assert captured["until"] == datetime(expected_until_year, expected_until_month, 1, tzinfo=timezone.utc)


async def test_monthly_command_uses_explicit_month_and_year(fake_bot, monkeypatch):
    captured = {}

    async def fake_tally(bot, contest_id, cutoff, until=None, *, exclude_backlog=False, titles_by_user=None):
        captured["cutoff"] = cutoff
        captured["until"] = until
        return {"u1": ["ruby", 5.0]}

    monkeypatch.setattr(leaderboard_cog, "_tally_scores_since", fake_tally)
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(
        cog, interaction, month=Choice(name="June", value=6), year=2026
    )

    assert captured["cutoff"] == datetime(2026, 6, 1, tzinfo=timezone.utc)
    assert captured["until"] == datetime(2026, 7, 1, tzinfo=timezone.utc)
    card = _rendered_card()
    assert "June 2026" in card.subtitle
    assert "June 2026" in card.footer


async def test_monthly_command_defaults_year_to_current_when_only_month_given(fake_bot, monkeypatch):
    captured = {}

    async def fake_tally(bot, contest_id, cutoff, until=None, *, exclude_backlog=False, titles_by_user=None):
        captured["cutoff"] = cutoff
        return {"u1": ["ruby", 5.0]}

    monkeypatch.setattr(leaderboard_cog, "_tally_scores_since", fake_tally)
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(
        cog, interaction, month=Choice(name="January", value=1), year=None
    )

    now = datetime.now(timezone.utc)
    assert captured["cutoff"] == datetime(now.year, 1, 1, tzinfo=timezone.utc)


async def test_monthly_command_december_until_rolls_into_next_year(fake_bot, monkeypatch):
    captured = {}

    async def fake_tally(bot, contest_id, cutoff, until=None, *, exclude_backlog=False, titles_by_user=None):
        captured["until"] = until
        return {"u1": ["ruby", 5.0]}

    monkeypatch.setattr(leaderboard_cog, "_tally_scores_since", fake_tally)
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(
        cog, interaction, month=Choice(name="December", value=12), year=2025
    )

    assert captured["until"] == datetime(2026, 1, 1, tzinfo=timezone.utc)


async def test_monthly_command_renders_ranked_embed(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(
        ("u1", "ruby", 30), ("u2", "ryun", 10), ("u3", "anja", 20),
    )})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(cog, interaction)

    card = _rendered_card()
    month_label = datetime.now(timezone.utc).strftime("%B %Y")
    assert month_label in card.subtitle
    ranked = [(e["rank"], e["name"], e["score"]) for e in card.entries]
    assert ranked[:3] == [(1, "ruby", 30.0), (2, "anja", 20.0), (3, "ryun", 10.0)]
    assert "3 of 3" in card.footer
    assert month_label in card.footer


async def test_monthly_command_reports_empty_window(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: []})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(cog, interaction)

    args, kwargs = interaction.followup.send.await_args
    assert "embed" not in kwargs
    assert "No points logged" in args[0]
    assert "2026 Round 4" in args[0]


async def test_monthly_command_appends_shame_field_for_slackers(fake_bot):
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 30))})
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: [
        _entry(1, "ruby", 100.0),
        _entry(2, "slacker", 40.0),
    ]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)  # shame on by default

    await cog.monthlyleaderboard.callback(cog, interaction)

    card = _rendered_card()
    assert "Shame" in card.note_title
    assert "slacker" in card.note_body
    assert "ruby" not in card.note_body


async def test_monthly_command_uses_same_shame_toggle_as_weekly(fake_bot):
    # The /shame toggle is shared: turning it off suppresses the monthly section
    # too (and skips the cumulative leaderboard fetch entirely).
    config_store.set_guild_shame(999, False)
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 30))})
    tadoku_client.get_contest_leaderboard.side_effect = _pager({0: [
        _entry(1, "ruby", 100.0),
        _entry(2, "slacker", 40.0),
    ]})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(cog, interaction)

    assert _rendered_card().note_body is None
    tadoku_client.get_contest_leaderboard.assert_not_called()


async def test_monthly_command_uses_configured_contest(fake_bot):
    config_store.set_guild_contest(999, "configured-id", "Configured Contest")
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(("u1", "ruby", 5))})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.monthlyleaderboard.callback(cog, interaction)

    called_contest_id = tadoku_client.list_contest_logs.await_args.args[1]
    assert called_contest_id == "configured-id"
    assert "Configured Contest" in _rendered_card().title


# ---------------------------------------------------------------------------
# build_yearend_card (the year-end alert's cumulative recap)
# ---------------------------------------------------------------------------

async def test_yearend_card_renders_standings_with_podium_congrats(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100.0), _entry(2, "ryun", 90.0), _entry(3, "anja", 80.0)],
        "total_size": 3,
    }

    contest, card = await leaderboard_cog.build_yearend_card(fake_bot, guild_id=999)

    assert contest == LATEST_OFFICIAL
    assert card.title == "2026 Round 4" and card.subtitle == "Final Standings"
    assert card.accent == "gold"
    assert card.weekly_titles is None
    # Full standings in the ranked entries.
    names = [e["name"] for e in card.entries]
    assert names == ["ruby", "ryun", "anja"]
    # Top-3 podium named in the congratulations note.
    assert "ruby" in card.note_body and "ryun" in card.note_body and "anja" in card.note_body
    assert "next year" in card.note_body.lower()
    assert "3 participants" in card.footer
    # Year-end keeps the API's cumulative points without filtering individual logs.
    assert [entry["score"] for entry in card.entries] == [100, 90, 80]
    tadoku_client.list_contest_logs.assert_not_awaited()


async def test_yearend_card_none_when_no_entries(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {"entries": [], "total_size": 0}

    contest, card = await leaderboard_cog.build_yearend_card(fake_bot, guild_id=999)

    assert contest == LATEST_OFFICIAL
    assert card is None


async def test_yearend_card_handles_fewer_than_three_participants(fake_bot):
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "solo", 5.0)],
        "total_size": 1,
    }

    _contest, card = await leaderboard_cog.build_yearend_card(fake_bot, guild_id=999)

    assert "solo" in card.note_body
    assert "next year" in card.note_body.lower()


async def test_period_card_attaches_claimed_members_avatars(fake_bot):
    # ruby is claimed by Discord user 222 (whose avatar reads to bytes); the other
    # ranked name is unclaimed, so its row gets no avatar.
    from types import SimpleNamespace

    config_store.set_claim(999, 222, "ruby")
    user = SimpleNamespace(display_avatar=SimpleNamespace(read=AsyncMock(return_value=b"AVATAR")))
    fake_bot.get_user = lambda uid: user if uid == 222 else None
    fake_bot.fetch_user = AsyncMock()
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: _recent_logs(
        ("u1", "ruby", 30), ("u2", "stranger", 10),
    )})
    cog = leaderboard_cog.Leaderboard(fake_bot)
    interaction = make_interaction(guild_id=999)

    await cog.weeklyleaderboard.callback(cog, interaction)

    entries = {e["name"]: e for e in _rendered_card().entries}
    assert entries["ruby"]["avatar"] == b"AVATAR"
    assert entries["stranger"].get("avatar") is None
    fake_bot.fetch_user.assert_not_awaited()  # cache hit via get_user


async def test_yearend_card_uses_configured_contest(fake_bot):
    config_store.set_guild_contest(999, "configured-id", "Configured Contest")
    tadoku_client.get_contest_leaderboard.return_value = {
        "entries": [_entry(1, "ruby", 100.0)],
        "total_size": 1,
    }

    contest, card = await leaderboard_cog.build_yearend_card(fake_bot, guild_id=999)

    assert contest == CONFIGURED_CONTEST
    assert "Configured Contest" in card.title


# ---------------------------------------------------------------------------
# build_daily_top_card (the daily alert's top-logger spotlight)
# ---------------------------------------------------------------------------

DAY = datetime(2026, 9, 13, tzinfo=timezone.utc)


def _day_log(user_id, name, score, hour, description="Summer Pockets", deleted=False, day=DAY):
    log = _log(user_id, name, score, _iso(day + timedelta(hours=hour)), deleted=deleted)
    log["description"] = description
    return log


def _serve_day(*logs):
    """Serve ``logs`` newest-first, as the API does."""
    ordered = sorted(logs, key=lambda log: log["created_at"], reverse=True)
    tadoku_client.list_contest_logs.side_effect = _log_pager({0: ordered})


async def test_daily_card_excludes_backlog_from_winner_and_title_totals(fake_bot):
    backlog = _day_log("u1", "ruby", 1000, 20, "Old reading")
    backlog["tags"] = ["book", " BackLog "]
    _serve_day(backlog, _day_log("u1", "ruby", 5, 10), _day_log("u2", "ryun", 10, 9))
    _, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)
    assert (card.name, card.score) == ("ryun", 10)
    _serve_day(backlog, _day_log("u1", "ruby", 5, 10, "Fresh reading"))
    _, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)
    assert card.score == 5
    assert card.titles == [("Fresh reading", 5)]


async def test_daily_card_backlog_only_is_empty(fake_bot):
    backlog = _day_log("u1", "ruby", 1000, 20)
    backlog["tags"] = ["backlog"]
    _serve_day(backlog)
    _, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)
    assert card is None


async def test_daily_card_spotlights_the_top_scorer_with_their_titles(fake_bot):
    _serve_day(
        _day_log("u1", "ruby", 30, 20, "呪術廻戦"),
        _day_log("u1", "ruby", 12, 9, "Summer Pockets"),
        _day_log("u1", "ruby", 5, 8, "呪術廻戦"),
        _day_log("u2", "ryun", 20, 12),
    )

    contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert contest == LATEST_OFFICIAL
    assert card.name == "ruby"
    assert card.score == 47.0
    # Repeat logs of a title collapse into one line; most points first.
    assert card.titles == [("呪術廻戦", 35.0), ("Summer Pockets", 12.0)]
    assert card.date_label == "Sunday, September 13, 2026"
    assert card.footer == "2026 Round 4 · 2 people logged"


async def test_daily_card_counts_only_that_day_and_skips_deleted_logs(fake_bot):
    _serve_day(
        _day_log("u2", "ryun", 500, 0, day=DAY + timedelta(days=1)),   # next day: excluded
        _day_log("u1", "ruby", 10, 23),
        _day_log("u2", "ryun", 400, 22, deleted=True),                 # deleted: excluded
        _day_log("u2", "ryun", 4, 0),                                  # midnight: included
        _day_log("u2", "ryun", 900, -1),                               # previous day: excluded
    )

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card.name == "ruby" and card.score == 10.0
    assert card.footer.endswith("2 people logged")


async def test_daily_card_titles_group_case_insensitively_and_blank_is_untitled(fake_bot):
    _serve_day(
        _day_log("u1", "ruby", 3, 10, "summer  pockets"),
        _day_log("u1", "ruby", 4, 11, "Summer Pockets"),     # newest spelling wins
        _day_log("u1", "ruby", 2, 9, None),
        _day_log("u1", "ruby", 1, 8, "   "),
    )

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card.titles == [("Summer Pockets", 7.0), ("Untitled", 3.0)]


async def test_daily_card_is_none_when_nobody_logged(fake_bot):
    _serve_day()

    contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert contest == LATEST_OFFICIAL
    assert card is None


async def test_daily_card_is_none_when_nobody_earned_points(fake_bot):
    _serve_day(_day_log("u1", "ruby", 0, 10))

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card is None


async def test_daily_card_breaks_a_tie_by_name_so_retries_agree(fake_bot):
    _serve_day(_day_log("u1", "zeta", 20, 10), _day_log("u2", "Alpha", 20, 11))

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card.name == "Alpha"


async def test_daily_card_footer_is_singular_when_one_person_logged(fake_bot):
    _serve_day(_day_log("u1", "ruby", 20, 10))

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card.footer.endswith("1 person logged")


async def test_daily_card_attaches_the_claimed_top_loggers_avatar(fake_bot):
    from types import SimpleNamespace

    config_store.set_claim(999, 222, "Ruby")  # claims match names case-insensitively
    user = SimpleNamespace(display_avatar=SimpleNamespace(read=AsyncMock(return_value=b"AVATAR")))
    fake_bot.get_user = lambda uid: user if uid == 222 else None
    fake_bot.fetch_user = AsyncMock()
    _serve_day(_day_log("u1", "ruby", 30, 10))

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card.avatar == b"AVATAR"


async def test_daily_card_unclaimed_top_logger_gets_the_placeholder(fake_bot):
    _serve_day(_day_log("u1", "ruby", 30, 10))

    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert card.avatar is None


async def test_daily_card_uses_the_guilds_configured_contest(fake_bot):
    config_store.set_guild_contest(999, "configured-id", "Configured Contest")
    _serve_day(_day_log("u1", "ruby", 30, 10))

    contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=DAY)

    assert contest == CONFIGURED_CONTEST
    assert tadoku_client.list_contest_logs.await_args.args[1] == "configured-id"
    assert card.footer.startswith("Configured Contest")


async def _top_on(fake_bot, name, day, uid="u1"):
    """Build the daily card for one day where ``name`` is the sole top logger."""
    _serve_day(_day_log(uid, name, 30, 10, day=day))
    _contest, card = await leaderboard_cog.build_daily_top_card(fake_bot, 999, day_start=day)
    return card


async def test_daily_streak_is_one_on_the_first_day(fake_bot):
    card = await _top_on(fake_bot, "ruby", DAY)
    assert card.streak == 1


async def test_daily_streak_grows_on_consecutive_days_topping(fake_bot):
    await _top_on(fake_bot, "ruby", DAY - timedelta(days=1))
    card = await _top_on(fake_bot, "ruby", DAY)
    assert card.streak == 2


async def test_daily_streak_resets_after_a_missed_day(fake_bot):
    await _top_on(fake_bot, "ruby", DAY - timedelta(days=2))  # gap: no DAY-1 record
    card = await _top_on(fake_bot, "ruby", DAY)
    assert card.streak == 1


async def test_daily_streak_resets_when_a_different_person_tops(fake_bot):
    await _top_on(fake_bot, "ruby", DAY - timedelta(days=1))
    card = await _top_on(fake_bot, "ryun", DAY, uid="u2")
    assert card.streak == 1


async def test_daily_streak_is_idempotent_across_a_same_day_retry(fake_bot):
    await _top_on(fake_bot, "ruby", DAY - timedelta(days=1))
    first = await _top_on(fake_bot, "ruby", DAY)
    retry = await _top_on(fake_bot, "ruby", DAY)  # same day again (a retry)
    assert first.streak == 2 and retry.streak == 2


async def test_daily_streak_matches_names_case_insensitively(fake_bot):
    await _top_on(fake_bot, "Ruby ", DAY - timedelta(days=1))  # trailing space + case
    card = await _top_on(fake_bot, "ruby", DAY)
    assert card.streak == 2
