"""
Document AI Blueprint - extraction worker (Lambda entry point).

Runs the pipeline for one uploaded document, driven by the configured pack
(PACK, loaded from PACKS_DIR):
1. Input checks: size limit and PDF signature.
2. Extraction: the pack's extractor returns the fields through the LLM gateway;
   the answer is validated against the pack's schema.json and carries evidence
   (page and short quote) for every field.
3. Checks: the pack's named rules, in the order of pack.yaml, one result each.
4. Decision: approved, review or rejected, with the pack's criteria.
5. Storage: DynamoDB (with an expiry time, see DOCUMENT_RETENTION_DAYS),
   Parquet on S3 without text from the document, optional Slack message.

The stored record still has the invoice fields of v3 as columns; it becomes
generic with the second pack.
"""

import datetime
import json
import logging
import os
import re
import time
from dataclasses import asdict
from functools import cache

from engine import notify, store
from engine.config import config_dir, get_settings
from engine.decision import APPROVED, decide
from engine.extract.base import ExtractionError, SourceDocument, preprocess
from engine.extract.registry import get_extractor
from engine.ingestion import MAX_FILE_SIZE_BYTES, is_valid_pdf
from engine.llm_gateway import LlmGateway
from engine.packs import load_pack
from engine.schema_model import FieldValidationError

# === Logging ===
logger = logging.getLogger()
logger.setLevel(logging.INFO)

# Version of the stored record. 2: decision, rule results, evidence, pack, expiry.
RECORD_VERSION = 2

# Numbers stored when the extraction failed (as in v3).
FAILED_EXTRACTION_NUMBERS = {
    "vat_rate": 0.0, "vat_amount": 0.0, "net_total": 0.0, "total_amount": 0.0,
}


@cache
def _pipeline():
    """The configured pack and its extractor, loaded once per Lambda container."""
    pack = load_pack(get_settings().pack)
    gateway = LlmGateway.from_config(config_dir())
    gateway.model(pack.model_alias)  # unknown alias: fail now, not on every document
    return pack, get_extractor(pack.extractor, gateway)


def document_id(key):
    """File name without the .pdf extension (any letter case)."""
    return re.sub(r"\.pdf$", "", os.path.basename(key), flags=re.IGNORECASE)


def lambda_handler(event, context):
    # Fail fast on a missing setting, a broken pack or a bad model config,
    # before any AWS call or write.
    get_settings()
    pack, extractor = _pipeline()

    bucket = event['Records'][0]['s3']['bucket']['name']
    key = event['Records'][0]['s3']['object']['key']
    invoice_id = document_id(key)

    # === SECURITY CHECK: Demo Mode Limit ===
    # If file > 2MB, block it to prevent cost abuse
    if event['Records'][0]['s3']['object']['size'] > MAX_FILE_SIZE_BYTES:
        logger.warning(f"File {key} too large (>2MB). Skipping for Demo Mode.")
        return {'statusCode': 400, 'body': 'File too large'}

    # If file is not a PDF, stop processing
    if not is_valid_pdf(bucket, key):
        logger.warning(f"File {key} is NOT a valid PDF. Skipping.")
        return {'statusCode': 400, 'body': 'Invalid file type'}

    logger.info(f"Processing {invoice_id} from s3://{bucket}/{key}")

    # 1-2. Extraction. Errors while reading the document (S3, OCR) are raised;
    # a failed model step or an answer that does not match the pack schema is
    # a failed extraction (fields None), which goes to review.
    doc = preprocess(SourceDocument(bucket=bucket, key=key), pack.preprocessing)
    fields, evidence, full_text = _extract(pack, extractor, doc)

    # 3. Checks: the pack's rules, in order. Rule names and outcomes only in the
    # logs: no document values.
    results = pack.run_rules(fields) if fields is not None else []
    if results:
        logger.info("Checks: " + ", ".join(f"{r.rule}={r.outcome}" for r in results))
    outcome = decide(pack.decision_policy, fields, evidence, results)
    logger.info(f"Decision: {outcome.outcome}. Reasons: {list(outcome.reasons)}")

    # 4. Store results
    result_item = {
        "invoice_id": invoice_id,
        **_invoice_columns(fields),
        **_decision_columns(outcome),
        "ocr_text": full_text[:3000],  # Truncate for DynamoDB limits
        "timestamp": datetime.datetime.utcnow().isoformat(),
        "record_version": RECORD_VERSION,
        "pack": pack.name,
        "decision": outcome.outcome,
        "checks": json.dumps([asdict(r) for r in results], ensure_ascii=False),
        "evidence": json.dumps(_page_and_quote(evidence), ensure_ascii=False),
        "expires_at": int(time.time()) + get_settings().document_retention_days * 86400,
    }
    country = (fields or {}).get("country")

    try:
        # Save to DynamoDB
        store.save_status(result_item)

        # Save to S3 (Parquet)
        store.save_parquet_to_s3(result_item, invoice_id)

        # Notify Slack
        notify.send_slack_notification(
            f"Invoice {invoice_id} | {country} | {outcome.outcome} | {result_item['reason']}"
        )

    except Exception as e:
        logger.error(f"Storage failed: {e}")
        raise

    return {'statusCode': 200, 'body': json.dumps('Validation complete')}


def _extract(pack, extractor, doc):
    """(fields, evidence, document text); fields is None when the extraction failed."""
    try:
        result = extractor.extract(doc, pack.task)
    except ExtractionError as e:
        logger.error(f"AI Extraction Failed: {e}")
        return None, {}, e.text or ""
    try:
        fields, evidence = pack.read_answer(result.fields)
    except FieldValidationError as e:
        logger.error(f"AI Extraction Failed: {e}")
        return None, {}, result.text or ""
    with_page = sum(1 for e in evidence.values() if e["page"] is not None)
    logger.info(f"Evidence: page found for {with_page} of {len(evidence)} fields")
    return fields, evidence, result.text or ""


def _invoice_columns(fields):
    """The invoice fields as stored since v3: text "N/A" when missing, numbers 0.0
    when the extraction failed."""
    f = fields if fields is not None else FAILED_EXTRACTION_NUMBERS
    return {
        "country": f.get("country") or "N/A",
        "vat_rate": f.get("vat_rate"),
        "vat_amount": f.get("vat_amount"),
        "net_total": f.get("net_total"),
        "total_amount": f.get("total_amount"),
        "currency": f.get("currency") or "N/A",
        "supplier_vat_id": f.get("supplier_vat_id") or "N/A",
    }


def _decision_columns(outcome):
    """status and reason, kept for the email alerts and the v1 console:
    PASS only when approved."""
    return {
        "status": "PASS" if outcome.outcome == APPROVED else "FAIL",
        "reason": "; ".join(outcome.reasons) or "Passed",
    }


def _page_and_quote(evidence):
    """Evidence without the values, which are already in the record."""
    return {name: {"page": e["page"], "quote": e["quote"]} for name, e in evidence.items()}
