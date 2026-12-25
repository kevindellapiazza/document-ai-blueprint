"""The stored result record: its columns, the same for every pack.

One record per document, written to DynamoDB (operational state) and to Parquet
(analytics). The extracted fields are one JSON text column, so the record does
not change with the pack; a pack may copy a few scalar fields into their own
columns ("summary_columns" in pack.yaml) for charts and SQL queries.
"""

# 3: generic record (fields as JSON, pack summary columns), document_id with the
#    batch, batch_id, source_key, cost_eur and usage.
# 4: reason_code, one fixed code per decision (see engine.decision.REASON_CODES).
RECORD_VERSION = 4

# Columns of the record, in order, with their Arrow type. The pack's summary
# columns are inserted after "reason_code". In Parquet, batch_id is the folder name
# (PARTITION_COLUMN), not a column inside the file.
BASE_COLUMNS_BEFORE_SUMMARY = (
    ("document_id", "string"),
    ("batch_id", "string"),
    ("source_key", "string"),
    ("pack", "string"),
    ("record_version", "int64"),
    ("decision", "string"),
    ("status", "string"),
    ("reason", "string"),
    ("reason_code", "string"),
)
BASE_COLUMNS_AFTER_SUMMARY = (
    ("fields", "string"),
    ("checks", "string"),
    ("cost_eur", "double"),
    ("usage", "string"),
    ("timestamp", "string"),
)

# Kept in DynamoDB only, never in Parquet: text copied from the document
# (OCR text, evidence quotes), the DynamoDB expiry time, and the processing state
# with the file hash (see engine.idempotency). DynamoDB deletes the record when it
# expires, so document text lives as long as the document itself.
DYNAMODB_ONLY_COLUMNS = ("ocr_text", "evidence", "expires_at", "content_hash", "state")

# Parquet files are written under <prefix>batch_id=<batch>/: Glue and Athena read
# the folder name as a partition column with this name.
PARTITION_COLUMN = "batch_id"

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
    """(name, Arrow type) of every column inside a Parquet file, for a pack's
    summary columns given as (name, JSON Schema type) pairs. The partition column
    (batch_id) is left out: it is the folder name."""
    summary = [(name, SUMMARY_COLUMN_TYPES[json_type]) for name, json_type in summary_columns]
    columns = [*BASE_COLUMNS_BEFORE_SUMMARY, *summary, *BASE_COLUMNS_AFTER_SUMMARY]
    return [(name, t) for name, t in columns if name != PARTITION_COLUMN]
