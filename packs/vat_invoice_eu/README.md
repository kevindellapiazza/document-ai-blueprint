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
| `reference/allowed-vat-rates.csv` | Allowed VAT rates per country (sources below) |

## Checks

1. `vat_id_format`: the VAT ID is present and matches the national format
   (spaces, dots and dashes are ignored).
2. `vat_rate_allowed`: the rate is in the table for the country. Skipped when
   the country is missing. Out of scope when the country is not in the table:
   the pack cannot judge the invoice, so it goes to review and is never
   rejected, whatever the other checks find.
3. `math_consistency`: net, VAT and total add up within 5 cents. Skipped, with
   the reason, when an earlier check failed or one of the four numbers is
   missing. It still runs for an out-of-scope country, so the reviewer sees the
   result.

## Decision

- **Approved:** all seven fields have a value, a page and a quote, and every
  check passed.
- **Rejected:** a check failed, every field it read has a value, a page and a
  quote, and the country is supported.
- **Review:** everything else, for example a missing field, a value without
  evidence, an unsupported country or a failed extraction.

Every record also stores one reason code (`reason_code`), for example
`out_of_scope` for an Austrian invoice, even when its total is wrong, and
`check_failed` for a rejected invoice. The full list is in
[`../README.md`](../README.md).

## Sources

Swiss rates (`CH`): Swiss Federal Tax Administration (ESTV), in force since
1 January 2024: normal rate 8.1%, reduced rate 2.6%, special rate for
accommodation 3.8% (before 2024: 7.7%, 2.5% and 3.7%). Checked on 2026-12-25:

- <https://www.estv.admin.ch/estv/en/home/value-added-tax/vat-rates-switzerland.html>
- <https://www.estv.admin.ch/en/development-swiss-vat-rates>

The rates of the other countries in the table have not been checked against an
official source yet.

## Schema

All seven fields are required and nullable: an invoice can lack any of them, and
a required field is never skipped by the model. That is 7 of the 16 values with
alternative types that one request may have. The schema rules and limits are in
[`../README.md`](../README.md).
