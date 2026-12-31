"""Large podium and personal year-in-review PNGs, rendered off the event loop."""
import asyncio
import io
from PIL import Image, ImageDraw
from lib.profile_card import BG, INK, INK_SOFT, PANEL_BG, _font, _circular_avatar, _oneline, _truncate
from lib.leaderboard_card import MEDAL, GOLD


def _png(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def _text(draw, xy, value, size=28, color=INK, width=1000, bold=False):
    font = _font(size, bold)
    draw.text(xy, _truncate(draw, _oneline(str(value)), font, width), font=font, fill=color)


def _podium(title, year, rows, reviews):
    image = Image.new("RGB", (1500, 880), BG)
    draw = ImageDraw.Draw(image)
    _text(draw, (60, 40), f"{year} · THE TOP THREE", 52, GOLD, 1380, True)
    _text(draw, (60, 110), title, 30, INK_SOFT, 1380)
    for i, row in enumerate(rows):
        x = 45 + i * 480
        color = MEDAL[i + 1]
        draw.rounded_rectangle((x, 190, x + 450, 790), radius=24, fill=PANEL_BG, outline=color, width=6)
        _text(draw, (x + 30, 220), ("1ST", "2ND", "3RD")[i], 46, color, 400, True)
        avatar = _circular_avatar(row.get("avatar"), 220)
        image.paste(avatar, (x + 122, 310), avatar)
        draw.ellipse((x + 118, 306, x + 346, 534), outline=color, width=5)
        _text(draw, (x + 25, 575), row["name"], 36, INK, 415, True)
        points = reviews[row["user_id"]]["points"]
        _text(draw, (x + 25, 645), f"{points:,.1f} pts", 46, color, 415, True)
        _text(draw, (x + 25, 715), f"{reviews[row['user_id']]['count']:,} logs", 26, INK_SOFT, 415)
    _text(draw, (60, 820), "Selected contest · UTC calendar year · equal scores ordered by name", 24, INK_SOFT, 1380)
    return _png(image)


def _wrap(text, width, font):
    # Character-aware wrapping also handles unspaced Japanese descriptions.
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    lines, line = [], ""
    for char in _oneline(text):
        if line and draw.textlength(line + char, font=font) > width:
            lines.append(line)
            line = ""
        line += char
    return lines + [line or "—"]


def _review(title, year, row, review):
    best = review["best"]
    favorite = review["favorite"]
    best_text = (f"{best.get('description') or 'Untitled'} · {best.get('score', 0):,.1f} points"
                 if best else "No logs this year")
    favorite_text = "No logs this year"
    if favorite:
        amounts = " · ".join(f"{v:,.2f} {k}" for k, v in sorted(favorite["totals"].items()))
        favorite_text = f"{favorite['title']} · {favorite['count']:,} logs · {amounts}"
    media = review["media"]
    highest = max(media.values(), default=0)
    winners = " / ".join(k for k, v in media.items() if v == highest) if highest else "No matching media tags"
    sections = [
        ("HIGHEST-SCORING LOG", best_text),
        ("MOST-LOGGED TITLE", favorite_text),
        ("FAVORITE MEDIA · BY LOG COUNT", f"{winners}" + (f" · {highest:,} logs" if highest else "")),
        ("MEDIA BREAKDOWN", " · ".join(f"{k}: {media.get(k, 0):,}" for k in ("Anime", "Manga", "LN / Novel", "VN", "Game", "YouTube"))),
    ]
    font = _font(28)
    wrapped = [(label, _wrap(value, 1000, font)) for label, value in sections]
    height = 540 + sum(62 + 38 * len(lines) for _, lines in wrapped) + 80
    image = Image.new("RGB", (1120, height), BG)
    draw = ImageDraw.Draw(image)
    draw.rectangle((0, 0, 10, height), fill=GOLD)
    _text(draw, (50, 35), f"{year} · YOUR YEAR IN REVIEW", 38, GOLD, 1020, True)
    avatar = _circular_avatar(row.get("avatar"), 125)
    image.paste(avatar, (50, 110), avatar)
    _text(draw, (200, 120), row["name"], 44, INK, 860, True)
    _text(draw, (200, 185), title, 25, INK_SOFT, 860)
    _text(draw, (50, 270), f"{review['points']:,.1f} POINTS", 40, GOLD, 650, True)
    _text(draw, (680, 280), f"{review['count']:,} logs · best streak: {review['streak']} days", 22, INK, 390)
    totals = review["totals"]
    for i, key in enumerate(("characters", "pages", "comic pages", "listening hours")):
        x = 50 + i * 260
        draw.rounded_rectangle((x, 350, x + 245, 480), radius=16, fill=PANEL_BG)
        _text(draw, (x + 16, 370), key.upper(), 20, INK_SOFT, 215)
        number = f"{totals.get(key, 0):,.2f}".rstrip("0").rstrip(".")
        size = 30
        while size > 12 and draw.textlength(number, font=_font(size, True)) > 215:
            size -= 1
        _text(draw, (x + 16, 415), number, size, INK, 215, True)
    y = 530
    for label, lines in wrapped:
        _text(draw, (50, y), label, 21, GOLD, 1020, True)
        y += 40
        for line in lines:
            draw.text((50, y), line, font=font, fill=INK)
            y += 38
        y += 22
    _text(draw, (50, y + 10), "Selected contest only · UTC dates · longest consecutive logging streak", 22, INK_SOFT, 1020)
    return _png(image)


async def render_podium(*args):
    return await asyncio.to_thread(_podium, *args)


async def render_review(*args):
    return await asyncio.to_thread(_review, *args)
