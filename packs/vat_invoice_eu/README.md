# Pack `vat_invoice_eu`

Supplier invoices from Italy, Germany, France, Spain, Switzerland and Belgium.

A pack holds everything that is specific to one use case; the engine in
`src/engine/` stays the same for every pack. How to write one: [`../README.md`](../README.md).

| File | What it holds |
|---|---|
| `pack.yaml` | Extractor (`claude_pdf`), model alias (`haiku`), system prompt, file names, reference tables, preprocessing steps (none), the checks to run, in order, the decision criteria, the summary columns of the stored record (country, total amount, currency) |
| `schema.json` | The seven fields to extract. Sent to the model inside the structured-output format, with the evidence (page and quote) the engine adds, and used to validate every answer |
| `prompt.md` | Instructions and two examples for the model |
| `rules.py` | The checks, declared by name in `RULES` with the fields and tables they use, and `normalize()` (country `CHE` becomes `CH`) |
| `reference/allowed-vat-rates.csv` | Allowed VAT rates per country |

## Checks

1. `vat_id_format`: the VAT ID is present and matches the national format
   (spaces, dots and dashes are ignored).
2. `vat_rate_allowed`: the rate is in the table for the country. Skipped when
   the country is missing or not in the table: the invoice is out of scope, so
   it goes to review instead of being rejected.
3. `math_consistency`: net, VAT and total add up within 5 cents. Skipped, with
   the reason, unless the first two checks passed and all four numbers are present.

## Decision

- **Approved:** all seven fields have a value, a page and a quote, and every
  check passed.
- **Rejected:** a check failed, and every field it read has a value, a page and
  a quote.
- **Review:** everything else, for example a missing field, a value without
  evidence, an unsupported country or a failed extraction.

## Schema

All seven fields are required and nullable: an invoice can lack any of them, and
a required field is never skipped by the model. That is 7 of the 16 values with
alternative types that one request may have. The schema rules and limits are in
[`../README.md`](../README.md).
