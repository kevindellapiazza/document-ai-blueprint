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
        Tax 8.1%: 16.20 - Total: 216.20</input>
        <output>
        {"supplier_vat_id": "CHE999888777", "vat_rate": 0.081, "vat_amount": 16.2,
        "net_total": 200.0, "total_amount": 216.2, "currency": "CHF", "country": "CH"}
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
