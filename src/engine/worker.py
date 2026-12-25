"""
Document AI Blueprint - extraction worker (Lambda entry point).

Triggered by SQS (one S3 upload notification per message). Runs the pipeline
for each uploaded document, driven by the configured pack (PACK, loaded from
PACKS_DIR):
1. Input checks, before any paid call: object key (raw/<batch_id>/<file>.pdf or
   raw/<file>.pdf), file size, place among the first documents of the batch,
   PDF signature and page count. Then a claim in the status table, so the same
   file in the same batch runs once (see engine.idempotency).
2. Extraction: the pack's extractor returns the fields through the LLM gateway;
   the answer is validated against the pack's schema.json and carries evidence
   (page and short quote) for every field.
3. Checks: the pack's named rules, in the order of pack.yaml, one result each.
4. Decision: approved, review or rejected, with the pack's criteria, and one
   reason code from a fixed list (see engine.decision).
5. Cost: model tokens, Textract pages and Lambda time, priced with
   src/config/pricing.yaml.
6. Storage: DynamoDB (with an expiry time, see DOCUMENT_RETENTION_DAYS),
   Parquet on S3 without text from the document, optional Slack message.

The record is the same for every pack (see engine.record): the extracted fields
are stored as JSON, plus the summary columns the pack declares.
"""

import datetime
import json
import logging
import os
import re
import time
import urllib.parse
from dataclasses import asdict, dataclass
from functools import cache

from engine import idempotency, ingestion, notify, record, store
from engine.config import config_dir, get_settings
from engine.costs import document_cost, load_pricing
from engine.decision import APPROVED, decide
from engine.extract.base import ExtractionError, SourceDocument, preprocess
from engine.extract.registry import get_extractor
from engine.llm_gateway import LlmGateway, Usage
from engine.packs import load_pack
from engine.schema_model import FieldValidationError

# === Logging ===
logger = logging.getLogger()
logger.setLevel(logging.INFO)

UPLOAD_PREFIX = "raw/"
# Batch of a file uploaded straight into raw/, outside a batch folder.
SINGLE_BATCH = "single"
BATCH_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")


@dataclass(frozen=True)
class Extraction:
    """What one extraction produced, and what it used (for the cost)."""

    fields: dict | None  # None when the extraction failed
    evidence: dict
    text: str
    model_id: str | None = None
    usage: Usage | None = None  # None when the model did not answer
    textract_pages: int = 0


@cache
def _pipeline():
    """The configured pack, its extractor and the prices, loaded once per Lambda
    container. A model without a price fails here, not on every document."""
    pack = load_pack(get_settings().pack)
    gateway = LlmGateway.from_config(config_dir())
    model = gateway.model(pack.model_alias)  # unknown alias: fail now
    pricing = load_pricing(config_dir() / "pricing.yaml")
    pricing.check_model(model.model_id)
    return pack, get_extractor(pack.extractor, gateway), pricing


def document_location(key):
    """(batch_id, document_id) for an object key, or None when the key is not
    raw/<file>.pdf or raw/<batch_id>/<file>.pdf with a valid batch ID.

    document_id is "<batch_id>/<file name without .pdf>": the same file uploaded
    in another batch is a new document."""
    if not key.startswith(UPLOAD_PREFIX):
        return None
    parts = key[len(UPLOAD_PREFIX):].split("/")
    if len(parts) == 1:
        batch_id, file_name = SINGLE_BATCH, parts[0]
    elif len(parts) == 2:
        batch_id, file_name = parts
    else:
        return None
    name = re.sub(r"\.pdf$", "", file_name, flags=re.IGNORECASE)
    if not name or not BATCH_ID_PATTERN.match(batch_id):
        return None
    return batch_id, f"{batch_id}/{name}"


def lambda_handler(event, context):
    """SQS event: each message carries one S3 notification. Returns the IDs of
    the messages that failed (partial batch response), so SQS delivers only those
    again; after 3 receives a message moves to the dead-letter queue."""
    # Fail fast on a missing setting, a broken pack, a bad model config or a
    # missing price, before any AWS call or write.
    get_settings()
    _pipeline()
    failures = []
    for message in event.get("Records", []):
        try:
            _process_message(message, context)
        except Exception:
            logger.exception(f"Message {message.get('messageId')} failed; SQS will retry it")
            failures.append({"itemIdentifier": message["messageId"]})
    return {"batchItemFailures": failures}


def _process_message(message, context):
    body = json.loads(message["body"])
    if body.get("Event") == "s3:TestEvent":
        logger.info("Skipped the S3 test event sent when the notification was set up")
        return
    for s3_record in body.get("Records", []):
        process_object(s3_record["s3"], context)


def process_object(s3_record, context):
    """Run the pipeline for one uploaded object. Raises on errors worth a retry."""
    started = time.monotonic()
    pack, extractor, pricing = _pipeline()
    bucket = s3_record['bucket']['name']
    # Keys arrive URL-encoded in S3 events (a space is "+").
    key = urllib.parse.unquote_plus(s3_record['object']['key'])
    checked = _checked_document(bucket, key, s3_record['object']['size'], extractor)
    if checked is None:
        return
    batch_id, doc_id, data = checked

    content_hash = idempotency.content_hash(data)
    expires_at = int(time.time()) + get_settings().document_retention_days * 86400
    claim_item = {"document_id": doc_id, "batch_id": batch_id, "source_key": key,
                  "content_hash": content_hash, "expires_at": expires_at}
    if not store.claim(claim_item, int(time.time())):
        logger.info(f"Skipped {doc_id}: this file is already processed or in progress")
        return

    logger.info(f"Processing {doc_id} from s3://{bucket}/{key}")
    doc = SourceDocument(bucket=bucket, key=key, original=data)
    item, outcome, cost = _run_pipeline(pack, extractor, pricing, doc, context, started)
    item.update(claim_item)
    _store_and_notify(item, outcome, cost, pack)


def _checked_document(bucket, key, size, extractor):
    """(batch_id, document_id, file bytes) when the object passes every check
    done before a paid call, else None (skipped with a warning)."""
    settings = get_settings()
    location = document_location(key)
    if location is None:
        return _skip(bucket, key, "expected raw/<file>.pdf or raw/<batch_id>/<file>.pdf "
                     "(batch ID: letters, digits, - and _, max 64)")
    batch_id, doc_id = location
    if size > settings.max_file_size_mb * 1024 * 1024:
        return _skip(bucket, key, f"file larger than {settings.max_file_size_mb} MB")
    folder = key.rsplit("/", 1)[0] + "/"
    if not ingestion.within_batch_limit(bucket, folder, key,
                                        settings.max_documents_per_batch):
        return _skip(bucket, key, "not among the first "
                     f"{settings.max_documents_per_batch} documents of its batch")
    data = ingestion.read_document(bucket, key)
    pages = ingestion.pdf_pages(data)
    if pages is None:
        return _skip(bucket, key, "not a valid PDF (or encrypted)")
    max_pages = min(settings.max_pages, extractor.max_pages or settings.max_pages)
    if pages > max_pages:
        return _skip(bucket, key, f"{pages} pages, more than {max_pages}")
    return batch_id, doc_id, data


def _skip(bucket, key, reason):
    logger.warning(f"Skipped s3://{bucket}/{key}: {reason}")
    return None


def _run_pipeline(pack, extractor, pricing, doc, context, started):
    """Extraction, checks, decision and cost. Returns (record, decision, cost)."""
    # 1-2. Extraction. Errors while reading the document (S3, OCR) and transient
    # AWS errors are raised; a failed model step or an answer that does not match
    # the pack schema is a failed extraction (fields None), which goes to review.
    ex = _extract(pack, extractor, preprocess(doc, pack.preprocessing))

    # 3. Checks: the pack's rules, in order. Rule names and outcomes only in the
    # logs: no document values.
    results = pack.run_rules(ex.fields) if ex.fields is not None else []
    if results:
        logger.info("Checks: " + ", ".join(f"{r.rule}={r.outcome}" for r in results))
    outcome = decide(pack.decision_policy, ex.fields, ex.evidence, results)
    logger.info(f"Decision: {outcome.outcome} ({outcome.reason_code or 'no reason'}). "
                f"Reasons: {list(outcome.reasons)}")

    # 4. Cost of this document: handler time up to here (start-up and storage
    # calls excluded).
    cost = document_cost(
        pricing,
        model_id=ex.model_id,
        usage=ex.usage,
        textract_pages=ex.textract_pages,
        lambda_ms=int((time.monotonic() - started) * 1000),
        lambda_memory_mb=_memory_mb(context),
    )
    logger.info(f"Cost: {cost.cost_eur} EUR")

    item = {
        "pack": pack.name,
        "record_version": record.RECORD_VERSION,
        "decision": outcome.outcome,
        **_decision_columns(outcome),
        "reason_code": outcome.reason_code,
        **_summary_columns(pack, ex.fields),
        "fields": json.dumps(ex.fields, ensure_ascii=False) if ex.fields is not None else None,
        "checks": json.dumps([asdict(r) for r in results], ensure_ascii=False),
        "cost_eur": cost.cost_eur,
        "usage": json.dumps(cost.usage),
        "timestamp": datetime.datetime.utcnow().isoformat(),
        "ocr_text": ex.text[:3000],  # Truncate for DynamoDB limits
        "evidence": json.dumps(_page_and_quote(ex.evidence), ensure_ascii=False),
    }
    return item, outcome, cost


def _store_and_notify(item, outcome, cost, pack):
    """DynamoDB (over the claim), Parquet and Slack. Errors are raised."""
    doc_id, batch_id = item["document_id"], item["batch_id"]
    try:
        if not store.save_status(item):
            logger.warning(f"Result for {doc_id} dropped: a newer version of the file "
                           "has claimed the document")
            return
        store.save_parquet_to_s3(item, doc_id, pack.summary_columns)
        notify.send_slack_notification(notify.decision_message(
            doc_id, batch_id, outcome.outcome, outcome.reasons, cost.cost_eur
        ))
    except Exception as e:
        logger.error(f"Storage failed: {e}")
        raise


def _memory_mb(context) -> int:
    """Memory of this Lambda, for the compute cost (0 when unknown, as in tests)."""
    memory = getattr(context, "memory_limit_in_mb", None) or os.environ.get(
        "AWS_LAMBDA_FUNCTION_MEMORY_SIZE"
    )
    try:
        return int(memory or 0)
    except ValueError:
        return 0


def _extract(pack, extractor, doc) -> Extraction:
    try:
        result = extractor.extract(doc, pack.task)
    except ExtractionError as e:
        logger.error(f"AI Extraction Failed: {e}")
        return Extraction(None, {}, e.text or "", e.model_id, e.usage, e.textract_pages)
    used = dict(model_id=result.llm.model_id, usage=result.llm.usage,
                textract_pages=result.textract_pages)
    try:
        fields, evidence = pack.read_answer(result.fields)
    except FieldValidationError as e:
        logger.error(f"AI Extraction Failed: {e}")
        return Extraction(None, {}, result.text or "", **used)
    with_page = sum(1 for e in evidence.values() if e["page"] is not None)
    logger.info(f"Evidence: page found for {with_page} of {len(evidence)} fields")
    return Extraction(fields, evidence, result.text or "", **used)


def _summary_columns(pack, fields):
    """The pack's summary columns; None (left out of DynamoDB) when missing."""
    return {name: (fields or {}).get(name) for name, _ in pack.summary_columns}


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
