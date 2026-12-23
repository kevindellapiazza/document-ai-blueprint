"""Persist results: DynamoDB for state, Parquet on S3 for analytics."""

import logging
import os
from decimal import Decimal

import pyarrow as pa
import pyarrow.parquet as pq

from engine import aws
from engine.config import get_settings

logger = logging.getLogger(__name__)

# Kept in DynamoDB only, never in Parquet: text copied from the document
# (OCR text, evidence quotes) and the DynamoDB expiry time. DynamoDB deletes the
# record when it expires, so document text lives as long as the document itself.
DYNAMODB_ONLY_COLUMNS = ("ocr_text", "evidence", "expires_at")


def to_dynamo_item(record: dict) -> dict:
    """DynamoDB needs Decimal instead of float; None values are left out."""
    return {
        k: (Decimal(str(v)) if isinstance(v, (float, int)) else v)
        for k, v in record.items() if v is not None
    }


def save_status(record: dict):
    """Write the result record to the status table. Errors are raised."""
    aws.status_table().put_item(Item=to_dynamo_item(record))


def save_parquet_to_s3(data: dict, key: str):
    """
    Persists the result in Apache Parquet format for analytics with Athena,
    without the DynamoDB-only columns. Errors are logged, not raised.
    """
    settings = get_settings()
    row = {k: v for k, v in data.items() if k not in DYNAMODB_ONLY_COLUMNS}
    try:
        tbl = pa.Table.from_pylist([row])
        tmp_path = f"/tmp/{key}.parquet"
        pq.write_table(tbl, tmp_path)

        output_key = f"{settings.parquet_prefix}{key}.parquet"
        with open(tmp_path, 'rb') as f:
            aws.s3().upload_fileobj(f, settings.parquet_bucket, output_key)
        os.remove(tmp_path)
    except Exception as e:
        logger.error(f"Failed to save Parquet: {e}")
