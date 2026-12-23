# Writing a pack

A pack holds everything that is specific to one use case. The engine in
`src/engine/` is the same for every pack. Example: [`vat_invoice_eu/`](vat_invoice_eu/).

```
packs/<name>/
  pack.yaml        extractor, model alias, system prompt, file names,
                   reference tables, preprocessing steps, rules (in order)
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
- A check returns a list of failure reasons (an empty list means it passed), or
  `ctx.skip("why")` when it does not apply to the document. `ctx.failures`
  holds the reasons of the earlier checks.
- Write reasons for a person: say what is wrong and with which value, for
  example `Invalid VAT rate 0.19 for country IT`.

Each check gives one result: the outcome (`passed`, `failed` or `skipped`), the
reasons and the data used.

`rules.py` imports nothing from the engine.
