"""Archive an outgoing pinned contest before activating a scheduled replacement."""
from lib import config_store, tadoku_client as tadoku

PAGE_SIZE = 100
MAX_PAGES = 1000


async def prepare(bot, guild_id, now) -> bool:
    """Archive a due rollover; return True if activation is pending.

    Legacy pins inherit the last yearly-alert year when available, so a restart
    after midnight can still archive the outgoing contest. Otherwise the first
    hourly check establishes the current year without inventing historical data.
    """
    configured = config_store.get_guild_contest(guild_id)
    if configured is None:
        return False
    active_year = config_store.get_contest_year(guild_id)
    if active_year is None:
        period = config_store.get_guild_alert(guild_id, "yearly")["last_period"]
        baseline = min(now.year, period[0]) if period else now.year
        active_year = config_store.initialize_contest_year(guild_id, baseline)
    if active_year >= now.year:
        return False
    if config_store.get_yearly_participants(guild_id, active_year) is not None:
        return True

    people = []
    seen = set()
    for page in range(MAX_PAGES):
        data = await tadoku.get_contest_leaderboard(
            bot.session, configured["contest_id"], page=page, page_size=PAGE_SIZE,
        )
        entries = data.get("entries", [])
        for entry in entries:
            uid = entry["user_id"]
            if uid not in seen and entry["score"] > 0:
                people.append({"user_id": uid, "user_display_name": entry["user_display_name"],
                               "score": entry["score"]})
            seen.add(uid)
        if len(entries) < PAGE_SIZE or (page + 1) * PAGE_SIZE >= data.get("total_size", float("inf")):
            break
    else:
        raise tadoku.TadokuAPIError("Yearly participant archive exceeds scan limit")
    config_store.archive_yearly_participants(guild_id, active_year, {
        "contest_id": configured["contest_id"], "contest_title": configured["contest_title"],
        "captured_at": now.isoformat(), "participants": people,
    })
    return True
