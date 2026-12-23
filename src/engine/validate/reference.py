"""Reference tables used by the checks."""

import csv
import logging

from engine import aws
from engine.config import get_settings

logger = logging.getLogger(__name__)

CACHED_ALLOWED_RATES = None


def load_allowed_rates():
    """
    Retrieves VAT rate configurations from S3.
    Implements a basic in-memory cache to optimize performance.
    """
    global CACHED_ALLOWED_RATES
    if CACHED_ALLOWED_RATES:
        return CACHED_ALLOWED_RATES

    settings = get_settings()
    logger.info(
        f"Loading VAT rates from s3://{settings.config_bucket}/{settings.config_file_key}"
    )
    try:
        resp = aws.s3().get_object(Bucket=settings.config_bucket, Key=settings.config_file_key)
        lines = resp['Body'].read().decode('utf-8').splitlines()
        reader = csv.DictReader(lines)
        rates = {}
        for row in reader:
            country = row['country'].upper()
            rate = float(row['rate'])
            rates.setdefault(country, []).append(rate)

        CACHED_ALLOWED_RATES = rates
        return rates
    except Exception as e:
        logger.error(f"Failed to load config file: {e}")
        raise
