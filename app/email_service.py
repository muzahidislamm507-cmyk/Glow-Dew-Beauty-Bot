"""Emails each support request to the store's support inbox through the Brevo API (HTTPS)."""
from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request

logger = logging.getLogger("uvicorn.error")


def send_handoff_email(record: dict) -> bool:
    api_key = os.getenv("BREVO_API_KEY", "").strip()
    support = os.getenv("SUPPORT_EMAIL", "").strip()
    sender = os.getenv("SENDER_EMAIL", "").strip()
    if not (api_key and support and sender):
        logger.warning("Support email not sent: set BREVO_API_KEY, SUPPORT_EMAIL and SENDER_EMAIL.")
        return False

    payload = {
        "sender": {"name": "Glow & Dew Chatbot", "email": sender},
        "to": [{"email": support}],
        "replyTo": {"email": record["email"]},
        "subject": "New customer support request",
        "textContent": (
            f"Customer email: {record['email']}\n"
            f"Order ID: {record.get('order_id') or 'Not given'}\n"
            f"Time (UTC): {record['timestamp']}\n\n"
            f"Problem:\n{record['reason']}"
        ),
    }
    request = urllib.request.Request(
        "https://api.brevo.com/v3/smtp/email",
        data=json.dumps(payload).encode("utf-8"),
        headers={"api-key": api_key, "Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=15):
            return True
    except urllib.error.HTTPError as exc:
        logger.error("Support email failed: %s %s", exc.code, exc.read()[:300])
    except Exception:
        logger.exception("Support email failed")
    return False
