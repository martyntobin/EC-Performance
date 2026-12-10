"""Explicit staff-triggered feedback notifications. Never called on submission."""
import json
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def ready(config):
    return bool(config.get('MAIL_FEEDBACK_ENABLED') and config.get('RESEND_API_KEY')
                and config.get('MAIL_FROM') and config.get('FEEDBACK_BASE_URL'))


def send_reply(config, case, message, link):
    if not ready(config):
        return {'status': 'disabled'}
    # Notification contains no case content; the private link opens the conversation.
    body = {'from': config['MAIL_FROM'], 'to': [case['email']],
            'subject': f"Response to your feedback · {case['reference']}",
            'text': f"The performance team has responded to your feedback ({case['reference']}).\n\n"
                    f"Read the response and add further details using your private link:\n{link}\n\n"
                    "Keep this link private. Please reply through the link, not to this email."}
    req = Request('https://api.resend.com/emails', data=json.dumps(body).encode(), method='POST',
                  headers={'Authorization': 'Bearer ' + config['RESEND_API_KEY'],
                           'Content-Type': 'application/json',
                           'Idempotency-Key': 'ec-feedback/' + message['_id']})
    try:
        with urlopen(req, timeout=5) as response:
            result = json.loads(response.read(65536))
        if isinstance(result, dict) and isinstance(result.get('id'), str) and result['id']:
            return {'status': 'accepted', 'provider_id': result['id']}
    except (HTTPError, URLError, TimeoutError, OSError, ValueError):
        pass
    return {'status': 'unconfirmed'}
