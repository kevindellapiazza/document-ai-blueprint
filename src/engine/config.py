"""Settings read from the Lambda environment (set by the SAM template)."""

import os
from dataclasses import dataclass
from functools import cache


@dataclass(frozen=True)
class Settings:
    # Inference profile ID (e.g. "eu.anthropic.claude-haiku-4-5-20251001-v1:0"),
    # so no account number is needed.
    bedrock_model_id: str
    # The profile is called in the stack's own region (AWS_REGION, set by the
    # Lambda runtime), which is also the region the IAM policy allows.
    bedrock_region: str
    status_table_name: str
    config_bucket: str
    config_file_key: str
    parquet_bucket: str
    parquet_prefix: str
    # Optional: SSM Parameter Store SecureString holding the Slack webhook URL.
    # Empty means Slack notifications are off.
    slack_parameter_name: str


@cache
def get_settings() -> Settings:
    env = os.environ
    return Settings(
        bedrock_model_id=env["BEDROCK_MODEL_ID"],
        bedrock_region=env["AWS_REGION"],
        status_table_name=env["STATUS_TABLE_NAME"],
        config_bucket=env["CONFIG_BUCKET"],
        config_file_key=env["CONFIG_FILE_KEY"],
        parquet_bucket=env["PARQUET_BUCKET"],
        parquet_prefix=env["PARQUET_PREFIX"],
        slack_parameter_name=env.get("SLACK_PARAMETER_NAME", ""),
    )
