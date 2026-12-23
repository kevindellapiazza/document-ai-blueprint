"""Extraction task for EU VAT invoices: instructions, output schema, model alias.

Temporary home: this moves into the vat_invoice_eu pack (schema and prompt files)
when the pack loader exists. The prompt is the v3 few-shot prompt, kept on purpose;
only the lines about the answer format were dropped, because structured outputs now
enforce the JSON shape.
"""

from engine.extract.base import ExtractionTask

SYSTEM = (
    "You are a professional financial auditor."
    "You output only raw JSON blocks based on the examples provided."
)

INSTRUCTIONS = """
<examples>
    <example>
        <input>Fattura n. 123 - Rossi SRL - IT01234567890 - 100.00 EUR -
        IVA 22%: 22.00 - Totale: 122.00</input>
        <output>
        {"supplier_vat_id": "IT01234567890", "vat_rate": 0.22, "vat_amount": 22.0,
        "net_total": 100.0, "total_amount": 122.0, "currency": "€", "country": "IT"}
        </output>
    </example>
    <example>
        <input>CHE-999.888.777 MWST - Subtotal: 200.00 CHF -
        Tax 7.7%: 15.40 - Total: 215.40</input>
        <output>
        {"supplier_vat_id": "CHE999888777", "vat_rate": 0.077, "vat_amount": 15.4,
        "net_total": 200.0, "total_amount": 215.4, "currency": "CHF", "country": "CH"}
        </output>
    </example>
</examples>

<instructions>
Extract these fields from the invoice into JSON:
1. supplier_vat_id (no spaces or dots)
2. vat_rate (decimal, e.g. 0.22)
3. vat_amount (numeric)
4. net_total (numeric)
5. total_amount (numeric)
6. currency (symbol or code)
7. country (ISO 2-letter)
RULE: If VAT ID starts with "CHE", country MUST be "CH".
Use null for a field that is not on the invoice.
</instructions>
"""


def _nullable(json_type: str) -> dict:
    return {"anyOf": [{"type": json_type}, {"type": "null"}]}


# Every field is required in the answer and may be null when the invoice lacks it.
# Structured outputs need additionalProperties: false on every object.
SCHEMA = {
    "type": "object",
    "properties": {
        "supplier_vat_id": _nullable("string"),
        "vat_rate": _nullable("number"),
        "vat_amount": _nullable("number"),
        "net_total": _nullable("number"),
        "total_amount": _nullable("number"),
        "currency": _nullable("string"),
        "country": _nullable("string"),
    },
    "required": [
        "supplier_vat_id",
        "vat_rate",
        "vat_amount",
        "net_total",
        "total_amount",
        "currency",
        "country",
    ],
    "additionalProperties": False,
}

INVOICE_TASK = ExtractionTask(
    system=SYSTEM,
    instructions=INSTRUCTIONS,
    schema=SCHEMA,
    model_alias="haiku",
)
