"""ILR invitations are sent only after an explicit preview and confirmation."""
import json
from html import escape
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def ready(config):
    return bool(config.get('MAIL_ILR_ENABLED') and config.get('RESEND_API_KEY')
                and config.get('MAIL_FROM') and config.get('PUBLIC_BASE_URL'))


def invitation_text(review, participant):
    return (f"Hello {participant['name']},\n\nYou have been invited to contribute to an Incident Learning Review: "
            f"{review['title']} ({review['reference']}).\n\n"
            "Please share your experience using your individual questionnaire link below. "
            "You can save a draft and return before submitting. Your submitted answers are visible only "
            "to the review creator and selected facilitators. Other participants cannot see your answers.\n\n"
            "The aim is to understand what happened and identify practical improvements. "
            "Please keep this personal link private.")


def send(config, review, participant, link):
    if not ready(config):
        return {'status': 'disabled'}
    text = invitation_text(review, participant)
    body = {'from': config['MAIL_FROM'], 'to': [participant['email']],
            'subject': 'Incident Learning Review · ' + review['reference'] + ' · ' + review['title'],
            'text': text + '\n\nComplete your questionnaire:\n' + link,
            'html': '<h1>Incident Learning Review</h1>' + ''.join('<p>'+escape(p)+'</p>' for p in text.split('\n\n')) +
                    '<p><a href="'+escape(link, quote=True)+'">Complete your questionnaire</a></p>'}
    req = Request('https://api.resend.com/emails', data=json.dumps(body).encode(), method='POST', headers={
        'Authorization': 'Bearer '+config['RESEND_API_KEY'], 'Content-Type': 'application/json',
        'Idempotency-Key': 'ec-ilr/'+review['_id']+'/'+participant['id'], 'User-Agent': 'East-Coast-Planning/1.0'})
    try:
        with urlopen(req, timeout=5) as response:
            result = json.loads(response.read(65536))
        if isinstance(result, dict) and isinstance(result.get('id'), str) and result['id']:
            return {'status': 'accepted', 'provider_id': result['id']}
    except HTTPError as exc:
        return {'status': 'unconfirmed', 'http_status': exc.code}
    except (TimeoutError, URLError, OSError, ValueError):
        pass
    return {'status': 'unconfirmed'}  # Never automatically retry an ambiguous send.
