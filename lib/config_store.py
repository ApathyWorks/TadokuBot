"""Per-guild "which contest is displayed" setting, persisted as JSON.

The store includes settings, claims, retry checkpoints, future contest assignments,
and yearly positive-score participant archives. Live rankings are fetched from Tadoku. The
store is a single JSON object keyed by Discord guild id (as a string, since
JSON object keys are always strings):

    {
      "123456789": {
        "contest_id": "<uuid>",
        "contest_title": "2026 Round 4",
        "shame": true
      }
    }

Each guild's keys are independent: pinning a contest and toggling the
``/weeklyleaderboard`` shame list are separate settings that don't clobber
each other. ``shame`` is absent until a guild toggles it (the feature is on by
default).

Writes are done to a temp file and atomically renamed into place, so a crash
partway through a write can never leave a half-written / corrupt config.json.
"""

import json
import os

# Absolute path to data/config.json, resolved relative to this file so the
# store works regardless of the process's current working directory.
# __file__ -> lib/config_store.py, so two dirnames up is the project root.
_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "config.json")


def _read() -> dict:
    """Load the whole config object, or an empty dict if it doesn't exist yet.

    A missing file is the normal first-run state, not an error, so it maps to
    an empty mapping rather than raising.
    """
    if not os.path.exists(_PATH):
        return {}
    with open(_PATH, "r") as f:
        return json.load(f)


def _write(data: dict) -> None:
    """Persist the whole config object atomically.

    Writing to a sibling ``.tmp`` file and then ``os.replace``-ing it over the
    real path makes the swap atomic on POSIX: readers see either the old
    complete file or the new complete file, never a partial write.
    """
    tmp_path = f"{_PATH}.tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp_path, _PATH)


def get_guild_contest(guild_id: int) -> dict | None:
    """Return the contest configured for ``guild_id``, or ``None`` if unset.

    The returned dict has ``contest_id`` and ``contest_title`` keys. ``None``
    means the server has never run ``/set_contest`` and should fall back to the
    latest official contest.
    """
    # JSON keys are strings, so look up by the stringified guild id.
    entry = _read().get(str(guild_id))
    # A guild may have an entry with only other settings (e.g. the shame
    # toggle) and no contest pinned -- that still counts as "unset" here, so
    # callers fall back to the latest-official contest rather than crashing on a
    # missing contest_id.
    if not entry or "contest_id" not in entry:
        return None
    return entry


def set_guild_contest(guild_id: int, contest_id: str, contest_title: str) -> None:
    """Pin ``guild_id`` to a specific contest, overwriting any previous choice.

    We store the title alongside the id so ``/current_contest`` can name the
    contest without an extra API round-trip.
    """
    # Read-modify-write the whole object: load current state, update just this
    # guild's contest keys (preserving any others, e.g. the shame toggle), and
    # write it all back atomically.
    data = _read()
    entry = data.get(str(guild_id), {})
    entry["contest_id"] = contest_id
    entry["contest_title"] = contest_title
    data[str(guild_id)] = entry
    _write(data)


def get_guild_shame(guild_id: int) -> bool:
    """Whether ``/weeklyleaderboard`` appends its "shame" list for this guild.

    Defaults to ``True`` (on) for any guild that has never toggled it, matching
    the feature's default-on behaviour. A ``None`` guild id (a DM) has no stored
    setting either, so it also gets the default.
    """
    entry = _read().get(str(guild_id))
    if not entry:
        return True
    # Older entries written before this setting existed have no "shame" key;
    # treat their absence as the on-by-default state.
    return entry.get("shame", True)


def set_guild_shame(guild_id: int, enabled: bool) -> None:
    """Turn the ``/weeklyleaderboard`` shame list on/off for ``guild_id``.

    Stored alongside (not replacing) any pinned contest, so toggling shame never
    clears ``/set_contest`` and vice versa.
    """
    # Read-modify-write, preserving the guild's other keys (e.g. contest pin).
    data = _read()
    entry = data.get(str(guild_id), {})
    entry["shame"] = enabled
    data[str(guild_id)] = entry
    _write(data)


def get_daily_top(guild_id: int) -> dict | None:
    """Return the last-recorded daily top logger for ``guild_id``, or ``None``.

    The dict has ``name`` (the tadoku display name), ``streak`` (how many days in
    a row they were the top logger, up to and including ``date``), and ``date``
    (the day they last topped, as ``[year, month, day]``). Used by the daily card
    to show a multi-day streak. ``None`` means no daily card has been built yet.
    """
    entry = _read().get(str(guild_id))
    if not entry:
        return None
    return entry.get("daily_top")


def set_daily_top(guild_id: int, name: str, streak: int, date: list[int]) -> None:
    """Record ``guild_id``'s daily top logger and their current streak.

    Stored alongside the guild's other settings (contest pin, shame toggle,
    alerts), so it never clears them. ``date`` is ``[year, month, day]`` for the
    day just recapped, letting the next day tell whether the streak continues.
    """
    data = _read()
    entry = data.get(str(guild_id), {})
    entry["daily_top"] = {"name": name, "streak": streak, "date": date}
    data[str(guild_id)] = entry
    _write(data)


# The automatic alerts, each configured independently per guild. All of them share
# one on/off switch and channel via ``/alerts``, but keep their own ``last_period``
# marker so they fire on their own boundaries (midnight / Monday / the 1st / Jan 1).
# ``daily`` comes first so a Monday's day recap posts ahead of the week's wrap-up.
ALERT_KINDS = ("daily", "weekly", "monthly", "yearly")

# Kinds added after ``/alerts`` shipped, mapped to the kind whose switch and
# channel they follow until a guild's own settings for them are written. A guild
# that turned alerts on before ``daily`` existed has no daily entry; rather than
# stay silent until an admin re-runs ``/alerts on``, its daily alert follows the
# weekly one (the representative kind ``/alerts status`` reports). The next
# ``/alerts on|off`` writes daily's own settings, ending the fallback.
_ALERT_FALLBACK = {"daily": "weekly"}


def get_guild_alert(guild_id: int, kind: str) -> dict:
    """Return a guild's settings for the ``kind`` (one of ``ALERT_KINDS``) alert.

    Always returns a dict with all three keys so callers never have to guard for
    absence:

      * ``enabled``     -- whether the alert posts automatically (default False).
      * ``channel_id``  -- the channel to post in (int), or ``None`` if unset.
      * ``last_period`` -- the last period already posted, as ``[year, month,
        day]`` (daily), ``[year, week]`` (weekly), ``[year, month]`` (monthly) or
        ``[year]`` (yearly), or ``None`` if never posted. The scheduler uses this
        to fire once per period and to avoid re-posting.

    A kind in ``_ALERT_FALLBACK`` takes ``enabled``/``channel_id`` from the kind it
    follows for as long as its own entry lacks them (never ``last_period``, which
    is always per-kind).
    """
    if kind not in ALERT_KINDS:
        raise ValueError(f"unknown alert kind: {kind!r}")
    entry = _read().get(str(guild_id)) or {}
    alerts = entry.get("alerts") or {}
    settings = alerts.get(kind) or {}
    followed = alerts.get(_ALERT_FALLBACK.get(kind)) or {}
    return {
        "enabled": settings.get("enabled", followed.get("enabled", False)),
        "channel_id": settings.get("channel_id", followed.get("channel_id")),
        "last_period": settings.get("last_period"),
        **({"year_end_progress": settings["year_end_progress"]} if "year_end_progress" in settings else {}),
    }


def set_guild_alert(guild_id: int, kind: str, **fields) -> None:
    """Update some of a guild's ``kind`` wrap-up settings, leaving the rest as-is.

    Accepts ``enabled``, ``channel_id``, ``last_period``, and the resumable
    ``year_end_progress`` checkpoint as keyword
    args and merges them into the stored settings, preserving the guild's other
    keys (contest pin, shame toggle, the other alert kind). This partial-update
    shape lets the scheduler bump only ``last_period`` without disturbing the
    admin's ``enabled``/``channel_id`` choices.
    """
    if kind not in ALERT_KINDS:
        raise ValueError(f"unknown alert kind: {kind!r}")
    unknown = set(fields) - {"enabled", "channel_id", "last_period", "year_end_progress"}
    if unknown:
        raise ValueError(f"unknown alert field(s): {sorted(unknown)}")
    data = _read()
    entry = data.get(str(guild_id), {})
    alerts = entry.setdefault("alerts", {})
    alerts.setdefault(kind, {}).update(fields)
    data[str(guild_id)] = entry
    _write(data)


def guilds_with_alerts() -> list[int]:
    """Return the ids of guilds that have any wrap-up alert configured.

    Lets the scheduler iterate just the guilds it might need to post for,
    without loading or reasoning about every stored guild. Only guilds with an
    ``alerts`` section are returned (whether enabled or not -- the caller checks
    ``enabled`` per kind).
    """
    return [int(gid) for gid, entry in _read().items() if entry.get("alerts")]


# ---------------------------------------------------------------------------
# Live log feed (the /log command)
# ---------------------------------------------------------------------------

_LOGFEED_FIELDS = {"enabled", "channel_id", "rank_snapshot", "stream"}


def get_second_contest(guild_id: int) -> dict | None:
    return (_read().get(str(guild_id)) or {}).get("second_contest")


def set_second_contest(guild_id: int, contest_id: str, title: str) -> None:
    data = _read()
    guild = data.setdefault(str(guild_id), {})
    previous = guild.get("second_contest", {})
    guild["second_contest"] = {
        "id": contest_id, "title": title,
        "stream": previous.get("stream") if previous.get("id") == contest_id else None,
    }
    _write(data)


def save_stream(guild_id: int, stream: dict, second: bool) -> None:
    if not second:
        set_guild_logfeed(guild_id, stream=stream)
        return
    data = _read()
    board = data[str(guild_id)].get("second_contest")
    if board and board["id"] == stream["contest_id"]:
        board["stream"] = stream
        _write(data)


def get_guild_logfeed(guild_id: int) -> dict:
    """Return a guild's live-log-feed settings, defaulting every key.

      * ``enabled``    -- whether the feed posts new logs automatically (default False).
      * ``channel_id`` -- the channel to post logs in (int), or ``None`` if unset.
      * ``rank_snapshot`` -- the last-seen leaderboard positions, used to detect
        rank-change callouts: ``{"contest_id": id, "ranks": {user_id: rank}}`` for
        the top slice, or ``None`` if never captured (or the pinned contest changed).
      * ``stream`` -- where the poller is in the contest's event feed, and which
        Discord messages it posted for which logs, or ``None`` if never seeded::

            {"contest_id": id,
             "cursor": event_id_or_None,      # None: reseed to "now" next poll
             "messages": {log_id: {"channel_id": int, "card": message_id,
                                   "links": message_id_or_None}}}

        ``messages`` lets a later event edit or delete the post for its log.

    Configs written before the event feed may still carry a ``last_seen``
    timestamp; it's ignored, and the next poll seeds a stream instead.
    """
    entry = _read().get(str(guild_id)) or {}
    settings = entry.get("logfeed") or {}
    return {
        "enabled": settings.get("enabled", False),
        "channel_id": settings.get("channel_id"),
        "rank_snapshot": settings.get("rank_snapshot"),
        "stream": settings.get("stream"),
    }


def set_guild_logfeed(guild_id: int, **fields) -> None:
    """Update some of a guild's log-feed settings, leaving the rest as-is.

    Accepts any of ``enabled`` / ``channel_id`` / ``rank_snapshot`` / ``stream``
    and merges them into the stored settings, preserving the guild's other keys
    (contest, shame, alerts). This partial shape lets the poller save only
    ``stream`` / ``rank_snapshot`` without touching the admin's
    ``enabled``/``channel_id`` choices.

    ponytail: the whole file is rewritten on every save and ``stream.messages``
    grows by one entry per posted log until the contest changes (~90 bytes each,
    ~0.5 MB at 5,000 logs). Move the map to sqlite3, or prune entries by message
    snowflake age, if config.json reaches a few MB.
    """
    unknown = set(fields) - _LOGFEED_FIELDS
    if unknown:
        raise ValueError(f"unknown logfeed field(s): {sorted(unknown)}")
    data = _read()
    entry = data.get(str(guild_id), {})
    feed = entry.setdefault("logfeed", {})
    board = entry.get("second_contest")
    if fields.get("enabled") and not feed.get("enabled") and board and board.get("stream"):
        board["stream"]["cursor"] = None
    feed.update(fields)
    data[str(guild_id)] = entry
    _write(data)


def guilds_with_logfeed() -> list[int]:
    """Return the ids of guilds that have the log feed configured.

    Lets the poller iterate just the guilds it might post for. Only guilds with a
    ``logfeed`` section are returned (whether enabled or not -- the caller checks
    ``enabled``).
    """
    return [int(gid) for gid, entry in _read().items() if entry.get("logfeed")]


# ---------------------------------------------------------------------------
# Tadoku-username <-> Discord-user claims (the /claim command family)
# ---------------------------------------------------------------------------


def get_guild_claims(guild_id: int) -> dict[str, str]:
    """Return a guild's claim map: ``{discord_user_id_str: tadoku_username}``.

    A copy, so callers can read/iterate freely without mutating stored state.
    Missing/never-claimed guilds return an empty dict. Enforcing "one claim per
    user, each username claimed once" is the caller's job (the ``claims`` cog),
    which reads this map to check both directions before writing.
    """
    entry = _read().get(str(guild_id)) or {}
    return dict(entry.get("claims") or {})


def set_claim(guild_id: int, user_id: int, username: str) -> None:
    """Link a Discord user to a tadoku username, preserving the guild's other keys.

    Overwrites any previous claim for ``user_id``; callers that require "one claim
    per user" check first. The username is stored as given (typically the
    leaderboard's canonical spelling) so it can be displayed verbatim.
    """
    data = _read()
    entry = data.get(str(guild_id), {})
    entry.setdefault("claims", {})[str(user_id)] = username
    data[str(guild_id)] = entry
    _write(data)


def remove_claim(guild_id: int, user_id: int) -> str | None:
    """Drop ``user_id``'s claim; return the username removed, or ``None`` if none.

    Returning the freed username lets the caller confirm exactly what was
    unclaimed. A no-op (user had no claim) leaves the file untouched.
    """
    data = _read()
    entry = data.get(str(guild_id))
    if not entry:
        return None
    claims = entry.get("claims") or {}
    removed = claims.pop(str(user_id), None)
    if removed is not None:
        data[str(guild_id)] = entry
        _write(data)
    return removed


# Yearly contest assignments and immutable participant snapshots.
def get_scheduled_contests(guild_id: int) -> dict:
    return (_read().get(str(guild_id)) or {}).get("scheduled_contests", {})


def schedule_guild_contest(guild_id: int, year: int, contest_id: str, contest_title: str) -> None:
    """Save a future assignment without touching the active contest."""
    data = _read()
    entry = data.setdefault(str(guild_id), {})
    entry.setdefault("scheduled_contests", {})[str(year)] = {
        "contest_id": contest_id, "contest_title": contest_title,
    }
    _write(data)


def get_contest_year(guild_id: int) -> int | None:
    return (_read().get(str(guild_id)) or {}).get("contest_year")


def initialize_contest_year(guild_id: int, year: int) -> int:
    """Migrate an existing pin once; never reset its rollover marker on restart."""
    data = _read()
    entry = data.setdefault(str(guild_id), {})
    if "contest_year" not in entry:
        entry["contest_year"] = year
        _write(data)
    return entry["contest_year"]


def get_yearly_participants(guild_id: int, year: int) -> dict | None:
    """Return the archived contest and positive-score participants, or None."""
    return ((_read().get(str(guild_id)) or {}).get("yearly_participants") or {}).get(str(year))


def get_participation_years(guild_id: int, user_id: str, current_year: int) -> list[int]:
    """Earned year badges, matched by stable Tadoku ID within this guild."""
    if not user_id:
        return []
    archives = (_read().get(str(guild_id)) or {}).get("yearly_participants", {})
    return sorted(
        int(year) for year, snapshot in archives.items()
        if year.isdigit() and 2026 <= int(year) <= current_year
        and any(person.get("user_id") == user_id and person.get("score", 0) > 0
                for person in snapshot.get("participants", []))
    )


def archive_yearly_participants(guild_id: int, year: int, snapshot: dict) -> None:
    """Write once: retries never replace a successfully archived year's roster."""
    data = _read()
    archives = data.setdefault(str(guild_id), {}).setdefault("yearly_participants", {})
    if str(year) not in archives:
        archives[str(year)] = snapshot
        _write(data)


def guilds_with_contest_pins() -> list[int]:
    return [int(gid) for gid, entry in _read().items() if entry.get("contest_id")]


def activate_scheduled_contest(guild_id: int, year: int) -> None:
    """Advance the year and activate the latest due assignment in one atomic write."""
    data = _read()
    entry = data[str(guild_id)]
    previous_year = entry["contest_year"]
    if previous_year >= year:
        return
    if str(previous_year) not in entry.get("yearly_participants", {}):
        raise ValueError("Archive the outgoing contest before advancing its year")
    scheduled = entry.get("scheduled_contests", {})
    due = [int(y) for y in scheduled if previous_year < int(y) <= year]
    if due:
        entry.update(scheduled[str(max(due))])
        for target in due:
            del scheduled[str(target)]
    entry["contest_year"] = year
    _write(data)
