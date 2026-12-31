"""Render log entries and compact profile stats using the same caller-supplied data.

Log entries delegate to ``lib.log_card`` for the editorial layout. Stats-only
commands retain their compact layout. Shared font, avatar, and drawing helpers
are also used by the leaderboard and year-end renderers. Rendering stays off
the event loop and never performs network requests.
"""

import asyncio
import io
from datetime import date
from typing import Optional

from PIL import Image, ImageChops, ImageDraw, ImageFont

# Everything is authored in logical pixels and multiplied by SCALE when drawn,
# then the canvas is downsampled back to logical size for crisp antialiasing.
SCALE = 2
WIDTH = 1040
# Height of the log-less "stats card" (the /card command): the layout ends after
# the stat row, with a bottom margin mirroring the top -- so 160 (stat row top) +
# 108 (panel height) + 44 (top margin) = 312. Keeps the same header + stat row as
# the full card, just without the callout and the extra breathing room below it.
STATS_ONLY_HEIGHT = 160 + 108 + 44

# Outer margin used to align everything: the avatar's left edge, the content's
# right edge, and the top/bottom breathing room all key off it.
MARGIN = 40

# Palette: a dark charcoal ground with near-white ink and a purple accent, so the
# card reads comfortably (and doesn't glare) in a Discord channel.
BG = (30, 31, 38)
INK = (236, 237, 242)
INK_SOFT = (185, 197, 213)
HAIRLINE = (56, 58, 68)
PANEL_BG = (40, 42, 51)
ACCENT = (150, 128, 226)
PLACEHOLDER_BG = (58, 60, 72)

# Font file candidates, best first, per weight. CJK-capable faces come first
# (they cover Latin *and* Japanese, so material titles render) -- Noto Sans CJK on
# Linux/Docker, Yu Gothic / Meiryo / MS Gothic on Windows, Hiragino on macOS --
# then Latin-only fallbacks, then ``load_default`` so rendering never fails for
# lack of a font. (Without a CJK face a Japanese title falls back to tofu boxes.)
_FONT_FILES = {
    False: [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
        "C:/Windows/Fonts/YuGothR.ttc", "C:/Windows/Fonts/meiryo.ttc", "C:/Windows/Fonts/msgothic.ttc",
        "/System/Library/Fonts/ヒラギノ角ゴシック W3.ttc",
        "DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "arial.ttf",
        "/System/Library/Fonts/Supplemental/Arial.ttf",
    ],
    True: [
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
        "C:/Windows/Fonts/YuGothB.ttc", "C:/Windows/Fonts/meiryob.ttc", "C:/Windows/Fonts/msgothic.ttc",
        "DejaVuSans-Bold.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "arialbd.ttf",
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    ],
}


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    """Load a scalable font at ``size`` (already scaled), preferring a real TTF."""
    for path in _FONT_FILES[bold]:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def _oneline(text: str) -> str:
    """Collapse all whitespace (incl. newlines/tabs) to single spaces and strip.

    Pillow's single-line text drawing raises "can't measure length of multiline
    text" on any embedded newline, and log titles sometimes contain them, so every
    string drawn on the card is flattened to one line first.
    """
    return " ".join((text or "").split())


def _truncate(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, max_width: int) -> str:
    """Trim ``text`` (adding an ellipsis) so it fits within ``max_width`` pixels."""
    if draw.textlength(text, font=font) <= max_width:
        return text
    ell = "…"
    while text and draw.textlength(text + ell, font=font) > max_width:
        text = text[:-1]
    return text + ell


def _format_count(n: float) -> str:
    """Human-readable count: 6,600,000 -> "6.6M", 12,300 -> "12.3k", 812 -> "812"."""
    n = int(round(n))
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 10_000:
        return f"{n / 1_000:.1f}k"
    return f"{n:,}"


def _circular_avatar(avatar_bytes: Optional[bytes], size: int) -> Image.Image:
    """Return a ``size``x``size`` RGBA circular avatar (a placeholder disc if the
    bytes are missing or unreadable)."""
    over = size * 4  # oversample the mask for a smooth edge
    mask = Image.new("L", (over, over), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, over, over), fill=255)
    mask = mask.resize((size, size), Image.LANCZOS)

    source: Optional[Image.Image] = None
    if avatar_bytes:
        try:
            source = Image.open(io.BytesIO(avatar_bytes)).convert("RGB")
        except Exception:  # noqa: BLE001 -- any decode failure -> placeholder
            source = None
    if source is None:
        source = Image.new("RGB", (size, size), PLACEHOLDER_BG)
    else:
        # Center-crop to a square, then scale to the target size.
        w, h = source.size
        side = min(w, h)
        source = source.crop(
            ((w - side) // 2, (h - side) // 2, (w - side) // 2 + side, (h - side) // 2 + side)
        ).resize((size, size), Image.LANCZOS)

    out = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    out.paste(source, (0, 0), mask)
    return out


def _draw_stat(draw: ImageDraw.ImageDraw, box, label: str, value: str) -> None:
    """Draw one stat panel (rounded card with a small label over a big value).

    Sized to fit four panels across the content row.
    """
    x0, y0, x1, y1 = box
    draw.rounded_rectangle(box, radius=14 * SCALE, fill=PANEL_BG, outline=HAIRLINE, width=SCALE)
    draw.text((x0 + 18 * SCALE, y0 + 22 * SCALE), _truncate(draw, label.upper(), _font(18 * SCALE, True), x1-x0-24*SCALE), font=_font(18 * SCALE, bold=True), fill=INK_SOFT)
    draw.text((x0 + 18 * SCALE, y0 + 48 * SCALE), value, font=_font(28 * SCALE, bold=True), fill=INK)


def _clip_to_rounded_border(
    image: Image.Image,
    box,
    radius: int,
    outline,
    width: int,
) -> None:
    """Clip ``image`` to ``box`` and redraw its rounded border on top.

    Accent fills deliberately extend underneath a container's border so there
    is no gap along its straight left edge. Clipping the finished layer to the
    same rounded silhouette, then restoring the outline, keeps that fill inside
    both rounded corners without letting it cover the border.
    """
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(box, radius=radius, fill=255)
    image.putalpha(ImageChops.multiply(image.getchannel("A"), mask))
    ImageDraw.Draw(image).rounded_rectangle(
        box, radius=radius, outline=outline, width=width
    )


def _render(
    display_name: str,
    subtitle: str,
    avatar_bytes: Optional[bytes],
    characters: float,
    pages: float,
    comic_pages: float,
    listening_hours: float,
    this_log: str,
    title: str,
    poster_bytes: Optional[bytes],
    participation_years: tuple[int, ...] = (),
    card_year: Optional[int] = None,
    card_date: Optional[date] = None,
) -> bytes:
    """Compose a log card or the compact stats-only card on a worker thread."""
    if this_log or title:
        from lib.log_card import render
        return render(display_name, subtitle, avatar_bytes, characters, pages,
                      comic_pages, listening_hours, this_log, title, poster_bytes,
                      participation_years, card_year, card_date)
    S = SCALE
    # Flatten every user-supplied string to one line: Pillow can't draw/measure
    # text with embedded newlines (which some log titles carry).
    display_name = _oneline(display_name)
    subtitle = _oneline(subtitle)
    this_log = _oneline(this_log)
    title = _oneline(title)
    H = STATS_ONLY_HEIGHT
    card_w = WIDTH
    img = Image.new("RGBA", (card_w * S, H * S), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    outer_box = (0, 0, card_w * S - 1, H * S - 1)
    outer_radius = 28 * S

    # Rounded dark ground. The border is drawn last, after every layer has been
    # clipped to this same silhouette, so the accent cannot cover it.
    draw.rounded_rectangle(outer_box, radius=outer_radius, fill=BG)
    # Purple accent stripe down the left edge.
    draw.rounded_rectangle((0, 0, 10 * S, H * S - 1), radius=10 * S, fill=ACCENT)
    draw.rectangle((6 * S, 0, 12 * S, H * S - 1), fill=ACCENT)

    # Avatar, vertically centred on the card.
    av_size = 210 * S
    avatar = _circular_avatar(avatar_bytes, av_size)
    av_x = MARGIN * S
    av_y = (H * S - av_size) // 2
    img.paste(avatar, (av_x, av_y), avatar)
    # Hairline ring around it.
    draw.ellipse((av_x, av_y, av_x + av_size, av_y + av_size), outline=HAIRLINE, width=S)

    # Content column: right of the avatar, ending at the right margin. Its stack
    # (name, subtitle, stats, callout) is vertically centred to match the avatar.
    content_x = av_x + av_size + MARGIN * S
    right = (WIDTH - MARGIN) * S

    # Header: name + subtitle (the subtitle can carry a long contest title, so it
    # is trimmed to the content width).
    draw.text((content_x, 44 * S), display_name, font=_font(46 * S, bold=True), fill=INK)
    if subtitle:
        subtitle_font = _font(22 * S)
        draw.text((content_x, 104 * S), _truncate(draw, subtitle, subtitle_font, right - content_x),
                  font=subtitle_font, fill=INK_SOFT)

    # Stat row: Characters | Pages | Comic pages | Listening.
    stats = [
        ("Characters", _format_count(characters)),
        ("Pages", _format_count(pages)),
        ("Comic pages", _format_count(comic_pages)),
        ("Listening", f"{listening_hours:.1f}h"),
    ]
    row_y = 160 * S
    panel_h = 108 * S
    gap = 16 * S
    panel_w = (right - content_x - 3 * gap) // 4
    for i, (label, value) in enumerate(stats):
        x0 = content_x + i * (panel_w + gap)
        _draw_stat(draw, (x0, row_y, x0 + panel_w, row_y + panel_h), label, value)

    # Clip every layer to the outer silhouette and restore its border.
    _clip_to_rounded_border(
        img, outer_box, radius=outer_radius, outline=HAIRLINE, width=S
    )

    # Downsample for antialiasing, flatten onto transparency-friendly RGBA PNG.
    img = img.resize((card_w, H), Image.LANCZOS)
    buffer = io.BytesIO()
    from lib.card_preview import finish
    finish(img, ACCENT).save(buffer, format="PNG")
    return buffer.getvalue()


async def render_card(
    *,
    display_name: str,
    subtitle: str = "",
    avatar_bytes: Optional[bytes] = None,
    characters: float = 0,
    pages: float = 0,
    comic_pages: float = 0,
    listening_hours: float = 0,
    this_log: str = "",
    title: str = "",
    poster_bytes: Optional[bytes] = None,
    participation_years: tuple[int, ...] = (),
    card_year: Optional[int] = None,
    card_date: Optional[date] = None,
) -> bytes:
    """Render the profile card off the event loop; returns PNG bytes.

    With no ``this_log``/``title``, return the existing compact stats card.
    Log entries use the larger editorial layout with an optional cover; both
    layouts receive the same stats, standing and identity data as before.
    """
    return await asyncio.to_thread(
        _render, display_name, subtitle, avatar_bytes, characters, pages, comic_pages,
        listening_hours, this_log, title, poster_bytes, participation_years, card_year, card_date,
    )
