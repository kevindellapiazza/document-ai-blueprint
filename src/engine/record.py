"""The stored result record: its columns, the same for every pack.

One record per document, written to DynamoDB (operational state) and to Parquet
(analytics). The extracted fields are one JSON text column, so the record does
not change with the pack; a pack may copy a few scalar fields into their own
columns ("summary_columns" in pack.yaml) for charts and SQL queries.
"""

# 3: generic record (fields as JSON, pack summary columns), document_id with the
#    batch, batch_id, source_key, cost_eur and usage.
RECORD_VERSION = 3

# Columns written to Parquet, in order, with their Arrow type. The pack's summary
# columns are inserted after "reason".
BASE_COLUMNS_BEFORE_SUMMARY = (
    ("document_id", "string"),
    ("batch_id", "string"),
    ("source_key", "string"),
    ("pack", "string"),
    ("record_version", "int64"),
    ("decision", "string"),
    ("status", "string"),
    ("reason", "string"),
)
BASE_COLUMNS_AFTER_SUMMARY = (
    ("fields", "string"),
    ("checks", "string"),
    ("cost_eur", "double"),
    ("usage", "string"),
    ("timestamp", "string"),
)

# Kept in DynamoDB only, never in Parquet: text copied from the document
# (OCR text, evidence quotes) and the DynamoDB expiry time. DynamoDB deletes the
# record when it expires, so document text lives as long as the document itself.
DYNAMODB_ONLY_COLUMNS = ("ocr_text", "evidence", "expires_at")

# Names a pack cannot use for a summary column.
RESERVED_COLUMNS = frozenset(
    name for name, _ in BASE_COLUMNS_BEFORE_SUMMARY + BASE_COLUMNS_AFTER_SUMMARY
) | frozenset(DYNAMODB_ONLY_COLUMNS)

# Arrow type of a summary column, from the JSON Schema type of the field.
SUMMARY_COLUMN_TYPES = {
    "string": "string",
    "number": "double",
    "integer": "int64",
    "boolean": "bool",
}


def parquet_columns(summary_columns) -> list[tuple[str, str]]:
    """(name, Arrow type) of every Parquet column, for a pack's summary columns
    given as (name, JSON Schema type) pairs."""
    summary = [(name, SUMMARY_COLUMN_TYPES[json_type]) for name, json_type in summary_columns]
    return [*BASE_COLUMNS_BEFORE_SUMMARY, *summary, *BASE_COLUMNS_AFTER_SUMMARY]
