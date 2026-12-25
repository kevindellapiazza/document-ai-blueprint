"""Scan look: turn page images into an image-only PDF that looks scanned.

Every page is slightly rotated, tinted like paper, grained and blurred, then
saved as a grey JPEG inside a PDF with no text layer, like a real scanner output.
All randomness comes from the generator passed in, so the bytes are the same on
every run.
"""

import io
import random

from PIL import Image, ImageChops, ImageFilter

from evals.generator.canvas import PAGE_HEIGHT_MM, PAGE_WIDTH_MM, new_pdf

JPEG_QUALITY = 70
BORDER_GREY = 200  # the scanner lid around a rotated page
GRAIN_MAX = 18  # darkest grain, in grey levels
GRAIN_LUT = [value * GRAIN_MAX // 255 for value in range(256)]


def scan_pdf(pages: list[Image.Image], rng: random.Random) -> bytes:
    pdf = new_pdf()
    for page in pages:
        pdf.add_page()
        jpeg = io.BytesIO(_jpeg(scan_effect(page, rng)))
        pdf.image(jpeg, x=0, y=0, w=PAGE_WIDTH_MM, h=PAGE_HEIGHT_MM)
    return bytes(pdf.output())


def scan_effect(page: Image.Image, rng: random.Random) -> Image.Image:
    """Rotate by 0.5-3 degrees, tint like paper, add grain and a slight blur."""
    angle = rng.uniform(0.5, 3.0) * rng.choice((-1, 1))
    paper = rng.randint(236, 248)
    image = page.point([value * paper // 255 for value in range(256)])
    image = image.rotate(
        angle, resample=Image.Resampling.BICUBIC, fillcolor=BORDER_GREY
    )
    noise = Image.frombytes("L", image.size, rng.randbytes(image.width * image.height))
    image = ImageChops.subtract(image, noise.point(GRAIN_LUT))
    return image.filter(ImageFilter.GaussianBlur(rng.uniform(0.5, 0.9)))


def _jpeg(image: Image.Image) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=JPEG_QUALITY)
    return buffer.getvalue()
