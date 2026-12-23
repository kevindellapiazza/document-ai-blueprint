"""Optional Slack notification. Errors are logged, never raised."""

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


def send_slack_notification(msg):
    """Dispatches real-time alerts to Slack channel."""
    try:
        hook = get_slack_webhook()
        if hook:
            HTTP_POOL.request(
                "POST", hook,
                body=json.dumps({"text": msg}).encode(),
                headers={"Content-Type": "application/json"}
            )
    except Exception as e:
        logger.error(f"Error sending Slack notification: {e}")
