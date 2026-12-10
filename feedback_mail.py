"""Opt-in feedback acknowledgements, allocation updates and staff responses."""
import json
from datetime import date
from html import escape
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def ready(config):
    return bool(config.get('MAIL_FEEDBACK_ENABLED') and config.get('RESEND_API_KEY')
                and config.get('MAIL_FROM') and config.get('FEEDBACK_BASE_URL'))


def opted_in(case):
    return case.get('response_requested') is True and bool(case.get('email'))


def deliver(config, case, subject, text, link, key, attachments=None):
    if not opted_in(case):
        return {'status': 'not_requested'}
    if not ready(config):
        return {'status': 'disabled'}
    body = {'from': config['MAIL_FROM'], 'to': [case['email']], 'subject': subject,
            'text': text + '\n\nView feedback or provide further details:\n' + link +
                    '\n\nPlease use the feedback page to provide further details.',
            'html': '<h1>East Coast performance feedback</h1>' +
                    ''.join('<p>'+escape(p).replace('\n','<br>')+'</p>' for p in text.split('\n\n')) +
                    '<p><a href="'+escape(link,quote=True)+'">View feedback or provide further details</a></p>' +
                    '<p>Please use the feedback page to provide further details.</p>'}
    if attachments:
        body['attachments'] = attachments
    req = Request('https://api.resend.com/emails', data=json.dumps(body).encode(), method='POST',
                  headers={'Authorization': 'Bearer ' + config['RESEND_API_KEY'],
                           'Content-Type': 'application/json', 'Idempotency-Key': 'ec-feedback/' + key,
                           'User-Agent': 'East-Coast-Planning/1.0'})
    try:
        with urlopen(req, timeout=5) as response:
            result = json.loads(response.read(65536))
        if isinstance(result, dict) and isinstance(result.get('id'), str) and result['id']:
            return {'status': 'accepted', 'provider_id': result['id']}
    except HTTPError as exc:
        return {'status':'unconfirmed','http_status':exc.code,'failure_reason':'http_error'}
    except TimeoutError:
        return {'status':'unconfirmed','failure_reason':'timeout'}
    except (URLError, OSError):
        return {'status':'unconfirmed','failure_reason':'connection_error'}
    except ValueError:
        pass
    # An ambiguous outcome must not be retried automatically: the provider may
    # already have accepted the message. Never store provider error bodies.
    return {'status': 'unconfirmed'}


def send_notification(config, case, notification, link):
    due = date.fromisoformat(notification['due_date']).strftime('%d %B %Y')
    if notification['kind'] == 'acknowledgement':
        subject = f"Feedback received · {case['reference']}"
        text = (f"Thank you for your feedback. Your reference is {case['reference']}.\n\n"
                f"We aim to respond within seven calendar days, by {due}. "
                "We will email you when a feedback owner is allocated.")
    else:
        subject = f"Feedback owner allocated · {case['reference']}"
        text = (f"Your feedback ({case['reference']}) has been allocated to "
                f"{notification['owner_name']} for review.\n\n"
                f"The response target remains {due}, seven calendar days from submission. "
                "A review action is being tracked in the Performance Planning Portal.")
    return deliver(config, case, subject, text, link, notification['id'])


def send_reply(config, case, message, link, attachments=None):
    return deliver(config, case, f"Response to your feedback · {case['reference']}",
                   message['body'], link, message['_id'], attachments=attachments)
