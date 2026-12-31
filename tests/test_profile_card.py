"""Tests for the Pillow profile-card renderer (lib.profile_card).

Rendering is inherently visual, so these assert the contract rather than pixels:
a valid PNG comes back, at the expected size, with or without an avatar, and the
compact count formatting is correct.
"""

import io

from PIL import Image

import lib.profile_card as profile_card
import lib.log_card as log_card


def _valid_png(data: bytes) -> Image.Image:
    assert data[:8] == b"\x89PNG\r\n\x1a\n"  # PNG magic
    return Image.open(io.BytesIO(data))


def test_format_count_is_human_readable():
    assert profile_card._format_count(6_600_000) == "6.6M"
    assert profile_card._format_count(12_300) == "12.3k"
    assert profile_card._format_count(812) == "812"
    assert profile_card._format_count(0) == "0"


async def test_render_card_returns_png_of_expected_size():
    data = await profile_card.render_card(
        display_name="strangefella",
        subtitle="Immersion profile",
        avatar_bytes=None,
        characters=6_600_000,
        pages=1234,
        listening_hours=0.0,
        this_log="Reading  ·  192 Page  ·  +192 pts",
    )
    img = _valid_png(data)
    assert img.size == (log_card.WIDTH, log_card.HEIGHT)


async def test_log_card_has_solid_preview_margins():
    data = await profile_card.render_card(display_name="ruby", this_log="Reading · 1 Page · +1 pts")
    image = _valid_png(data).convert("RGBA")
    for xy in ((0, 0), (log_card.WIDTH-1, 0), (0, log_card.HEIGHT-1), (log_card.WIDTH-1, log_card.HEIGHT-1)):
        assert image.getpixel(xy) == (13, 20, 30, 255)
    assert image.getpixel((log_card.WIDTH//2, log_card.HEIGHT//2))[3] == 255


async def test_render_card_accepts_a_real_avatar_image():
    # A tiny real PNG as the avatar; the renderer should crop/mask it without error.
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (10, 120, 200)).save(buf, format="PNG")
    data = await profile_card.render_card(
        display_name="ruby",
        avatar_bytes=buf.getvalue(),
        characters=1000,
        pages=10,
        listening_hours=1.5,
        this_log="Listening  ·  90 Minute  ·  +90 pts",
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


async def test_render_card_tolerates_garbage_avatar_bytes():
    # Undecodable avatar bytes -> placeholder disc, still a valid card.
    data = await profile_card.render_card(
        display_name="ruby", avatar_bytes=b"not-an-image", this_log="Reading  ·  1 Page  ·  +1 pts"
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


async def test_render_card_shows_four_stats_including_comic_pages():
    # Four stat panels (Characters / Pages / Comic pages / Listening) fit the same
    # card size.
    data = await profile_card.render_card(
        display_name="ruby", characters=6_600_000, pages=1234, comic_pages=567,
        listening_hours=42.3, this_log="Reading  ·  1 Page  ·  +1 pts",
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


async def test_render_card_draws_a_japanese_title_without_error():
    data = await profile_card.render_card(
        display_name="strangefella",
        this_log="Reading  ·  192 Page  ·  +192 pts",
        title="奇跡を、生きている",
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


async def test_render_card_truncates_an_overlong_title():
    # A very long title must not overflow the card; it just gets ellipsized.
    data = await profile_card.render_card(
        display_name="ruby", this_log="Reading  ·  1 Page  ·  +1 pts", title="タイトル" * 60
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


def test_oneline_collapses_newlines_and_whitespace():
    assert profile_card._oneline("a\nb\tc  d") == "a b c d"
    assert profile_card._oneline("  x \r\n ") == "x"
    assert profile_card._oneline("") == ""


async def test_render_card_handles_a_newline_in_the_title():
    # Regression: Pillow raises "can't measure length of multiline text" on an
    # embedded newline; the renderer must flatten it, not crash.
    data = await profile_card.render_card(
        display_name="Kanji\nEater",
        this_log="Reading  ·  1 Page  ·  +1 pts",
        title="Slowness is a sin\nhttps://example.com/very/long/link",
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


async def test_render_card_with_poster_keeps_consistent_dimensions():
    # The dedicated cover panel fits inside the stable log-card dimensions.
    buf = io.BytesIO()
    Image.new("RGB", (300, 450), (200, 60, 60)).save(buf, format="PNG")
    data = await profile_card.render_card(
        display_name="Arabra",
        this_log="Reading  ·  51894 Character  ·  +129 pts",
        title="Summer Pockets",
        poster_bytes=buf.getvalue(),
    )
    img = _valid_png(data)
    assert img.size == (log_card.WIDTH, log_card.HEIGHT)


async def test_render_card_ignores_undecodable_poster_bytes():
    # Garbage poster bytes fall back to the coverless layout.
    data = await profile_card.render_card(
        display_name="Arabra",
        this_log="Reading  ·  1 Page  ·  +1 pts",
        poster_bytes=b"not-an-image",
    )
    assert _valid_png(data).size == (log_card.WIDTH, log_card.HEIGHT)


def test_truncate_shortens_text_that_is_too_wide():
    from PIL import Image, ImageDraw

    draw = ImageDraw.Draw(Image.new("RGB", (10, 10)))
    font = profile_card._font(40)
    out = profile_card._truncate(draw, "x" * 500, font, max_width=200)
    assert out.endswith("…")
    assert draw.textlength(out, font=font) <= 200


async def test_stats_only_command_retains_compact_layout():
    data = await profile_card.render_card(display_name="ruby", characters=100, pages=5)
    assert _valid_png(data).size == (profile_card.WIDTH, profile_card.STATS_ONLY_HEIGHT)


def test_log_summary_retains_tags_quantity_and_points():
    assert log_card.log_parts("#anime #fiction · Listening · 1h 24m · +84 pts") == (
        "Listening", "#anime #fiction", "1h 24m", "+84",
    )
    assert log_card.log_parts("Reading · 192 Page · +192 pts") == ("Reading", "", "192 Page", "+192")
    assert log_card.log_parts("Custom activity and amount") == ("", "", "Custom activity and amount", "")
    assert log_card.log_parts("Reading · 1 Page · +-1 pts")[-1] == "+-1"


def test_log_title_wrapping_is_bounded_for_latin_and_japanese():
    from PIL import ImageDraw
    draw = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    face = log_card.font(48, True)
    for value in ("日本語のとても長いタイトル" * 30, "A long English title with many words " * 20):
        lines = log_card.title_lines(draw, value, face, 850)
        assert len(lines) == 2
        assert lines[-1].endswith("…")
        assert all(draw.textlength(line, font=face) <= 850*log_card.SCALE for line in lines)


async def test_log_card_handles_large_totals_and_long_names():
    image = _valid_png(await profile_card.render_card(
        display_name="Very long display name " * 30, subtitle="A long contest " * 50,
        characters=9876543210, pages=12345678, comic_pages=9876543,
        listening_hours=123456.7, this_log="Listening · 99h 59m · +999999 pts",
        title="An entry with large totals", avatar_bytes=b"invalid", poster_bytes=b"invalid",
    ))
    assert image.size == (log_card.WIDTH, log_card.HEIGHT)
def test_year_palette_is_stable_and_repeats_after_ten_years():
    from lib.log_card import YEAR_COLORS, year_color, MINT
    assert len(set(YEAR_COLORS)) == 10
    assert year_color(2026) == profile_card.ACCENT
    assert year_color(2027) == MINT
    for year in range(2026, 2046):
        assert year_color(year) == year_color(year + 10)


async def test_year_badges_are_sorted_filtered_and_use_matching_accent():
    from lib.log_card import year_color
    for year in (2027, 2028):
        image = _valid_png(await profile_card.render_card(
            display_name="Ruby", this_log="Listening · 1h · +60 pts",
            card_year=year, participation_years=(2027, 2026, 2027, 2025, 2030),
        ))
        assert image.size == (1280, 728)
        assert image.getpixel((50, 690))[:3] == year_color(2026)
        assert image.getpixel((142, 690))[:3] == year_color(2027)
        assert year_color(year) in set(image.crop((950, 32, 1230, 74)).convert("RGB").getdata())


async def test_year_badges_wrap_without_dropping_history():
    from lib.log_card import year_color
    image = _valid_png(await profile_card.render_card(
        display_name="Ruby", this_log="Reading · 1 Page · +1 pts",
        card_year=2040, participation_years=tuple(range(2026, 2041)),
    ))
    assert image.size == (1280, 772)
    assert image.getpixel((50, 734))[:3] == year_color(2039)
    assert image.getpixel((142, 734))[:3] == year_color(2040)
