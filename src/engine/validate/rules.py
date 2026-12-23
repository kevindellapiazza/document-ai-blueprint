"""Deterministic checks on extracted invoice fields.

Still invoice-specific; these checks move into the vat_invoice_eu pack as
named rules when the pack loader exists.
"""

import re

# === VALID ID PATTERN FOR EU VAT ID ===
VAT_PATTERNS = {
    'IT': r'^IT[0-9]{11}$',
    'DE': r'^DE[0-9]{9}$',
    'FR': r'^FR[A-Z0-9]{2}[0-9]{9}$',
    'ES': r'^ES[A-Z0-9][0-9]{7}[A-Z0-9]$',
    'CH': r'^CHE[0-9]{9}(MWST|TVA|IVA)?$',
    'BE': r'^BE[0-9]{10}$'
}


def validate_vat_format(vid, country):
    """
    Performs deterministic syntax validation based on national standards.
    """
    if not vid or not country:
        return False
    pattern = VAT_PATTERNS.get(country.upper())
    if not pattern:
        return True
    clean_id = vid.replace(" ", "").replace(".", "").upper()
    return bool(re.match(pattern, clean_id))


def check_invoice(vid, country, vat_rate, vat_amount, net_total, total_gross, allowed_rates):
    """Run the three check layers; return the list of failure reasons (empty = pass)."""
    reasons = []

    # --- LAYER 1: Syntax Validation (VAT ID) ---
    # We verify that the extracted VAT ID matches the official national format using Regex.
    if not vid:
        reasons.append("Missing VAT ID")
    elif not validate_vat_format(vid, country):
        reasons.append(f"Invalid VAT ID format for {country}")

    # --- LAYER 2: Business Policy Validation (VAT Rates) ---
    # We cross-check the extracted rate against the allowed VAT rates
    # configuration for the specific country.
    if country not in allowed_rates:
        reasons.append(f"Country code '{country}' not supported")
    elif vat_rate not in allowed_rates.get(country, []):
        reasons.append(f"Invalid VAT rate {vat_rate} for country {country}")

    # --- LAYER 3: Mathematical Validation ---
    # Since LLMs are non-deterministic, enforce a consistent algebraic loop.
    # Runs only when the first two layers passed and all numbers are present.
    valid_fields = [net_total, vat_rate, vat_amount, total_gross]
    if not reasons and all(v is not None for v in valid_fields):

        # Sub-check 1: Percentage Consistency (Net * Rate = VAT)
        expected_vat = round(net_total * vat_rate, 2)
        if abs(expected_vat - vat_amount) > 0.05:
            reasons.append(f"Math Fail: Net * Rate ({expected_vat}) != VAT ({vat_amount})")

        # Sub-check 2: Summation Integrity (Net + VAT = Total)
        expected_total = round(net_total + vat_amount, 2)
        if abs(expected_total - total_gross) > 0.05:
            reasons.append(f"Math Fail: Net + VAT ({expected_total}) != Total ({total_gross})")

        # Sub-check 3: Inverse Verification (Total - VAT = Net)
        # Ensures no phantom fees were added during the process.
        expected_net = round(total_gross - vat_amount, 2)
        if abs(expected_net - net_total) > 0.05:
            reasons.append(f"Math Fail: Total - VAT ({expected_net}) != Net ({net_total})")

    return reasons
