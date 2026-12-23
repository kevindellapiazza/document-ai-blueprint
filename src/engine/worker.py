"""
Document AI Blueprint - extraction worker (Lambda entry point).

Orchestrates a hybrid extraction-validation pipeline for one uploaded document:
1. Vision Layer: Amazon Textract for raw OCR.
2. Reasoning Layer: Claude Haiku 4.5 on Amazon Bedrock (few-shot) for field extraction.
3. Guardrail Layer: Deterministic math & regex validation.
4. Storage: DynamoDB, Parquet on S3, optional Slack message.
"""

import datetime
import json
import logging
import os

from engine import notify, store
from engine.config import get_settings
from engine.extract import textract_claude
from engine.ingestion import MAX_FILE_SIZE_BYTES, is_valid_pdf
from engine.validate.reference import load_allowed_rates
from engine.validate.rules import check_invoice

# === Logging ===
logger = logging.getLogger()
logger.setLevel(logging.INFO)


def lambda_handler(event, context):
    # Fail fast on a missing setting, before any AWS call or write.
    get_settings()

    bucket = event['Records'][0]['s3']['bucket']['name']
    key = event['Records'][0]['s3']['object']['key']
    invoice_id = os.path.basename(key).replace('.pdf', '')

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

    # 1. Textract (OCR Only)
    try:
        full_text = textract_claude.ocr_text(bucket, key)
        logger.info("Text extraction complete.")
    except Exception as e:
        logger.error(f"Textract failed: {e}")
        raise e

    # 2. AI Extraction (Bedrock)
    logger.info("🤖 Invoking Bedrock AI...")
    extracted = textract_claude.extract_fields(full_text)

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
        if country and country.upper() == 'CHE':
            country = 'CH'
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

    # 3. Validation Logic (Deterministic Guardrails)
    allowed_rates = load_allowed_rates()

    if status != "FAIL":
        reasons = check_invoice(
            vid, country, vat_rate, vat_amount, net_total, total_gross, allowed_rates
        )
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
