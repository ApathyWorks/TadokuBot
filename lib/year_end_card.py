"""Large podium and personal year-in-review PNGs, rendered off the event loop."""
import asyncio
import io
from PIL import Image, ImageDraw
from lib.profile_card import _font, _circular_avatar, _oneline, _truncate
from lib.log_card import INK, MUTED as INK_SOFT, BORDER, year_color
from lib.leaderboard_card import MEDAL, PANEL_BG


def _canvas(width, height):
    image = Image.new("RGBA", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        t = y / height
        draw.line((0, y, width, y), fill=(int(22-9*t), int(32-12*t), int(45-15*t)))
    return image


def _finish(image, accent):
    mask = Image.new("L", image.size, 0)
    bounds = (0, 0, image.width-1, image.height-1)
    ImageDraw.Draw(mask).rounded_rectangle(bounds, radius=30, fill=255)
    image.putalpha(mask)
    ImageDraw.Draw(image).rounded_rectangle(bounds, radius=30, outline=accent, width=3)
    from lib.card_preview import finish
    return _png(finish(image, accent))


def _png(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def _text(draw, xy, value, size=28, color=INK, width=1000, bold=False):
    font = _font(size, bold)
    draw.text(xy, _truncate(draw, _oneline(str(value)), font, width), font=font, fill=color)


def _podium(title, year, rows, reviews):
    accent = year_color(year)
    image = _canvas(1500, 835)
    draw = ImageDraw.Draw(image)
    _text(draw, (60, 28), f"{year} · THE TOP THREE", 30, accent, 1380, True)
    _text(draw, (60, 65), "A year worth celebrating.", 46, INK, 1380, True)
    _text(draw, (60, 130), title, 32, INK_SOFT, 1380)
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
    return _finish(image, accent)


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
    height = 540 + sum(62 + 38 * len(lines) for _, lines in wrapped) + 20
    accent = year_color(year)
    image = _canvas(1120, height)
    draw = ImageDraw.Draw(image)
    _text(draw, (50, 35), f"{year} · YOUR YEAR IN REVIEW", 30, accent, 1020, True)
    avatar = _circular_avatar(row.get("avatar"), 125)
    image.paste(avatar, (50, 110), avatar)
    draw.ellipse((49, 109, 176, 236), outline=accent, width=3)
    _text(draw, (200, 120), row["name"], 44, INK, 860, True)
    _text(draw, (200, 185), title, 30, INK_SOFT, 860)
    _text(draw, (50, 255), "TOTAL POINTS", 26, INK_SOFT, 650, True)
    _text(draw, (50, 277), f"{review['points']:,.1f}", 48, accent, 650, True)
    _text(draw, (680, 280), f"{review['count']:,} logs · best streak: {review['streak']} days", 22, INK, 390)
    totals = review["totals"]
    draw.rounded_rectangle((28, 350, 1092, 490), radius=20, fill=PANEL_BG, outline=BORDER)
    for i, key in enumerate(("characters", "pages", "comic pages", "listening hours")):
        x = 50 + i * 260
        if i:
            draw.line((x-8, 380, x-8, 462), fill=BORDER, width=1)
        label = "LISTENING (H)" if key == "listening hours" else key.upper()
        _text(draw, (x + 16, 370), label, 24, INK_SOFT, 215)
        number = f"{totals.get(key, 0):,.2f}".rstrip("0").rstrip(".")
        size = 30
        while size > 12 and draw.textlength(number, font=_font(size, True)) > 215:
            size -= 1
        _text(draw, (x + 16, 415), number, size, INK, 215, True)
    y = 530
    for label, lines in wrapped:
        draw.line((50, y-12, 1070, y-12), fill=BORDER, width=1)
        _text(draw, (50, y), label, 26, accent, 1020, True)
        y += 40
        for line in lines:
            draw.text((50, y), line, font=font, fill=INK)
            y += 38
        y += 22
    return _finish(image, accent)


async def render_podium(*args):
    return await asyncio.to_thread(_podium, *args)


async def render_review(*args):
    return await asyncio.to_thread(_review, *args)
