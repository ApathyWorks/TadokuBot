"""Contest-only year review aggregation. No cross-contest user history is used."""
from collections import Counter
from datetime import timedelta

from lib.poster_client import clean_title

MEDIA = {
    "Anime": {"anime"}, "Manga": {"manga", "comic"},
    "LN / Novel": {"ln", "novel", "light novel", "light-novel"},
    "VN": {"vn"}, "Game": {"game"}, "YouTube": {"youtube"},
}


def quantities(log):
    """Keep incompatible units separate; listening sessions take precedence."""
    activity = log.get("activity") or ""
    if isinstance(activity, dict):
        activity = activity.get("name", "")
    activity = activity.casefold()
    unit = (log.get("unit_name") or "").casefold()
    amount = log.get("amount") or 0
    tags = {str(t).strip().casefold() for t in log.get("tags") or []}
    if activity == "listening" and log.get("duration_seconds") is not None:
        return {"listening hours": log["duration_seconds"] / 3600}
    if "character" in unit:
        return {"characters": amount}
    if "comic" in unit or ("page" in unit and tags & {"comic", "manga"}):
        return {"comic pages": amount}
    if "page" in unit:
        return {"pages": amount}
    if "minute" in unit and activity in ("", "listening"):
        return {"listening hours": amount / 60}
    return {unit or "units": amount}


def summarize(logs, parse_timestamp):
    totals = Counter()
    titles = {}
    media = Counter()
    dates = set()
    for log in logs:
        amounts = quantities(log)
        totals.update(amounts)
        dates.add(parse_timestamp(log["created_at"]).date())
        title = clean_title(log.get("description") or "") or "Untitled"
        item = titles.setdefault(title.casefold(), {"title": title, "count": 0, "totals": Counter()})
        item["count"] += 1
        item["totals"].update(amounts)
        tags = {str(t).strip().casefold() for t in log.get("tags") or []}
        for label, aliases in MEDIA.items():
            if tags & aliases:
                media[label] += 1
    longest = run = 0
    previous = None
    for day in sorted(dates):
        run = run + 1 if previous is not None and day == previous + timedelta(days=1) else 1
        longest = max(longest, run)
        previous = day
    favorite = min(titles.values(), key=lambda t: (-t["count"], t["title"].casefold())) if titles else None
    best = min(logs, key=lambda l: (-l.get("score", 0), l["created_at"], str(l.get("id", "")))) if logs else None
    return dict(totals=totals, points=sum(l.get("score", 0) for l in logs),
                best=best, streak=longest, favorite=favorite, media=media, count=len(logs))
