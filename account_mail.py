"""Send approved account links without persisting their plaintext tokens."""

import hashlib
import json
from html import escape
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def send_account_link(config, recipient, link, *, reset=False):
    if not (
        config.get("MAIL_ACCOUNTS_ENABLED")
        and config.get("RESEND_API_KEY")
        and config.get("MAIL_FROM")
    ):
        return {"status": "disabled"}

    subject = "Reset your Portal password" if reset else "Your Performance Planning Portal account"
    message = (
        "An administrator has approved your password reset."
        if reset
        else "Your request to join the Performance Planning Portal has been approved."
    )
    text = (
        f"{message}\n\nUse this one-time link within 24 hours to set your password:\n\n"
        f"{link}\n\nKeep this link private. If you did not request access or a password reset, "
        "contact your planning administrator."
    )
    body = {
        "from": config["MAIL_FROM"],
        "to": [recipient],
        "subject": subject,
        "text": text,
        "html": (
            f"<h1>Performance Planning Portal</h1><p>{escape(message)}</p>"
            f'<p><a href="{escape(link, quote=True)}">Set your password</a></p>'
            "<p>This private, one-time link expires in 24 hours.</p>"
            "<p>If you did not request access or a password reset, contact your planning administrator.</p>"
        ),
    }
    request = Request(
        "https://api.resend.com/emails",
        data=json.dumps(body).encode(),
        method="POST",
        headers={
            "Authorization": "Bearer " + config["RESEND_API_KEY"],
            "Content-Type": "application/json",
            "Idempotency-Key": "ec-account/" + hashlib.sha256(link.encode()).hexdigest(),
            "User-Agent": "East-Coast-Planning/1.0",
        },
    )
    try:
        with urlopen(request, timeout=5) as response:
            result = json.loads(response.read(65_536))
        provider_id = result.get("id") if isinstance(result, dict) else None
        if not isinstance(provider_id, str) or not provider_id.strip():
            return {"status": "unconfirmed"}
        # Acceptance by the provider is not confirmation of inbox delivery.
        return {"status": "accepted", "provider_id": provider_id}
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        # Preserve manual sharing; never log or store the token, API key or provider error body.
        return {"status": "unconfirmed"}
