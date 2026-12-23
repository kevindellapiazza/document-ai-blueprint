"""AWS clients, created on first use and reused for the life of the container.

Creating them lazily keeps the engine importable without AWS configuration
(for example in unit tests, which replace these functions with fakes).
"""

from functools import cache

import boto3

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


@cache
def ssm():
    return boto3.client("ssm")


@cache
def status_table():
    return boto3.resource("dynamodb").Table(get_settings().status_table_name)
