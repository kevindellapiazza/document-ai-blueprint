"""
Document AI Blueprint - extraction worker (Lambda entry point).

Runs the pipeline for one uploaded document, driven by the configured pack
(PACK, loaded from PACKS_DIR):
1. Input checks: size limit and PDF signature.
2. Extraction: the pack's extractor returns the fields through the LLM gateway;
   the answer is validated against the pack's schema.json and carries evidence
   (page and short quote) for every field.
3. Checks: the pack's named rules, in the order of pack.yaml, one result each.
4. Storage: DynamoDB, Parquet on S3, optional Slack message.

The stored record still has the invoice fields of v3; it becomes generic when
the record format is reworked.
"""

import datetime
import json
import logging
import os
import re
from functools import cache

from engine import notify, store
from engine.config import config_dir, get_settings
from engine.extract.base import ExtractionError, SourceDocument, preprocess
from engine.extract.registry import get_extractor
from engine.ingestion import MAX_FILE_SIZE_BYTES, is_valid_pdf
from engine.llm_gateway import LlmGateway
from engine.packs import failure_reasons, load_pack
from engine.schema_model import FieldValidationError

# === Logging ===
logger = logging.getLogger()
logger.setLevel(logging.INFO)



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
    # recorded as "AI Extraction Failed".
    doc = preprocess(SourceDocument(bucket=bucket, key=key), pack.preprocessing)
    extracted = None
    try:
        result = extractor.extract(doc, pack.task)
        full_text = result.text or ""
        extracted, evidence = pack.read_answer(result.fields)
        with_page = sum(1 for e in evidence.values() if e["page"] is not None)
        logger.info(f"Evidence: page found for {with_page} of {len(evidence)} fields")
    except ExtractionError as e:
        logger.error(f"AI Extraction Failed: {e}")
        full_text = e.text or ""
    except FieldValidationError as e:
        logger.error(f"AI Extraction Failed: {e}")

    # Variables initialization
    country = None
    vat_rate = 0.0
    vat_amount = 0.0
    net_total = 0.0
    total_gross = 0.0
    currency_symbol = None
    vid = None
    reasons = []
    status = "PASS"

    if extracted:
        logger.info(f"✅ AI Data: {extracted}")
        country = extracted.get("country")
        vat_rate = extracted.get("vat_rate")
        vat_amount = extracted.get("vat_amount")
        net_total = extracted.get("net_total")
        currency_symbol = extracted.get("currency")
        vid = extracted.get("supplier_vat_id")
        total_gross = extracted.get("total_amount")
    else:
        logger.warning("⚠️ AI Extraction failed or returned None.")
        status = "FAIL"
        reasons.append("AI Extraction Failed")

    # 3. Checks: the pack's rules, in order.
    if status != "FAIL":
        results = pack.run_rules(extracted)
        # Rule names and outcomes only: no document values in the logs.
        logger.info("Checks: " + ", ".join(f"{r.rule}={r.outcome}" for r in results))
        reasons = failure_reasons(results)
        if reasons:
            status = "FAIL"

    logger.info(f"Validation: {status}. Reason: {reasons}")

    # 4. Store Results
    result_item = {
        'invoice_id': invoice_id,
        'country': country or "N/A",
        'vat_rate': vat_rate,
        'vat_amount': vat_amount,
        'net_total': net_total,
        'total_amount': total_gross,
        'currency': currency_symbol or "N/A",
        'supplier_vat_id': vid or "N/A",
        'status': status,
        'reason': "; ".join(reasons) or "Passed",
        'ocr_text': full_text[:3000],  # Truncate for DynamoDB limits
        'timestamp': datetime.datetime.utcnow().isoformat(),
    }

    try:
        # Save to DynamoDB
        store.save_status(result_item)

        # Save to S3 (Parquet)
        store.save_parquet_to_s3(result_item, invoice_id)

        # Notify Slack
        notify.send_slack_notification(
            f"Invoice {invoice_id} | {country} | {status} | {result_item['reason']}"
        )

    except Exception as e:
        logger.error(f"Storage failed: {e}")
        raise

    return {'statusCode': 200, 'body': json.dumps('Validation complete')}
