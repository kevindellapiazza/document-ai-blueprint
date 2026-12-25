"""One invoice: its content (built from a Spec with a seeded random generator)
and the values a perfect reader would extract from what is printed."""

import random
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from evals.generator import parties, spec as s
from evals.generator.parties import Party

CENT = Decimal("0.01")
# Items per page on multi-page invoices; the last page holds fewer items and the totals.
ITEMS_PER_FULL_PAGE = 14

DESCRIPTIONS = {
    "it": (
        "Consulenza tecnica", "Licenza software annuale", "Materiale di consumo",
        "Manutenzione impianto", "Trasporto merci", "Servizio di pulizia",
        "Formazione del personale", "Noleggio attrezzatura", "Ricambi",
        "Servizio di hosting", "Traduzione documenti", "Stampa cataloghi",
    ),
    "en": (
        "Technical consulting", "Annual software licence", "Office supplies",
        "Equipment maintenance", "Freight", "Cleaning service",
        "Staff training", "Equipment rental", "Spare parts",
        "Hosting service", "Document translation", "Catalogue printing",
    ),
}
# Added to the correct total on invoices with a wrong total (always above the
# 5-cent rounding tolerance of the checks).
TOTAL_ERRORS = ("10.00", "-25.00", "100.00", "1.50", "-9.90")


@dataclass(frozen=True)
class Item:
    description: str
    qty: int
    unit_price: Decimal
    amount: Decimal


@dataclass(frozen=True)
class Invoice:
    file: str
    seed: int
    spec: s.Spec
    number: str
    issued: date
    supplier: Party
    customer: Party
    item_pages: tuple[tuple[Item, ...], ...]  # the items printed on each page
    rate: Decimal
    net: Decimal
    vat: Decimal | None  # None = not printed
    total: Decimal
    currency: str | None  # None = not printed

    @property
    def page_count(self) -> int:
        return len(self.item_pages)


def build_invoice(file: str, spec: s.Spec, seed: int) -> Invoice:
    rng = random.Random(seed)
    rate = Decimal(spec.rate)
    item_pages = _item_pages(spec, rng)
    net = sum((item.amount for item in _all_items(item_pages)), Decimal("0"))
    vat = (net * rate).quantize(CENT, rounding=ROUND_HALF_UP)
    total = net + vat
    if spec.error in s.WRONG_TOTAL_ERRORS:
        total += Decimal(rng.choice(TOTAL_ERRORS))
    return Invoice(
        file=file,
        seed=seed,
        spec=spec,
        number=_invoice_number(spec, rng),
        issued=date(2026, rng.randint(1, 11), rng.randint(1, 28)),
        supplier=parties.supplier(spec.country, _printed_vat_id(spec, rng), rng),
        customer=parties.customer(spec.country, rng),
        item_pages=item_pages,
        rate=rate,
        net=net,
        vat=None if spec.error == s.MISSING_VAT_AMOUNT else vat,
        total=total,
        currency=_currency(spec),
    )


def _all_items(item_pages) -> list[Item]:
    return [item for page in item_pages for item in page]


def _item_pages(spec: s.Spec, rng: random.Random) -> tuple[tuple[Item, ...], ...]:
    """2-8 items on a one-page invoice; on a multi-page invoice, full pages
    followed by a last page with 4-8 items and the totals."""
    sizes = [ITEMS_PER_FULL_PAGE] * (spec.pages - 1) + [rng.randint(4, 8)]
    if spec.pages == 1:
        sizes = [rng.randint(2, 8)]
    words = DESCRIPTIONS["en" if spec.language == "en" else "it"]
    return tuple(tuple(_item(words, rng) for _ in range(size)) for size in sizes)


def _item(words, rng: random.Random) -> Item:
    qty = rng.randint(1, 12)
    unit_price = Decimal(rng.randint(500, 95000)) / 100
    return Item(rng.choice(words), qty, unit_price, unit_price * qty)


def _invoice_number(spec: s.Spec, rng: random.Random) -> str:
    if spec.language == "en":
        return f"INV-2026-{rng.randint(1, 9999):04d}"
    return f"{rng.randint(1, 999)}/2026"


def _printed_vat_id(spec: s.Spec, rng: random.Random) -> str | None:
    if spec.error == s.MISSING_VAT_ID:
        return None
    if spec.error == s.VAT_ID_LITERAL_INVALID:
        return "INVALID"
    if spec.error == s.INVALID_VAT_ID:
        return parties.invalid_vat_id(spec.country, spec.language, rng)
    return parties.valid_vat_id(spec.country, spec.language, rng)


def _currency(spec: s.Spec) -> str | None:
    if spec.error == s.MISSING_CURRENCY:
        return None
    return "CHF" if spec.country == "CH" else "EUR"


# --- What a perfect reader extracts -------------------------------------------


def expected_fields(inv: Invoice) -> dict:
    """The seven fields of the pack schema, as printed: wrong numbers stay wrong,
    a field that is not printed is None. "VAT ID: INVALID" is not a VAT ID, so a
    reader reports it as missing."""
    vat_id = inv.supplier.vat_id
    if inv.spec.error == s.VAT_ID_LITERAL_INVALID:
        vat_id = None
    return {
        "supplier_vat_id": parties.compact_vat_id(vat_id) if vat_id else None,
        "vat_rate": float(inv.rate),
        "vat_amount": float(inv.vat) if inv.vat is not None else None,
        "net_total": float(inv.net),
        "total_amount": float(inv.total),
        "currency": inv.currency,
        "country": inv.spec.country,
    }


def expected_pages(inv: Invoice) -> dict:
    """Page of every field: the header (page 1) for the VAT ID and the country,
    the totals block (last page) for the amounts, the rate and the currency;
    None when the field is not printed."""
    fields = expected_fields(inv)
    last = inv.page_count
    pages = {
        "supplier_vat_id": 1,
        "vat_rate": last,
        "vat_amount": last,
        "net_total": last,
        "total_amount": last,
        "currency": last,
        "country": 1,
    }
    return {name: (page if fields[name] is not None else None) for name, page in pages.items()}


def injected_error(inv: Invoice) -> str:
    """The error as reported in expected.jsonl (the missing-field kinds are grouped)."""
    if inv.spec.error in s.MISSING_FIELD_ERRORS:
        return "missing_field"
    return inv.spec.error


NOTES = {
    s.NONE: "Valid invoice",
    s.WRONG_TOTAL: "Printed total is not net + VAT",
    s.INVALID_VAT_ID: "Supplier VAT ID does not match the national format",
    s.WRONG_RATE: "VAT rate is not allowed in the supplier's country",
    s.MISSING_VAT_ID: "Supplier VAT ID not printed",
    s.MISSING_CURRENCY: "No currency printed",
    s.MISSING_VAT_AMOUNT: "VAT rate printed, VAT amount not printed",
    s.VAT_ID_LITERAL_INVALID: 'Prints the literal text "VAT ID: INVALID"',
    s.OUT_OF_SCOPE: "Supplier country not covered by the pack",
    s.OUT_OF_SCOPE_WRONG_TOTAL: "Country not covered by the pack, and a wrong total",
}
