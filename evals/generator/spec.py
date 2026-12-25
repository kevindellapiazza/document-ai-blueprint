"""The 40 invoices of the dataset: one line per invoice, written by hand.

Each line says what the invoice looks like and which error, if any, it carries.
The generator turns every line into a PDF and its expected values; file names
are assigned after a fixed shuffle, so the name says nothing about the content.
"""

from dataclasses import dataclass

# Injected errors. The expected decision is not written here: it is computed by
# running the real engine on the expected values.
NONE = "none"
WRONG_TOTAL = "wrong_total"  # printed total is not net + VAT
INVALID_VAT_ID = "invalid_vat_id"  # VAT ID does not match the national format
WRONG_RATE = "wrong_rate"  # rate not allowed in the supplier's country
MISSING_VAT_ID = "missing_vat_id"  # no supplier VAT ID printed
MISSING_CURRENCY = "missing_currency"  # amounts printed without a currency
MISSING_VAT_AMOUNT = "missing_vat_amount"  # rate printed, VAT amount not printed
VAT_ID_LITERAL_INVALID = "vat_id_literal_invalid"  # prints "VAT ID: INVALID"
OUT_OF_SCOPE = "out_of_scope"  # country not covered by the pack
OUT_OF_SCOPE_WRONG_TOTAL = "out_of_scope_wrong_total"  # both: out of scope must win

MISSING_FIELD_ERRORS = (MISSING_VAT_ID, MISSING_CURRENCY, MISSING_VAT_AMOUNT)
WRONG_TOTAL_ERRORS = (WRONG_TOTAL, OUT_OF_SCOPE_WRONG_TOTAL)


@dataclass(frozen=True)
class Spec:
    country: str  # ISO code of the supplier, printed as a country name
    language: str  # "it", "en" or "it+en" (bilingual labels)
    layout: str  # "classic", "boxed" or "bilingual"
    kind: str  # "clean" (text PDF), "scan" (image-only PDF) or "multipage" (text PDF)
    pages: int
    error: str
    rate: str  # printed VAT rate as a fraction, for example "0.22"


def _s(country, language, layout, kind, pages, error, rate) -> Spec:
    return Spec(country, language, layout, kind, pages, error, rate)


SPECS = (
    # Italy
    _s("IT", "it", "classic", "clean", 1, NONE, "0.22"),
    _s("IT", "it", "boxed", "scan", 1, NONE, "0.10"),
    _s("IT", "it+en", "bilingual", "multipage", 3, NONE, "0.04"),
    _s("IT", "it", "classic", "clean", 1, WRONG_TOTAL, "0.22"),
    _s("IT", "en", "boxed", "clean", 1, WRONG_RATE, "0.20"),
    _s("IT", "en", "classic", "clean", 1, VAT_ID_LITERAL_INVALID, "0.22"),
    # Germany
    _s("DE", "en", "boxed", "clean", 1, NONE, "0.19"),
    _s("DE", "en", "classic", "scan", 1, NONE, "0.07"),
    _s("DE", "en", "boxed", "multipage", 2, WRONG_TOTAL, "0.19"),
    _s("DE", "en", "classic", "clean", 1, INVALID_VAT_ID, "0.19"),
    _s("DE", "it+en", "bilingual", "clean", 1, MISSING_VAT_AMOUNT, "0.07"),
    _s("DE", "it", "classic", "clean", 1, NONE, "0.19"),
    # France
    _s("FR", "en", "classic", "clean", 1, NONE, "0.20"),
    _s("FR", "en", "boxed", "multipage", 3, NONE, "0.055"),
    _s("FR", "en", "classic", "scan", 1, INVALID_VAT_ID, "0.20"),
    _s("FR", "it+en", "bilingual", "clean", 1, WRONG_RATE, "0.196"),
    _s("FR", "en", "boxed", "clean", 1, MISSING_VAT_ID, "0.10"),
    _s("FR", "en", "classic", "clean", 1, NONE, "0.021"),
    # Spain
    _s("ES", "en", "boxed", "clean", 1, NONE, "0.21"),
    _s("ES", "en", "classic", "scan", 1, NONE, "0.10"),
    _s("ES", "en", "classic", "clean", 1, WRONG_TOTAL, "0.21"),
    _s("ES", "en", "boxed", "clean", 1, WRONG_RATE, "0.18"),
    _s("ES", "it+en", "bilingual", "clean", 1, MISSING_CURRENCY, "0.04"),
    _s("ES", "it", "boxed", "clean", 1, NONE, "0.21"),
    # Switzerland (CHF)
    _s("CH", "it+en", "bilingual", "clean", 1, NONE, "0.081"),
    _s("CH", "en", "boxed", "clean", 1, NONE, "0.026"),
    _s("CH", "it", "classic", "scan", 1, NONE, "0.038"),
    _s("CH", "en", "boxed", "multipage", 2, NONE, "0.081"),
    _s("CH", "it", "classic", "clean", 1, WRONG_TOTAL, "0.081"),
    _s("CH", "it+en", "bilingual", "clean", 1, INVALID_VAT_ID, "0.081"),
    # Belgium
    _s("BE", "en", "classic", "clean", 1, NONE, "0.21"),
    _s("BE", "en", "boxed", "scan", 1, WRONG_TOTAL, "0.21"),
    _s("BE", "it+en", "bilingual", "clean", 1, NONE, "0.12"),
    _s("BE", "en", "classic", "clean", 1, NONE, "0.06"),
    _s("BE", "en", "boxed", "clean", 1, MISSING_VAT_ID, "0.21"),
    _s("BE", "it", "classic", "clean", 1, NONE, "0.21"),
    # Countries the pack does not cover
    _s("AT", "en", "classic", "clean", 1, OUT_OF_SCOPE, "0.20"),
    _s("NL", "en", "boxed", "clean", 1, OUT_OF_SCOPE, "0.21"),
    _s("PT", "en", "classic", "scan", 1, OUT_OF_SCOPE, "0.23"),
    _s("AT", "it+en", "bilingual", "clean", 1, OUT_OF_SCOPE_WRONG_TOTAL, "0.20"),
)
