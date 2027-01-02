"""Output board measurements. Scores are supplied exclusively by Tadoku."""
import asyncio
from collections import Counter, defaultdict

from lib import log_card, tadoku_client as tadoku

RED = (255, 103, 111)
CATEGORIES = ("Output", "Creative", "Study", "Anki / SRS")


def category(log):
    tags = {str(tag).strip().lstrip("#").casefold() for tag in log.get("tags") or []}
    activity = log.get("activity") or ""
    if isinstance(activity, dict):
        activity = activity.get("name", "")
    if tags & {"anki", "srs"}:
        return "Anki / SRS"
    if tags & {"creative", "drawing", "mosha"}:
        return "Creative"
    if tags & {"tutoring", "italki", "pitch", "writing", "trpg"}:
        return "Output"
    return "Output" if activity.strip().casefold() in {"speaking", "writing"} else "Study"


async def totals(session, contest_id, max_pages):
    """One scan shared by all posters in a poll, including edits and deletions."""
    users = defaultdict(Counter)
    for page in range(max_pages):
        batch = await tadoku.list_contest_logs(session, contest_id, page=page, page_size=100)
        for log in batch:
            if log.get("deleted") or not log.get("user_id"):
                continue
            values = users[log["user_id"]]
            unit = (log.get("unit_name") or "").strip().casefold().removesuffix("s")
            amount = log.get("amount") or 0
            minutes = (log.get("duration_seconds") or 0) / 60
            if unit == "minute":
                minutes = max(minutes, amount)
            if unit in {"character", "sentence", "page"}:
                values[unit] += amount
            values[category(log)] += minutes
        if len(batch) < 100:
            return users
    raise tadoku.TadokuAPIError("Output contest log scan limit reached")


def time_label(minutes):
    hours, mins = divmod(round(minutes), 60)
    if hours:
        return f"{hours:,}h {mins:02}m"
    return "<1m" if minutes and not mins else f"{mins}m"


async def render(*, name, subtitle, avatar, summary, title, values):
    stats = [(label.upper(), time_label(values.get(label, 0))) for label in CATEGORIES]
    writing = "   ·   ".join(
        f"{values[key]:,} {key}{'' if values[key] == 1 else 's'}"
        for key in ("character", "sentence", "page") if values.get(key)
    )
    return await asyncio.to_thread(
        log_card.render, name, subtitle, avatar, 0, 0, 0, 0, summary, title, None,
        accent_override=RED, custom_stats=stats, writing=writing,
    )
