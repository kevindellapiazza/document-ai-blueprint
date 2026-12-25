"""Three invoice layouts drawn on any canvas (see canvas.py).

- classic: supplier top left, title top right, shaded table header, totals at
  the bottom right.
- boxed: title top left, supplier and customer in two boxes, totals in a box.
- bilingual: Italian / English labels, supplier top right, totals on the left.

Every page has the same footer, which marks the document as synthetic. On a
multi-page invoice the supplier block is on page 1 and the totals on the last page.
"""

from dataclasses import dataclass
from typing import Callable

from evals.generator import text as t
from evals.generator.invoice import Invoice, Item
from evals.generator.parties import Party

LEFT, RIGHT = 18, 192
COL_QTY, COL_UNIT = 118, 155  # right edges of the quantity and unit price columns
ROW = 6.5
FOOTER_Y = 289
FOOTER_TEXT = "Synthetic test document - fictional data"


def draw_invoice(canvas, inv: Invoice) -> None:
    layout = LAYOUTS[inv.spec.layout]
    for page_no, items in enumerate(inv.item_pages, start=1):
        canvas.add_page()
        if page_no == 1:
            y = layout.header(canvas, inv)
        else:
            y = _continuation_header(canvas, inv)
        y = _items_table(canvas, inv, items, y, layout.shaded_table)
        if page_no == inv.page_count:
            layout.totals(canvas, inv, y + 6)
        _footer(canvas, inv, page_no)


def _labels(inv: Invoice) -> dict:
    return t.LABELS[inv.spec.language]


def _address(canvas, party: Party, x, y, language: str, align="L") -> float:
    """Street, postcode and city, country; returns the y below the block."""
    country = t.country_name(party.country, language)
    lines = (party.street, f"{party.postcode} {party.city}", country)
    for line in lines:
        canvas.text(x, y, line, 9, align=align)
        y += 5
    return y


def _vat_id_line(canvas, inv: Invoice, x, y, align="L") -> None:
    if inv.supplier.vat_id is not None:
        canvas.text(x, y, f"{_labels(inv)['vat_id']}: {inv.supplier.vat_id}", 9, align=align)


def _number_and_date(inv: Invoice) -> tuple[str, str]:
    labels = _labels(inv)
    return (
        f"{labels['number']} {inv.number}",
        f"{labels['date']}: {t.date_text(inv.issued, inv.spec.language)}",
    )


def _customer(canvas, inv: Invoice, x, y) -> None:
    canvas.text(x, y, _labels(inv)["customer"], 8, bold=True)
    canvas.text(x, y + 6, inv.customer.name, 10, bold=True)
    _address(canvas, inv.customer, x, y + 11, inv.spec.language)


# --- Headers (page 1) -----------------------------------------------------------


def _classic_header(canvas, inv: Invoice) -> float:
    canvas.text(LEFT, 26, inv.supplier.name, 15, bold=True)
    y = _address(canvas, inv.supplier, LEFT, 33, inv.spec.language)
    _vat_id_line(canvas, inv, LEFT, y + 1)
    number, issued = _number_and_date(inv)
    canvas.text(RIGHT, 26, _labels(inv)["title"], 18, bold=True, align="R")
    canvas.text(RIGHT, 34, number, 9, align="R")
    canvas.text(RIGHT, 39, issued, 9, align="R")
    _customer(canvas, inv, LEFT, 62)
    return 98


def _boxed_header(canvas, inv: Invoice) -> float:
    number, issued = _number_and_date(inv)
    canvas.text(LEFT, 24, _labels(inv)["title"], 20, bold=True)
    canvas.text(LEFT, 31, f"{number}   {issued}", 9)
    canvas.box(LEFT, 38, 84, 42)
    canvas.box(108, 38, 84, 42)
    canvas.text(LEFT + 3, 44, _labels(inv)["supplier"], 8, bold=True)
    canvas.text(LEFT + 3, 50, inv.supplier.name, 10, bold=True)
    y = _address(canvas, inv.supplier, LEFT + 3, 55, inv.spec.language)
    _vat_id_line(canvas, inv, LEFT + 3, y + 1)
    _customer(canvas, inv, 111, 44)
    return 94


def _bilingual_header(canvas, inv: Invoice) -> float:
    canvas.text(RIGHT, 24, inv.supplier.name, 13, bold=True, align="R")
    y = _address(canvas, inv.supplier, RIGHT, 30, inv.spec.language, align="R")
    _vat_id_line(canvas, inv, RIGHT, y + 1, align="R")
    number, issued = _number_and_date(inv)
    canvas.text(LEFT, 26, _labels(inv)["title"], 15, bold=True)
    canvas.text(LEFT, 33, number, 9)
    canvas.text(LEFT, 38, issued, 9)
    _customer(canvas, inv, LEFT, 62)
    return 98


def _continuation_header(canvas, inv: Invoice) -> float:
    """Pages after the first: supplier name and invoice number only."""
    labels = _labels(inv)
    canvas.text(LEFT, 22, inv.supplier.name, 11, bold=True)
    canvas.text(RIGHT, 22, f"{labels['number']} {inv.number} - {labels['continued']}", 9,
                align="R")
    canvas.line(LEFT, 26, RIGHT, 26)
    return 38


# --- Items and totals -------------------------------------------------------------


def _items_table(canvas, inv: Invoice, items: tuple[Item, ...], y, shaded: bool) -> float:
    labels, language = _labels(inv), inv.spec.language
    if shaded:
        canvas.box(LEFT, y - 4.5, RIGHT - LEFT, 6.5, fill=225)
    else:
        canvas.line(LEFT, y + 2, RIGHT, y + 2)
    canvas.text(LEFT + 1, y, labels["description"], 8, bold=True)
    canvas.text(COL_QTY, y, labels["qty"], 8, bold=True, align="R")
    canvas.text(COL_UNIT, y, labels["unit_price"], 8, bold=True, align="R")
    canvas.text(RIGHT - 1, y, labels["amount"], 8, bold=True, align="R")
    y += 8
    for item in items:
        canvas.text(LEFT + 1, y, item.description, 9)
        canvas.text(COL_QTY, y, str(item.qty), 9, align="R")
        canvas.text(COL_UNIT, y, t.number(item.unit_price, language), 9, align="R")
        canvas.text(RIGHT - 1, y, t.number(item.amount, language), 9, align="R")
        y += ROW
    canvas.line(LEFT, y - 3.5, RIGHT, y - 3.5)
    return y


def _totals_lines(inv: Invoice) -> list[tuple[str, str]]:
    """(label, value) of the totals block: net, VAT (or only the rate), total."""
    labels, language = _labels(inv), inv.spec.language
    rate = t.percent(inv.rate, language)
    lines = [(labels["net"], t.money(inv.net, inv.currency, language))]
    if inv.vat is None:
        lines.append((labels["vat_rate"], rate))
    else:
        lines.append((f"{labels['vat']} {rate}", t.money(inv.vat, inv.currency, language)))
    lines.append((labels["total"], t.money(inv.total, inv.currency, language)))
    return lines


def _totals_at(canvas, inv: Invoice, x_label, x_value, y) -> None:
    lines = _totals_lines(inv)
    for index, (label, value) in enumerate(lines):
        last = index == len(lines) - 1
        if last:
            canvas.line(x_label, y - 4.5, x_value, y - 4.5)
        size = 10 if last else 9
        canvas.text(x_label, y, label, size, bold=last)
        canvas.text(x_value, y, value, size, bold=last, align="R")
        y += 6.5


def _classic_totals(canvas, inv: Invoice, y) -> None:
    _totals_at(canvas, inv, 112, RIGHT - 1, y)


def _boxed_totals(canvas, inv: Invoice, y) -> None:
    canvas.box(106, y - 6, RIGHT - 106, 6.5 * 3 + 4)
    _totals_at(canvas, inv, 109, RIGHT - 3, y)


def _bilingual_totals(canvas, inv: Invoice, y) -> None:
    _totals_at(canvas, inv, LEFT + 1, 110, y)


def _footer(canvas, inv: Invoice, page_no: int) -> None:
    canvas.text(LEFT, FOOTER_Y, FOOTER_TEXT, 7)
    page = f"{_labels(inv)['page']} {page_no}/{inv.page_count}"
    canvas.text(RIGHT, FOOTER_Y, page, 7, align="R")


@dataclass(frozen=True)
class Layout:
    header: Callable  # draws the page-1 header, returns the y where the table starts
    totals: Callable
    shaded_table: bool


LAYOUTS = {
    "classic": Layout(_classic_header, _classic_totals, shaded_table=True),
    "boxed": Layout(_boxed_header, _boxed_totals, shaded_table=False),
    "bilingual": Layout(_bilingual_header, _bilingual_totals, shaded_table=True),
}
