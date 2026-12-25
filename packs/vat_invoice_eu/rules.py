"""Checks for EU VAT invoices, registered by name.

The engine runs the rules listed in pack.yaml, in that order. RULES declares,
for each rule, the function, the fields it reads and the reference tables it
uses; the engine checks these names when the pack loads and gives each rule
only what it declared. A rule returns a list of failure reasons (empty = the
check passed), ctx.skip(reason) when it cannot run on the document, or
ctx.out_of_scope(reason) when the document is outside what this pack covers
(the document then goes to review, never to rejected).

This file is loaded by the engine from the pack folder; it imports nothing
from the engine.
"""

import re

# National VAT ID formats, after spaces, dots and dashes are removed.
VAT_PATTERNS = {
    "IT": r"^IT[0-9]{11}$",
    "DE": r"^DE[0-9]{9}$",
    "FR": r"^FR[A-Z0-9]{2}[0-9]{9}$",
    "ES": r"^ES[A-Z0-9][0-9]{7}[A-Z0-9]$",
    "CH": r"^CHE[0-9]{9}(MWST|TVA|IVA)?$",
    "BE": r"^BE[0-9]{10}$",
}

# Amounts may differ by up to 5 cents because of rounding on the invoice.
MATH_TOLERANCE = 0.05


def normalize(fields: dict) -> dict:
    """Clean up the extracted fields before the checks and before storage."""
    country = fields.get("country")
    # Swiss VAT IDs start with "CHE"; the country code is "CH".
    if country and country.upper() == "CHE":
        fields = {**fields, "country": "CH"}
    return fields


def validate_vat_format(vid, country) -> bool:
    """Check the VAT ID against the national format. Countries without a known
    format are accepted here (vat_rate_allowed marks unsupported countries as out
    of scope, so the invoice goes to review)."""
    if not vid or not country:
        return False
    pattern = VAT_PATTERNS.get(country.upper())
    if not pattern:
        return True
    clean_id = vid.replace(" ", "").replace(".", "").replace("-", "").upper()
    return bool(re.match(pattern, clean_id))


def allowed_rates(rows) -> dict[str, list[float]]:
    """Turn the allowed_vat_rates table rows into {country: [rates]}."""
    rates: dict[str, list[float]] = {}
    for row in rows:
        rates.setdefault(row["country"].upper(), []).append(float(row["rate"]))
    return rates


def vat_id_format(fields, ctx) -> list[str]:
    vid, country = fields.get("supplier_vat_id"), fields.get("country")
    if not vid:
        return ["Missing VAT ID"]
    if not validate_vat_format(vid, country):
        return [f"Invalid VAT ID format for {country}"]
    return []


def vat_rate_allowed(fields, ctx):
    """The rate must be one of the country's rates. Skipped when the country is
    missing; out of scope when the table does not cover the country: out of
    scope is not the same as wrong."""
    country, rate = fields.get("country"), fields.get("vat_rate")
    rates = allowed_rates(ctx.reference["allowed_vat_rates"])
    if not country:
        return ctx.skip("country is missing")
    if country not in rates:
        return ctx.out_of_scope(f"Country code '{country}' not supported")
    if rate not in rates[country]:
        return [f"Invalid VAT rate {rate} for country {country}"]
    return []


def math_consistency(fields, ctx):
    """Net, VAT and total must add up. Skipped unless the earlier checks passed
    and all four numbers are present."""
    net, rate = fields.get("net_total"), fields.get("vat_rate")
    vat, total = fields.get("vat_amount"), fields.get("total_amount")
    if ctx.failures:
        return ctx.skip("an earlier check failed")
    if any(v is None for v in (net, rate, vat, total)):
        return ctx.skip("net, VAT rate, VAT or total is missing")

    reasons = []
    expected_vat = round(net * rate, 2)
    if abs(expected_vat - vat) > MATH_TOLERANCE:
        reasons.append(f"Math Fail: Net * Rate ({expected_vat}) != VAT ({vat})")
    expected_total = round(net + vat, 2)
    if abs(expected_total - total) > MATH_TOLERANCE:
        reasons.append(f"Math Fail: Net + VAT ({expected_total}) != Total ({total})")
    # Total - VAT must give back the net: no hidden fees.
    expected_net = round(total - vat, 2)
    if abs(expected_net - net) > MATH_TOLERANCE:
        reasons.append(f"Math Fail: Total - VAT ({expected_net}) != Net ({net})")
    return reasons


RULES = {
    "vat_id_format": {
        "check": vat_id_format,
        "fields": ["supplier_vat_id", "country"],
    },
    "vat_rate_allowed": {
        "check": vat_rate_allowed,
        "fields": ["country", "vat_rate"],
        "reference": ["allowed_vat_rates"],
    },
    "math_consistency": {
        "check": math_consistency,
        "fields": ["net_total", "vat_rate", "vat_amount", "total_amount"],
    },
}
