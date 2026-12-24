"""Optional Slack notification. Errors are logged, never raised.

One message per document, different for each decision. Messages carry the
document ID, batch, decision and reasons (a reason may contain an extracted
value, such as a VAT rate); never evidence quotes or text from the document."""

import json
import logging

import urllib3

from engine import aws
from engine.config import get_settings

logger = logging.getLogger(__name__)

CACHED_SLACK_WEBHOOK_URL = None
HTTP_POOL = urllib3.PoolManager()


def get_slack_webhook():
    """
    Fetches the Slack webhook URL from an SSM Parameter Store SecureString.
    Returns None when Slack is not configured. The value is cached per container.
    """
    global CACHED_SLACK_WEBHOOK_URL
    parameter_name = get_settings().slack_parameter_name
    if not parameter_name:
        return None
    if CACHED_SLACK_WEBHOOK_URL:
        return CACHED_SLACK_WEBHOOK_URL

    try:
        response = aws.ssm().get_parameter(Name=parameter_name, WithDecryption=True)
        CACHED_SLACK_WEBHOOK_URL = response['Parameter']['Value']
        return CACHED_SLACK_WEBHOOK_URL
    except Exception as e:
        logger.error(f"Error retrieving Slack webhook parameter: {e}")
        return None


def decision_message(document_id, batch_id, decision, reasons, cost_eur):
    """The Slack text for one document."""
    where = f"{document_id} (batch {batch_id})"
    if decision == "approved":
        return f"Approved: {where} · cost {cost_eur:.5f} EUR"
    joined = "; ".join(reasons) or "no reason recorded"
    if decision == "rejected":
        return f"Rejected: {where} · failed checks: {joined}"
    return f"To check: {where} · {joined}"


def send_slack_notification(msg):
    """Post a message to the Slack webhook, when Slack is configured."""
    try:
        hook = get_slack_webhook()
        if hook:
            response = HTTP_POOL.request(
                "POST", hook,
                body=json.dumps({"text": msg}).encode(),
                headers={"Content-Type": "application/json"}
            )
            if response.status >= 300:
                logger.error(f"Slack notification rejected: HTTP {response.status}")
    except Exception as e:
        logger.error(f"Error sending Slack notification: {e}")
