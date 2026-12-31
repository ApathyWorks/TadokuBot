"""Keep card outlines clear of attachment-preview edges."""
from PIL import Image, ImageDraw


def finish(image, accent):
    """Inset a solid border on a matte canvas; keep existing output dimensions.

    Transparent outer strokes can disappear when a chat client resamples them.
    A matte margin gives the outline room on every side without clipping it.
    """
    image = image.convert("RGBA")
    matte = Image.new("RGBA", image.size, (13, 20, 30, 255))
    bounds = (10, 10, image.width-11, image.height-11)
    mask = Image.new("L", image.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(bounds, radius=24, fill=255)
    image.putalpha(mask)
    matte.alpha_composite(image)
    ImageDraw.Draw(matte).rounded_rectangle(bounds,
                           radius=24, outline=accent, width=5)
    return matte
