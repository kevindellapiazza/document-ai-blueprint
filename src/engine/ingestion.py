"""Checks on an incoming document before any paid service is called.

The worker reads the object once, then checks, in this order: PDF signature,
pages (readable, not encrypted, not over the limit) and, for a batch, its place
among the first documents of the batch folder. A document that fails a check is
skipped with a warning: it is never sent to the model.
"""

import io
import logging

from pypdf import PdfReader

from engine import aws

logger = logging.getLogger(__name__)

PDF_SIGNATURE = b"%PDF"
# One S3 list call returns at most 1,000 keys: a document past them is over any
# batch limit this engine accepts.
LIST_PAGE_SIZE = 1000


def read_document(bucket: str, key: str) -> bytes:
    """The uploaded file. S3 errors are raised (the message is retried)."""
    return aws.s3().get_object(Bucket=bucket, Key=key)["Body"].read()


def pdf_pages(data: bytes) -> int | None:
    """Number of pages, or None when the file is not a readable, unencrypted PDF."""
    if not data.startswith(PDF_SIGNATURE):
        return None
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            return None
        return len(reader.pages)
    except Exception as e:  # pypdf raises several error types on broken files
        logger.warning(f"PDF could not be read: {type(e).__name__}")
        return None


def within_batch_limit(bucket: str, folder: str, key: str, limit: int) -> bool:
    """True when key is among the first `limit` PDF files of its folder, in key
    order (with fewer files than the limit, every file is). One S3 list call;
    files directly in the folder only."""
    response = aws.s3().list_objects_v2(
        Bucket=bucket, Prefix=folder, Delimiter="/", MaxKeys=LIST_PAGE_SIZE
    )
    # Lower-case ".pdf" only, like the S3 notification filter: other files never
    # reach the worker, so they do not take a place in the batch.
    keys = sorted(
        obj["Key"] for obj in response.get("Contents", []) if obj["Key"].endswith(".pdf")
    )
    return len(keys) < limit or key in keys[:limit]
