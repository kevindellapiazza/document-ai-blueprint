"""AWS clients, created on first use and reused for the life of the container.

Creating them lazily keeps the engine importable without AWS configuration
(for example in unit tests, which replace these functions with fakes).
"""

from functools import cache

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, HTTPClientError
from botocore.exceptions import ConnectionError as BotoConnectionError

from engine.config import get_settings


@cache
def s3():
    return boto3.client("s3")


@cache
def textract():
    return boto3.client("textract")


# The LLM gateway's client: botocore's standard retry mode retries throttling and
# transient errors (read timeouts included) with exponential backoff and jitter.
# read_timeout is per attempt: the worst case is about 3 x (5 + 50) s plus backoff,
# so the extraction Lambda timeout (infra/template.yaml) is sized above it.
LLM_CLIENT_CONFIG = Config(
    retries={"mode": "standard", "total_max_attempts": 3},  # first call + 2 retries
    connect_timeout=5,
    read_timeout=50,
)


@cache
def llm_runtime():
    return boto3.client(
        service_name="bedrock-runtime",
        region_name=get_settings().bedrock_region,
        config=LLM_CLIENT_CONFIG,
    )


@cache
def ssm():
    return boto3.client("ssm")


@cache
def status_table():
    return boto3.resource("dynamodb").Table(get_settings().status_table_name)


# Errors that may pass if the same call is made again later: throttling, service
# hiccups and network timeouts, once botocore's own retries are used up. The
# worker raises them so SQS delivers the message again (then the dead-letter
# queue), instead of storing a failed extraction.
TRANSIENT_ERROR_CODES = frozenset({
    "ThrottlingException",
    "TooManyRequestsException",
    "ServiceUnavailableException",
    "InternalServerException",
    "InternalServerError",
    "ModelNotReadyException",
    "ServiceQuotaExceededException",
    "ProvisionedThroughputExceededException",
})


def is_transient(error: BaseException) -> bool:
    """True for an AWS error worth retrying later (see TRANSIENT_ERROR_CODES)."""
    if isinstance(error, (BotoConnectionError, HTTPClientError)):
        return True
    if isinstance(error, ClientError):
        return error.response.get("Error", {}).get("Code") in TRANSIENT_ERROR_CODES
    return False
