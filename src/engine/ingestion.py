"""Checks on an incoming document before any paid service is called."""

import logging

from engine import aws

logger = logging.getLogger(__name__)

# Demo mode limit: larger files are skipped to prevent cost abuse.
MAX_FILE_SIZE_BYTES = 2 * 1024 * 1024


def is_valid_pdf(bucket, key):
    """
    Ensures the file is a genuine PDF by inspecting the file header.
    """
    try:
        # read 4 byte (Range request)
        response = aws.s3().get_object(
            Bucket=bucket,
            Key=key,
            Range='bytes=0-4'
        )
        header = response['Body'].read()
        if header.startswith(b'%PDF'):
            return True
        return False
    except Exception as e:
        logger.error(f"Error checking file header: {e}")
        return False
