"""Process each document once, with a claim in the status table.

Before any paid call the worker writes a claim for the document: its
document_id, the SHA-256 of the file and state "processing", with a conditional
write. The claim succeeds when:
- there is no record for the document yet, or
- the stored record is for another version of the file (different hash), or
- a claim in "processing" is older than STALE_AFTER_SECONDS (the Lambda that
  made it stopped: timeout or crash), so the retry can take it over.
Otherwise the document is skipped: an SQS redelivery or a double upload of the
same file in the same batch runs once. The same file in a new batch has a new
document_id, so it runs again.

The final record replaces the claim (state "done") only if the hash still
matches, so an older version never overwrites a newer one.
"""

import hashlib

from botocore.exceptions import ClientError

PROCESSING = "processing"
DONE = "done"
# Lambda timeout (240 s) plus a margin.
STALE_AFTER_SECONDS = 300

CLAIM_CONDITION = (
    "attribute_not_exists(document_id)"
    " OR attribute_not_exists(content_hash)"
    " OR content_hash <> :hash"
    " OR (#state = :processing AND claimed_at < :stale_before)"
)
FINAL_CONDITION = "content_hash = :hash"


def content_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def claim(table, item: dict, now: int) -> bool:
    """Write the claim item (document_id, content_hash, batch_id, source_key,
    expires_at). True when this invocation owns the document."""
    claim_item = {**item, "state": PROCESSING, "claimed_at": now}
    return _conditional_put(
        table,
        claim_item,
        CLAIM_CONDITION,
        names={"#state": "state"},
        values={
            ":hash": item["content_hash"],
            ":processing": PROCESSING,
            ":stale_before": now - STALE_AFTER_SECONDS,
        },
    )


def save_final(table, item: dict) -> bool:
    """Replace the claim with the final record. False when a newer version of the
    file has claimed the document meanwhile (this result is dropped)."""
    return _conditional_put(
        table, {**item, "state": DONE}, FINAL_CONDITION,
        values={":hash": item["content_hash"]},
    )


def _conditional_put(table, item, condition, names=None, values=None) -> bool:
    kwargs = {"Item": item, "ConditionExpression": condition,
              "ExpressionAttributeValues": values}
    if names:
        kwargs["ExpressionAttributeNames"] = names
    try:
        table.put_item(**kwargs)
        return True
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise
