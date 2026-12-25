"""Printed text: labels per language, country names, numbers, rates and dates.

Text PDFs use the PDF core fonts, which cover Latin-1 only, so currencies are
printed as codes (EUR, CHF), never as symbols. Scans use the font that ships
with Pillow, which has no accented letters, so all printed text is plain ASCII.
"""

from datetime import date
from decimal import Decimal

_IT = {
    "title": "FATTURA",
    "number": "Fattura n.",
    "date": "Data",
    "supplier": "Fornitore",
    "customer": "Cliente",
    "vat_id": "Partita IVA",
    "description": "Descrizione",
    "qty": "Quant.",
    "unit_price": "Prezzo",
    "amount": "Importo",
    "net": "Imponibile",
    "vat": "IVA",
    "vat_rate": "Aliquota IVA",
    "total": "Totale",
    "page": "Pagina",
    "continued": "segue",
}
_EN = {
    "title": "INVOICE",
    "number": "Invoice no.",
    "date": "Date",
    "supplier": "Supplier",
    "customer": "Bill to",
    "vat_id": "VAT ID",
    "description": "Description",
    "qty": "Qty",
    "unit_price": "Unit price",
    "amount": "Amount",
    "net": "Net",
    "vat": "VAT",
    "vat_rate": "VAT rate",
    "total": "Total",
    "page": "Page",
    "continued": "continued",
}
LABELS = {
    "it": _IT,
    "en": _EN,
    "it+en": {key: f"{_IT[key]} / {_EN[key]}" for key in _IT},
}

# Italian and English name of every country in the dataset.
COUNTRY_NAMES = {
    "IT": ("Italia", "Italy"),
    "DE": ("Germania", "Germany"),
    "FR": ("Francia", "France"),
    "ES": ("Spagna", "Spain"),
    "CH": ("Svizzera", "Switzerland"),
    "BE": ("Belgio", "Belgium"),
    "AT": ("Austria", "Austria"),
    "NL": ("Paesi Bassi", "Netherlands"),
    "PT": ("Portogallo", "Portugal"),
}


def country_name(code: str, language: str) -> str:
    italian, english = COUNTRY_NAMES[code]
    if language == "it":
        return italian
    if language == "en":
        return english
    return f"{italian} / {english}"


def number(value: Decimal, language: str) -> str:
    """Two decimals: 1,234.56 in English, 1.234,56 in Italian and bilingual."""
    text = f"{value:,.2f}"
    if language == "en":
        return text
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def money(value: Decimal, currency: str | None, language: str) -> str:
    """Amount with its currency code, or the bare number when no currency is printed."""
    text = number(value, language)
    if currency is None:
        return text
    return f"{currency} {text}" if language == "en" else f"{text} {currency}"


def percent(rate: Decimal, language: str) -> str:
    """0.081 -> 8.1% (English) or 8,1% (Italian)."""
    text = f"{(rate * 100).normalize():f}"
    if language != "en":
        text = text.replace(".", ",")
    return f"{text}%"


def date_text(value: date, language: str) -> str:
    if language == "en":
        return value.isoformat()
    return value.strftime("%d/%m/%Y")
