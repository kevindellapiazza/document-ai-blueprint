"""Persist results: DynamoDB for state, Parquet on S3 for analytics."""

import io
import logging
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq

from engine import aws, idempotency, record
from engine.config import get_settings

logger = logging.getLogger(__name__)

ARROW_TYPES = {"string": pa.string(), "int64": pa.int64(), "double": pa.float64(),
               "bool": pa.bool_()}


def to_dynamo_item(item: dict) -> dict:
    """DynamoDB needs Decimal instead of float; None values are left out."""
    return {
        k: (Decimal(str(v)) if isinstance(v, (float, int)) and not isinstance(v, bool) else v)
        for k, v in item.items() if v is not None
    }


def claim(item: dict, now: int) -> bool:
    """Claim the document before any paid call (see engine.idempotency)."""
    return idempotency.claim(aws.status_table(), to_dynamo_item(item), now)


def save_status(item: dict) -> bool:
    """Write the result record over the claim. False when a newer version of the
    file has claimed the document meanwhile. Other errors are raised."""
    return idempotency.save_final(aws.status_table(), to_dynamo_item(item))


def parquet_schema(summary_columns) -> pa.Schema:
    """Arrow schema of the Parquet row. Fixed types, so a missing value is a null
    of the right type and every file has the same schema for the Glue crawler."""
    return pa.schema(
        [(name, ARROW_TYPES[t]) for name, t in record.parquet_columns(summary_columns)]
    )


def parquet_key(prefix: str, batch_id: str, document_id: str) -> str:
    """<prefix>batch_id=<batch>/<file name>.parquet: one folder per batch, named
    so that Glue and Athena read it as the batch_id partition."""
    name = document_id.split("/", 1)[1]
    return f"{prefix}{record.PARTITION_COLUMN}={batch_id}/{name}.parquet"


def save_parquet_to_s3(item: dict, document_id: str, summary_columns=()):
    """
    Persists the result in Apache Parquet format for analytics with Athena,
    without the DynamoDB-only columns and without batch_id (the folder name),
    under parquet_key(). Errors are logged, not raised.
    """
    settings = get_settings()
    schema = parquet_schema(summary_columns)
    row = {name: item.get(name) for name in schema.names}
    try:
        table = pa.Table.from_pylist([row], schema=schema)
        buffer = io.BytesIO()
        pq.write_table(table, buffer)
        buffer.seek(0)
        output_key = parquet_key(settings.parquet_prefix, item["batch_id"], document_id)
        aws.s3().upload_fileobj(buffer, settings.parquet_bucket, output_key)
    except Exception as e:
        logger.error(f"Failed to save Parquet: {e}")
