"""Evidence for every extracted field: the page and a short quote from the document.

The pack's schema.json defines the fields only. The engine wraps it into the
schema sent to the model, so every pack gets evidence without writing it:

    {"fields": <schema.json, unchanged>,
     "evidence": {<field>: {"page": integer, "quote": string}}}

Evidence is asked for the top-level fields. Page and quote are not nullable:
structured outputs limit how many values in one request may have alternative
types (such as "string or null"), so the model writes page 0 and an empty quote
when a field is not in the document, and the engine turns them into None.
Structured outputs cannot limit the length of a string either, so the prompt
asks for a short quote and the engine cuts it.
"""

# Longest quote kept, in characters.
QUOTE_MAX_CHARS = 200

INSTRUCTION = """<evidence>
Put the extracted values in "fields". For every field, also fill "evidence": the
page where the value appears (1 is the first page) and a short quote, at most 100
characters, copied exactly from the document. When the field is not in the
document, use 0 for the page and an empty string for the quote.
</evidence>
"""

def request_schema(fields_schema: dict) -> dict:
    """The schema sent to the model: the pack's fields plus evidence per field."""
    item = {
        "type": "object",
        "properties": {"page": {"type": "integer"}, "quote": {"type": "string"}},
        "required": ["page", "quote"],
        "additionalProperties": False,
    }
    names = list(fields_schema["properties"])
    return {
        "type": "object",
        "properties": {
            "fields": fields_schema,
            "evidence": {
                "type": "object",
                "properties": {name: item for name in names},
                "required": names,
                "additionalProperties": False,
            },
        },
        "required": ["fields", "evidence"],
        "additionalProperties": False,
    }


def build(fields: dict, evidence: dict) -> dict:
    """Evidence per field: {field: {"value", "page", "quote"}}.

    `fields` are the final values (validated and normalized), the ones the rules
    check and the record stores. A page below 1 and an empty quote become None; a long
    quote is cut to QUOTE_MAX_CHARS."""
    result = {}
    for name, value in fields.items():
        item = evidence.get(name) or {}
        page = item.get("page") or 0
        result[name] = {
            "value": value,
            "page": page if page > 0 else None,
            "quote": (item.get("quote") or "")[:QUOTE_MAX_CHARS] or None,
        }
    return result
