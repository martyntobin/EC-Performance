"""Email-address ownership, verified-account linking and a durable notification outbox."""
import json
import uuid
from datetime import datetime, timedelta, timezone
from email.utils import parseaddr
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from bson import ObjectId
from email_validator import validate_email, EmailNotValidError
from pymongo import ReturnDocument

ROLES = ('owner', 'accountable', 'responsible', 'lead')


def now():
    return datetime.now(timezone.utc)


def normalise_email(value):
    if any(c in value for c in '\r\n'):
        raise ValueError('Enter one valid email address.')
    _, address = parseaddr(value.strip())
    try:
        return validate_email(address, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        raise ValueError('Select a person or enter their full email address.')


class Assignments:
    def __init__(self, db, config):
        self.db, self.config = db, config
        for role in ROLES:
            db.planning_records.create_index(role + '_email')
        db.assignment_mail.create_index([('status', 1), ('next_attempt', 1)])

    def ready(self):
        return bool(self.config.get('MAIL_ASSIGNMENTS_ENABLED') and self.config.get('RESEND_API_KEY') and self.config.get('MAIL_FROM') and self.config.get('PUBLIC_BASE_URL'))

    def resolve(self, form, key):
        role = key.removesuffix('_id')
        contact = role + '_contact'
        if contact in form:
            raw = form.get(contact, '').strip()
            if not raw:
                return {key: '', role + '_email': ''}
            address = normalise_email(raw)
            person = self.db.users.find_one({'email': address, 'status': 'active'})
            return {key: str(person['_id']) if person else '', role + '_email': address}
        # Backward-compatible server API; forged IDs never become email recipients.
        uid = form.get(key, '')
        if not uid:
            return {key: '', role + '_email': ''}
        person = self.db.users.find_one({'_id': ObjectId(uid), 'status': 'active'}) if ObjectId.is_valid(uid) else None
        if not person:
            raise ValueError('Select an active person or enter their email address.')
        return {key: uid, role + '_email': person['email']}

    def events(self, value, old, actor):
        events = []
        for role in ROLES:
            address = value.get(role + '_email')
            previous = (old or {}).get(role + '_email')
            if not previous and (old or {}).get(role + '_id'):
                uid = old[role + '_id']
                person = self.db.users.find_one({'_id': ObjectId(uid)}, {'email':1}) if ObjectId.is_valid(uid) else None
                previous = person.get('email') if person else None
            if address and address != previous:
                events.append({'id': uuid.uuid4().hex, 'email': address, 'role': role, 'at': now(), 'by': str(actor['_id'])})
        return events

    def claim(self, person):
        # Registration alone is never enough: approval AND activation set status active.
        if person.get('status') != 'active':
            return
        address, uid = person['email'], str(person['_id'])
        for role in ROLES:
            key = role + '_id'
            self.db.planning_records.update_many({role + '_email': address, key: {'$in': ['', None]}, 'archived': False}, {
                '$set': {key: uid, 'updated': now()}, '$inc': {'revision': 1},
                '$push': {'history': {'at': now(), 'by': 'system', 'name': 'System',
                    'action': 'Email assignment linked to activated account', 'before': {key: ''},
                    'after': {key: uid, role + '_email': address}, 'message': 'Linked after account approval and activation.'}}})

    def queue_record(self, rid, send=True):
        record = self.db.planning_records.find_one({'_id': rid})
        if not record:
            return
        for event in record.get('assignment_events', []):
            key = event['id']
            self.db.assignment_mail.update_one({'_id': key}, {'$setOnInsert': {
                'record_id': rid, 'kind': record['kind'], 'email': event['email'], 'role': event['role'],
                'status': 'pending', 'created': event['at'], 'attempts': 0, 'next_attempt': now()}}, upsert=True)
        # Handles activation racing the assignment save, using verified active accounts only.
        for role in ROLES:
            address = record.get(role + '_email')
            if address and not record.get(role + '_id'):
                person = self.db.users.find_one({'email': address, 'status': 'active'})
                if person:
                    self.claim(person)
        if not send:
            return
        for doc in self.db.assignment_mail.find({'record_id': rid, 'status': {'$in': ['pending', 'blocked', 'failed']}, 'next_attempt': {'$lte': now()}}).limit(3):
            self.send(doc['_id'])

    def send(self, mid):
        box = self.db.assignment_mail
        if not self.ready():
            box.update_one({'_id': mid, 'status': {'$in': ['pending','blocked','failed']}}, {'$set': {'status': 'blocked', 'error': 'Email sender is not configured.'}})
            return
        doc = box.find_one_and_update({'_id': mid, 'status': {'$in': ['pending','blocked','failed']}, 'next_attempt': {'$lte': now()}},
            {'$set': {'status': 'sending', 'started': now()}, '$inc': {'attempts': 1}}, return_document=ReturnDocument.AFTER)
        if not doc:
            return
        record = self.db.planning_records.find_one({'_id': doc['record_id'], 'archived': False})
        if not record or record.get(doc['role'] + '_email') != doc['email']:
            box.update_one({'_id': mid}, {'$set': {'status': 'cancelled', 'error': 'Assignment is no longer current.'}})
            return
        # Keep the same provider payload on retries (Resend idempotency window is 24h).
        body = doc.get('payload')
        if not body:
            active = self.db.users.find_one({'email': doc['email'], 'status': 'active'}, {'_id': 1})
            origin = self.config['PUBLIC_BASE_URL'].rstrip('/')
            if active:
                message = f"A {record['kind']} has been assigned to your email address in the East Coast Performance Planning System.\n\nSign in to view it: {origin}/planning/record/{record['_id']}"
            else:
                message = f"A {record['kind']} has been assigned to {doc['email']} in the East Coast Performance Planning System.\n\nYou do not yet have an activated account. Request access using this exact email address: {origin}/register\n\nAfter an administrator approves your request and you activate your account, your plans, milestones, actions and risks assigned to this address will link automatically."
            message += '\n\nIf this assignment was unexpected, contact the East Coast planning administrator.'
            body = {'from': self.config['MAIL_FROM'], 'to': [doc['email']],
                    'subject': f"East Coast planning: a {record['kind']} has been assigned to you", 'text': message}
            box.update_one({'_id': mid}, {'$set': {'payload': body, 'first_attempt': now()}})
        elif doc.get('first_attempt') and now() - doc['first_attempt'] >= timedelta(hours=23):
            box.update_one({'_id': mid}, {'$set': {'status': 'uncertain', 'error': 'Retry window expired. Check Resend delivery history before sending again.'}})
            return
        req = Request('https://api.resend.com/emails', data=json.dumps(body).encode(), method='POST',
            headers={'Authorization': 'Bearer ' + self.config['RESEND_API_KEY'], 'Content-Type': 'application/json',
                     'Idempotency-Key': 'ec-assignment/' + mid, 'User-Agent': 'East-Coast-Planning/1.0'})
        try:
            with urlopen(req, timeout=5) as response:
                result = json.loads(response.read())
            if not result.get('id'):
                raise ValueError('No provider ID')
            box.update_one({'_id': mid}, {'$set': {'status': 'accepted', 'provider_id': result['id'], 'accepted_at': now(), 'error': ''}})
        except (HTTPError, URLError, TimeoutError, OSError, ValueError):
            # Never persist provider responses, which may include credentials or private data.
            box.update_one({'_id': mid}, {'$set': {'status': 'failed', 'next_attempt': now() + timedelta(minutes=2), 'error': 'Provider did not confirm sending. Safe retry available within the provider retry window.'}})

    def process_pending(self, limit=3):
        # Assignment events live in the same document write as the assignment itself.
        for record in self.db.planning_records.find({'assignment_events.0': {'$exists': True}}, {'_id': 1}):
            self.queue_record(record['_id'], send=False)
        self.db.assignment_mail.update_many({'status': 'sending', 'started': {'$lt': now() - timedelta(minutes=2)}},
            {'$set': {'status': 'failed', 'next_attempt': now(), 'error': 'Interrupted send; retry using the original idempotency key.'}})
        for doc in self.db.assignment_mail.find({'status': {'$in':['pending','blocked','failed']}, 'next_attempt': {'$lte': now()}}).limit(limit):
            self.send(doc['_id'])
