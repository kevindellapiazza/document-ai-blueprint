"""Settings read from the Lambda environment (set by the SAM template)."""

import os
from dataclasses import dataclass
from functools import cache
from pathlib import Path

# src/config/, shipped inside the Lambda package next to the engine. Used when
# ENGINE_CONFIG_DIR is not set (tests, local runs).
DEFAULT_CONFIG_DIR = Path(__file__).resolve().parents[1] / "config"


@dataclass(frozen=True)
class Settings:
    # Bedrock is called in the stack's own region (AWS_REGION, set by the Lambda
    # runtime), which is also the region the IAM policy allows. Model IDs are not
    # settings: they live in src/config/models.yaml, behind aliases.
    bedrock_region: str
    status_table_name: str
    parquet_bucket: str
    parquet_prefix: str
    # Optional: SSM Parameter Store SecureString holding the Slack webhook URL.
    # Empty means Slack notifications are off.
    slack_parameter_name: str
    # Pack to run (folder name under PACKS_DIR). The pack chooses the extractor,
    # the model alias, the prompt, the schema and the checks.
    pack: str
    # Days after which uploaded documents are deleted. The stored record (which
    # holds quotes from the document) expires after the same period.
    document_retention_days: int
    # Limits checked before any paid call (template parameters MaxFileSizeMB,
    # MaxPages, MaxDocumentsPerBatch).
    max_file_size_mb: int = 4
    max_pages: int = 5
    max_documents_per_batch: int = 50


@cache
def get_settings() -> Settings:
    env = os.environ
    return Settings(
        bedrock_region=env["AWS_REGION"],
        status_table_name=env["STATUS_TABLE_NAME"],
        parquet_bucket=env["PARQUET_BUCKET"],
        parquet_prefix=env["PARQUET_PREFIX"],
        slack_parameter_name=env.get("SLACK_PARAMETER_NAME", ""),
        pack=env["PACK"],
        document_retention_days=int(env["DOCUMENT_RETENTION_DAYS"]),
        max_file_size_mb=int(env.get("MAX_FILE_SIZE_MB", "4")),
        max_pages=int(env.get("MAX_PAGES", "5")),
        max_documents_per_batch=int(env.get("MAX_DOCUMENTS_PER_BATCH", "50")),
    )


def config_dir() -> Path:
    """Folder with models.yaml and pricing.yaml (ENGINE_CONFIG_DIR, else src/config/)."""
    return Path(os.environ.get("ENGINE_CONFIG_DIR") or DEFAULT_CONFIG_DIR)
