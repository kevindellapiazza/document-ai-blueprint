"""AWS clients, created on first use and reused for the life of the container.

Creating them lazily keeps the engine importable without AWS configuration
(for example in unit tests, which replace these functions with fakes).
"""

from functools import cache

import boto3
from botocore.config import Config

from engine.config import get_settings


@cache
def s3():
    return boto3.client("s3")


@cache
def textract():
    return boto3.client("textract")


@cache
def bedrock_runtime():
    return boto3.client(service_name="bedrock-runtime", region_name=get_settings().bedrock_region)


# The LLM gateway's client: botocore's standard retry mode retries throttling and
# transient errors (read timeouts included) with exponential backoff and jitter.
# read_timeout is per attempt: the worst case is about 3 x 50 s, so the Lambda timeout
# must be sized for it when the extractors start using this client.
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
