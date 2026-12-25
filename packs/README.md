# Writing a pack

A pack holds everything that is specific to one use case. The engine in
`src/engine/` is the same for every pack. Example: [`vat_invoice_eu/`](vat_invoice_eu/).

```
packs/<name>/
  pack.yaml        extractor, model alias, system prompt, file names,
                   reference tables, preprocessing steps, rules (in order),
                   decision criteria, summary columns
  schema.json      the fields to extract
  prompt.md        instructions and examples for the model
  rules.py         the checks, and an optional normalize()
  reference/*.csv  reference tables (CSV with a header row)
```

The engine checks the whole pack when it loads. A broken pack stops with a
message that names the pack, the file and the problem, before any document is
processed.

## Fields: `schema.json`

`schema.json` lists the fields to extract. It may use only what both Bedrock
structured outputs and the engine's validator support:

- objects with `properties`, optional `required` and `"additionalProperties": false`
- `string` (optionally with `enum`), `number`, `integer`, `boolean`, `null`
- arrays with `items`
- nullable values written as `"anyOf": [<schema>, {"type": "null"}]`
- `description`

Anything else (for example `minimum`, `pattern`, `format` or `$ref`) stops the
pack from loading, with the path of the problem in the message.

### Keep the schema simple: few nullable fields

Structured outputs accept at most **16 values with alternative types** (each
`anyOf`, such as "number or null") and at most **24 optional properties** (not
listed in `required`) in one request. The engine rejects a pack above either
limit when it loads, and lists the fields that count.

These are not the only limits. Bedrock also limits the size of the compiled
schema. Nullable fields, optional properties and nested objects (for example
line items in an array) multiply each other, so a schema can be refused with
"Schema is too complex for compilation" even below 16 and 24. Therefore:

- Make a field nullable only when the document can really lack it.
- Prefer `required` fields; let the model write the value it finds.
- In nested objects and arrays, keep the fields few and mostly not nullable.
- Test a new or changed schema with one real call before relying on it.

### Evidence is added by the engine

Do not add evidence to `schema.json`. The engine sends the model your fields
under `"fields"`, and asks for `"evidence"` next to them: for every top-level
field, the page (1 is the first page) and a short quote copied from the
document. The evidence uses no alternative types and no optional properties,
so it does not count toward the limits above. Page 0 and an empty quote mean
"not found" and become empty values. Quotes are cut at 200 characters.

## Checks: `rules.py`

`RULES` declares each check by name: the function, the fields it reads and the
reference tables it uses.

```python
RULES = {
    "vat_rate_allowed": {
        "check": vat_rate_allowed,
        "fields": ["country", "vat_rate"],
        "reference": ["allowed_vat_rates"],
    },
}
```

- `pack.yaml` lists the checks to run, in order.
- When the pack loads, the engine checks that every listed check is in `RULES`,
  that its fields are in `schema.json` and that its tables are in `pack.yaml`.
- A check receives only the fields and tables it declared, so its result shows
  exactly the data it used.
- A check returns one of:
  - a list of failure reasons (an empty list means it passed);
  - `ctx.skip("why")` when it cannot run on the document, for example because
    a value is missing;
  - `ctx.out_of_scope("why")` when the document is outside what the pack covers,
    for example a country without reference data. The document then goes to
    review and is never rejected, even when another check fails.
- `ctx.failures` holds the reasons of the earlier failed checks. A skipped or
  out-of-scope check is not a failure, so the later checks still run.
- Write reasons for a person: say what is wrong and with which value, for
  example `Invalid VAT rate 0.19 for country IT`.

Each check gives one result: the outcome (`passed`, `failed`, `skipped` or
`out_of_scope`), the reasons and the data used.

`rules.py` imports nothing from the engine.

## Decision: `pack.yaml`

The engine gives every document one decision: `approved`, `review` or
`rejected`. It approves on its own only when everything is safe; when in doubt,
a person reviews the document. The pack sets the criteria:

```yaml
decision:
  required_fields: [supplier_vat_id, vat_rate]   # need a value and evidence
  reject_rules: [vat_rate_allowed]               # may reject the document
```

The engine checks these cases in order. The first one that matches gives the decision:

1. The extraction failed (model error, or an answer that does not match the
   schema): `review`.
2. A check returned `ctx.out_of_scope(...)`: `review`. A pack cannot judge a
   document outside its scope, so it never rejects it.
3. A check in `reject_rules` failed, and every field it read has a value, a page
   and a quote: `rejected`.
4. Any other failed check, a skipped check, or a required field without a value
   or without evidence: `review`.
5. Otherwise: `approved`.

Without a `decision` section, every field in `schema.json` is required and no
check can reject. A check that does not apply to a document should return
`ctx.skip("why")`: the document then goes to review instead of being rejected.
List a check in `reject_rules` only when its failure, on values the model has
shown in the document, really means the document is wrong. A check that declares
no fields has no evidence to look at, so in `reject_rules` its failure always rejects.

### Reason codes

Besides the reasons (text for a person), every record has one `reason_code` from
a fixed list, so evaluations and the console can group documents without
reading the text. When several apply, the first one in this list wins:

| Code | Meaning |
|---|---|
| `extraction_failed` | The model gave no usable answer (`review`) |
| `out_of_scope` | A check said the pack does not cover this document (`review`) |
| `check_failed` | A check found something wrong (`rejected`, or `review` when the values lack evidence or the check is not in `reject_rules`) |
| `rule_skipped` | A check could not run on this document (`review`) |
| `missing_value` | A required field has no value (`review`) |
| `missing_evidence` | A required field has a value but no page or quote (`review`) |

An approved document has an empty code.

## Stored record: `summary_columns`

The stored record is the same for every pack. All extracted fields are kept
together as JSON text in the `fields` column. For charts and SQL queries, a pack
can copy a few fields into their own columns:

```yaml
summary_columns: [country, total_amount, currency]
```

Each name must be a top-level field of `schema.json` with a single value (text,
number, integer or true/false), and must not reuse a name of the record itself
(for example `decision` or `cost_eur`). Keep the list short: the columns are for
grouping and totals, not for every field.
