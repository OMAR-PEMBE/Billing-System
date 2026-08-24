import logging
import json
from urllib.request import Request, urlopen

from django.conf import settings

logger = logging.getLogger(__name__)


class ConsoleSMSBackend:
    def send(self, recipient, message):
        logger.info("SMS to %s: %s", recipient, message)


class WebhookSMSBackend:
    """POST a provider-neutral JSON payload to an SMS gateway or adapter."""

    def send(self, recipient, message):
        if not settings.SMS_WEBHOOK_URL:
            raise RuntimeError("SMS_WEBHOOK_URL is not configured.")
        body = json.dumps({"to": recipient, "message": message, "sender": settings.SMS_SENDER_ID}).encode()
        headers = {"Content-Type": "application/json"}
        if settings.SMS_API_TOKEN:
            headers["Authorization"] = f"Bearer {settings.SMS_API_TOKEN}"
        request = Request(settings.SMS_WEBHOOK_URL, data=body, headers=headers, method="POST")
        with urlopen(request, timeout=settings.SMS_TIMEOUT_SECONDS) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"SMS gateway returned HTTP {response.status}.")
