# Pack `vat_invoice_eu`

Supplier invoices from Italy, Germany, France, Spain, Switzerland and Belgium.

A pack holds everything that is specific to one use case; the engine in
`src/engine/` stays the same for every pack.

| File | What it holds |
|---|---|
| `pack.yaml` | Extractor (`claude_pdf`), model alias (`haiku`), system prompt, file names, reference tables, preprocessing steps (none), the checks to run, in order |
| `schema.json` | The seven fields to extract. Sent to the model as the structured-output format and used to validate every answer |
| `prompt.md` | Instructions and two examples for the model |
| `rules.py` | The checks, registered by name in `RULES`, and `normalize()` (country `CHE` becomes `CH`) |
| `reference/allowed-vat-rates.csv` | Allowed VAT rates per country |

## Checks

1. `vat_id_format`: the VAT ID is present and matches the national format
   (spaces, dots and dashes are ignored).
2. `vat_rate_allowed`: the country is supported and the rate is in the table.
3. `math_consistency`: net, VAT and total add up within 5 cents. Runs only when
   the first two checks passed and all four numbers are present.

## Schema rules

`schema.json` may use only what both Bedrock structured outputs and the engine's
validator support: objects with `properties`, optional `required` and
`"additionalProperties": false`; `string` (optionally with `enum`), `number`,
`integer`, `boolean`, `null`; arrays with `items`; nullable values written as
`"anyOf": [<schema>, {"type": "null"}]`; and `description`. Anything else (for
example `minimum`, `pattern`, `format` or `$ref`) stops the pack from loading,
with the path of the problem in the message.
