"""Editorial log-feed cards. Presentation only: all values come from the caller."""
import io
import re
from datetime import datetime, timezone
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter, ImageOps

from lib.profile_card import _font, _oneline, _circular_avatar, _format_count

WIDTH, HEIGHT, SCALE = 1280, 656, 2
INK = (241, 245, 249)
MUTED = (185, 197, 213)
BORDER = (48, 61, 78)
MINT = (126, 230, 199)
# Stable ten-year cycle: changing the order would recolor earned history.
YEAR_COLORS = (
    (150, 128, 226),  # 2026: original card purple
    MINT,            # 2027: redesigned card green
    (126, 195, 245), # blue
    (246, 193, 112), # amber
    (240, 145, 167), # rose
    (107, 215, 220), # cyan
    (241, 164, 119), # peach
    (184, 215, 121), # lime
    (216, 159, 230), # orchid
    (169, 183, 244), # periwinkle
)


def year_color(year):
    return YEAR_COLORS[(year - 2026) % len(YEAR_COLORS)]


@lru_cache(maxsize=40)
def font(size, bold=False):
    return _font(size * SCALE, bold)


def fit_text(draw, text, face, width):
    """Bound arbitrary user text using a binary search, including unspaced CJK."""
    text = _oneline(text)
    if draw.textlength(text, font=face) <= width * SCALE:
        return text
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if draw.textlength(text[:mid] + "…", font=face) <= width * SCALE:
            low = mid
        else:
            high = mid - 1
    return text[:low].rstrip() + "…"


def title_lines(draw, text, face, width):
    """Two balanced lines, preferring word breaks but supporting Japanese titles."""
    text = _oneline(text) or "Untitled"
    if draw.textlength(text, font=face) <= width * SCALE:
        return [text]
    first = fit_text(draw, text, face, width)
    cut = len(first.rstrip("…"))
    word_break = text.rfind(" ", 0, cut + 1)
    if word_break > cut // 2:
        cut = word_break
    return [text[:cut].rstrip(), fit_text(draw, text[cut:].lstrip(), face, width)]


def log_parts(line):
    """Separate the existing log summary; unfamiliar input remains visible."""
    parts = [part.strip() for part in _oneline(line).split("·") if part.strip()]
    points = ""
    if parts and re.fullmatch(r"\+?-?\d+(?:\.\d+)? pts", parts[-1]):
        points = parts.pop().removesuffix(" pts")
    tags = parts.pop(0) if parts and parts[0].startswith("#") else ""
    activity = parts.pop(0) if parts and parts[0].casefold() in {"reading", "listening", "speaking", "study", "writing"} else ""
    return activity, tags, " · ".join(parts), points


def _decode(data):
    if not data:
        return None
    try:
        with Image.open(io.BytesIO(data)) as source:
            return ImageOps.exif_transpose(source).convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def render(display_name, subtitle, avatar_bytes, characters, pages, comic_pages,
           listening_hours, this_log, title, poster_bytes,
           participation_years=(), card_year=None, card_date=None, *,
           accent_override=None, custom_stats=None, writing=""):
    S = SCALE
    card_date = card_date if card_date is not None else datetime.now(timezone.utc).date()
    card_year = card_year if card_year is not None else card_date.year
    years = sorted({year for year in participation_years if 2026 <= year <= card_year})
    badge_rows = (len(years) + 12) // 13
    height = HEIGHT + (28 + badge_rows * 44 if years else 0)
    activity, tags, quantity, points = log_parts(this_log)
    accent = accent_override or year_color(card_year)
    if writing:
        height += 56
    poster = _decode(poster_bytes)

    # A quiet midnight gradient with a soft trace of the material's own colors.
    base = Image.new("RGB", (WIDTH, height))
    gradient = ImageDraw.Draw(base)
    for y in range(height):
        t = y / height
        gradient.line((0, y, WIDTH, y), fill=(int(22 - 9*t), int(32 - 12*t), int(45 - 15*t)))
    if poster is not None:
        ambient = ImageOps.fit(poster, (WIDTH, height)).filter(ImageFilter.GaussianBlur(70))
        base = Image.blend(base, ambient, 0.10)
    image = base.resize((WIDTH*S, height*S), Image.Resampling.BICUBIC).convert("RGBA")
    draw = ImageDraw.Draw(image)

    def box(bounds, fill, outline=None, radius=16, width=1):
        draw.rounded_rectangle(tuple(round(v*S) for v in bounds), radius=radius*S,
                               fill=fill, outline=outline, width=width*S)

    def text(x, y, value, size, color=INK, bold=False, width=1100):
        face = font(size, bold)
        draw.text((x*S, y*S), fit_text(draw, str(value), face, width), font=face, fill=color, anchor="lt")

    def line(coords, color=BORDER, width=1):
        draw.line(tuple(round(v*S) for v in coords), fill=color, width=width*S)

    # Identity is immediately recognizable, without competing with the new log.
    avatar = _circular_avatar(avatar_bytes, 76*S)
    image.alpha_composite(avatar, (44*S, 32*S))
    draw.ellipse((43*S, 31*S, 121*S, 109*S), outline=accent, width=2*S)
    if _decode(avatar_bytes) is None:
        initial = (_oneline(display_name) or "?")[0].upper()
        draw.text((82*S, 70*S), initial, font=font(30, True), fill=INK, anchor="mm")
    text(144, 32, display_name, 36, bold=True, width=760)
    text(144, 82, subtitle, 26, MUTED, width=1040)
    box((946, 28, 1236, 78), (31, 49, 57), radius=19)
    date_label = card_date.isoformat() + " UTC"
    date_face = font(22, True)
    # Center the complete dot + gap + text group using the visible glyph bounds.
    left, top, right, bottom = draw.textbbox((0, 0), date_label, font=date_face)
    group_width = 6*S + 9*S + right - left
    group_x = 1091*S - group_width / 2
    center_y = 53*S
    draw.ellipse((group_x, center_y-3*S, group_x+6*S, center_y+3*S), fill=accent)
    draw.text((group_x+15*S-left, center_y-(bottom-top)/2-top),
              date_label, font=date_face, fill=accent)
    line((44, 132, 1236, 132))

    content_width = 850 if poster is not None else 1192
    # Activity and original tags retain their own readable line above the title.
    text(44, 165, (activity or "NEW ENTRY").upper(), 24, accent, True, content_width)
    if tags:
        offset = draw.textlength((activity or "NEW ENTRY").upper(), font=font(24, True)) / S + 28
        text(44 + offset, 165, tags, 24, MUTED, width=content_width-offset)
    title_face = font(48, True)
    display_title = re.sub(r"https?://\S+", "", title or "").strip()
    lines = title_lines(draw, display_title, title_face, content_width)
    title_y = 243 if len(lines) == 1 else 212
    for i, title_line in enumerate(lines):
        draw.text((44*S, (title_y + i*65)*S), title_line, font=title_face, fill=INK, anchor="lt")

    # Points are the focal number; quantity is kept as-is (including tracked time).
    line((44, 365, 44 + content_width, 365))
    if points:
        text(44, 393, "POINTS EARNED", 22, MUTED, True, 260)
        point_size = 56
        while point_size > 24 and draw.textlength(points, font=font(point_size, True)) > 275*S:
            point_size -= 2
        text(40, 419, points, point_size, accent, True, 280)
        detail_x = 354
        line((322, 399, 322, 478))
    else:
        detail_x = 44
    text(detail_x, 393, "THIS SESSION", 22, MUTED, True, content_width-(detail_x-44))
    detail_width = content_width-(detail_x-44)
    for i, detail in enumerate(title_lines(draw, quantity or activity or "—", font(25, True), detail_width)):
        text(detail_x, 425+i*34, detail, 25, INK, True, detail_width)

    if poster is not None:
        # Preserve the complete cover rather than cropping its title or artwork.
        x, y, w, h = 958, 155, 278, 340
        box((x-5, y-5, x+w+5, y+h+5), (10, 17, 26), BORDER, 19)
        backing = ImageOps.fit(poster, (w*S, h*S)).filter(ImageFilter.GaussianBlur(22*S))
        backing = Image.blend(backing, Image.new("RGB", backing.size, (9, 14, 23)), .55).convert("RGBA")
        art = ImageOps.contain(poster, (w*S, h*S), Image.Resampling.LANCZOS)
        backing.paste(art, ((w*S-art.width)//2, (h*S-art.height)//2))
        mask = Image.new("L", backing.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, w*S-1, h*S-1), radius=14*S, fill=255)
        backing.putalpha(mask)
        image.alpha_composite(backing, (x*S, y*S))
        box((x, y, x+w, y+h), None, (81, 91, 109), 14)

    # One coherent strip of totals, with ample room for every metric.
    box((28, 526, 1252, 628), (23, 33, 46), (43, 55, 72), 20)
    stats = custom_stats or [("CHARACTERS", _format_count(characters)), ("PAGES", _format_count(pages)),
             ("COMIC PAGES", _format_count(comic_pages)), ("LISTENING", f"{listening_hours:,.1f}h")]
    for i, (label, value) in enumerate(stats):
        x = 54 + 306*i
        if i:
            line((x-26, 550, x-26, 604), (48, 61, 78))
        text(x, 546, label, 22, MUTED, True, 245)
        size = 32
        while size > 14 and draw.textlength(value, font=font(size, True)) > 250*S:
            size -= 1
        text(x, 572, value, size, INK, True, 250)

    if writing:
        text(44, 648, "WRITING", 22, accent, True)
        text(188, 648, writing, 24, INK, True, 1048)

    if years:
        text(44, 648, "PARTICIPATION", 20, MUTED, True)
        for i, year in enumerate(years):
            x, y = 44 + (i % 13)*92, 674 + (i // 13)*44
            box((x, y, x+80, y+32), year_color(year), radius=7)
            draw.text(((x+40)*S, (y+16)*S), str(year), font=font(24, True),
                      fill=(15, 24, 34), anchor="mm")

    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, WIDTH*S-1, height*S-1), radius=30*S, fill=255)
    image.putalpha(mask)
    box((.5, .5, WIDTH-.5, height-.5), None, accent, 30, width=3)
    image = image.resize((WIDTH, height), Image.Resampling.LANCZOS)
    result = io.BytesIO()
    from lib.card_preview import finish
    finish(image, accent).save(result, format="PNG")
    return result.getvalue()
