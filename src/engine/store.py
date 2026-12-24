"""Persist results: DynamoDB for state, Parquet on S3 for analytics."""

import io
import logging
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq

from engine import aws, record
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


def save_status(item: dict):
    """Write the result record to the status table. Errors are raised."""
    aws.status_table().put_item(Item=to_dynamo_item(item))


def parquet_schema(summary_columns) -> pa.Schema:
    """Arrow schema of the Parquet row. Fixed types, so a missing value is a null
    of the right type and every file has the same schema for the Glue crawler."""
    return pa.schema(
        [(name, ARROW_TYPES[t]) for name, t in record.parquet_columns(summary_columns)]
    )


def save_parquet_to_s3(item: dict, document_id: str, summary_columns=()):
    """
    Persists the result in Apache Parquet format for analytics with Athena,
    without the DynamoDB-only columns, under <prefix><document_id>.parquet (the
    document ID holds the batch, so each batch is one folder). Errors are logged,
    not raised.
    """
    settings = get_settings()
    schema = parquet_schema(summary_columns)
    row = {name: item.get(name) for name in schema.names}
    try:
        table = pa.Table.from_pylist([row], schema=schema)
        buffer = io.BytesIO()
        pq.write_table(table, buffer)
        buffer.seek(0)
        output_key = f"{settings.parquet_prefix}{document_id}.parquet"
        aws.s3().upload_fileobj(buffer, settings.parquet_bucket, output_key)
    except Exception as e:
        logger.error(f"Failed to save Parquet: {e}")
