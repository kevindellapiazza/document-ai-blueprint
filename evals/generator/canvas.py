"""Two drawing surfaces with the same small API, so every layout is written once.

- PdfCanvas: a text PDF (fpdf2, core fonts), for clean and multi-page invoices.
- ImageCanvas: one Pillow image per page at 150 dpi, for scanned invoices.

Coordinates are in millimetres on an A4 page; the y of a text is its baseline.
Both surfaces avoid anything that changes between runs or machines: fixed PDF
creation date, no compression (output does not depend on the zlib build), PDF
core fonts and the font that ships with Pillow (never a system font).
"""

from datetime import datetime, timezone

from fpdf import FPDF
from PIL import Image, ImageDraw, ImageFont

PAGE_WIDTH_MM = 210
PAGE_HEIGHT_MM = 297
DPI = 150
FIXED_CREATION_DATE = datetime(2026, 1, 1, tzinfo=timezone.utc)
PT_PER_INCH = 72
MM_PER_INCH = 25.4


def new_pdf() -> FPDF:
    """An empty A4 PDF whose bytes depend only on what is drawn on it."""
    pdf = FPDF(unit="mm", format="A4")
    pdf.set_compression(False)
    pdf.set_auto_page_break(False)
    pdf.set_creation_date(FIXED_CREATION_DATE)
    pdf.set_creator("Document AI Blueprint synthetic invoice generator")
    return pdf


class PdfCanvas:
    def __init__(self):
        self.pdf = new_pdf()

    def add_page(self) -> None:
        self.pdf.add_page()

    def text(self, x, y, value: str, size=9.0, bold=False, align="L") -> None:
        self.pdf.set_font("Helvetica", "B" if bold else "", size)
        if align == "R":
            x -= self.pdf.get_string_width(value)
        self.pdf.text(x, y, value)

    def line(self, x1, y1, x2, y2) -> None:
        self.pdf.set_line_width(0.3)
        self.pdf.line(x1, y1, x2, y2)

    def box(self, x, y, width, height, fill: int | None = None) -> None:
        """A rectangle: outline only, or filled with a grey level (0-255)."""
        self.pdf.set_line_width(0.3)
        if fill is None:
            self.pdf.rect(x, y, width, height, style="D")
        else:
            self.pdf.set_fill_color(fill)
            self.pdf.rect(x, y, width, height, style="F")

    def to_bytes(self) -> bytes:
        return bytes(self.pdf.output())


def px(mm: float) -> int:
    return round(mm * DPI / MM_PER_INCH)


class ImageCanvas:
    def __init__(self):
        self.pages: list[Image.Image] = []
        self._draw: ImageDraw.ImageDraw | None = None
        self._fonts: dict[float, ImageFont.FreeTypeFont] = {}

    def add_page(self) -> None:
        page = Image.new("L", (px(PAGE_WIDTH_MM), px(PAGE_HEIGHT_MM)), 255)
        self.pages.append(page)
        self._draw = ImageDraw.Draw(page)

    def text(self, x, y, value: str, size=9.0, bold=False, align="L") -> None:
        font = self._font(size)
        anchor = "rs" if align == "R" else "ls"
        self._draw.text((px(x), px(y)), value, fill=0, font=font, anchor=anchor)
        if bold:  # Pillow's own font has no bold face: draw it twice, one pixel apart
            self._draw.text((px(x) + 1, px(y)), value, fill=0, font=font, anchor=anchor)

    def line(self, x1, y1, x2, y2) -> None:
        self._draw.line([(px(x1), px(y1)), (px(x2), px(y2))], fill=0, width=2)

    def box(self, x, y, width, height, fill: int | None = None) -> None:
        corners = [(px(x), px(y)), (px(x + width), px(y + height))]
        if fill is None:
            self._draw.rectangle(corners, outline=0, width=2)
        else:
            self._draw.rectangle(corners, fill=fill)

    def _font(self, size: float) -> ImageFont.FreeTypeFont:
        if size not in self._fonts:
            self._fonts[size] = ImageFont.load_default(size=round(size * DPI / PT_PER_INCH))
        return self._fonts[size]
