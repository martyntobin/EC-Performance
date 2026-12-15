"""Shared meeting records with forum-scoped management and shared deliverables."""
import hashlib
import io
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from bson import ObjectId
from flask import Blueprint, abort, flash, g, redirect, request, url_for, send_file
from itsdangerous import BadSignature, URLSafeTimedSerializer
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from scoring import is_closed
from assignments import normalise_email

UK = ZoneInfo('Europe/London')
STATUSES = ('Scheduled', 'Held', 'Confirmed', 'Cancelled')


def now():
    return datetime.now(timezone.utc)


def can_manage(user=None):
    """Historical name for access to Meetings; all approved portal users can view."""
    user = user if user is not None else getattr(g, 'user', None)
    return bool(user and user.get('status') == 'active' and user.get('role') in ('admin', 'member', 'viewer'))


def text(form, key, label, maximum=5000, required=False):
    value = form.get(key, '').strip()
    if (required and not value) or len(value) > maximum:
        raise ValueError(f'{label} must be {"between 1 and " if required else "no more than "}{maximum:,} characters.')
    return value


def lines(value, label, maximum=80, width=200):
    result = list(dict.fromkeys(part.strip() for part in value.splitlines() if part.strip()))
    if len(result) > maximum or any(len(part) > width for part in result):
        raise ValueError(f'{label}: use up to {maximum} lines, with no more than {width} characters each.')
    return result


def leadership(form, assignments, users, old=None):
    result = {}
    for role in ('chair', 'deputy'):
        if old and not any(key in form for key in (role + '_contact', role + '_id')):
            result.update({role + suffix: old.get(role + suffix, '') for suffix in ('_id', '_email', '_name')})
            continue
        fields = assignments.resolve(form, role + '_id')
        person = users.find_one({'email': fields[role + '_email']}, {'name': 1}) if fields[role + '_email'] else None
        result.update(fields)
        result[role + '_name'] = person['name'] if person else fields[role + '_email']
    if result['chair_email'] and result['chair_email'] == result['deputy_email']:
        raise ValueError('Choose different people as Chair and Deputy.')
    return result


def nominated_managers(form, users, old=None):
    old_ids = (old or {}).get('meeting_manager_ids', [])
    if form.get('meeting_managers_present') != 'yes':
        return {'meeting_manager_ids': old_ids}
    selected = list(dict.fromkeys(form.getlist('meeting_manager_ids')))
    if len(selected) > 50 or any(not ObjectId.is_valid(uid) for uid in selected):
        raise ValueError('Select up to 50 registered people as meeting managers.')
    selected = list(dict.fromkeys(str(ObjectId(uid)) for uid in selected))
    for uid in selected:
        person = users.find_one({'_id': ObjectId(uid)}, {'status': 1})
        if not person or person.get('status') != 'active' and uid not in old_ids:
            raise ValueError('Choose active portal users as meeting managers.')
    return {'meeting_manager_ids': selected}


def local_start(day, clock):
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day) or not re.fullmatch(r'\d{2}:\d{2}', clock):
            raise ValueError()
        value = datetime.strptime(day + ' ' + clock, '%Y-%m-%d %H:%M')
        aware = value.replace(tzinfo=UK)
        if aware.astimezone(timezone.utc).astimezone(UK).replace(tzinfo=None) != value:
            raise ValueError()
        if aware.utcoffset() != value.replace(tzinfo=UK, fold=1).utcoffset():
            raise ValueError()
        return aware.astimezone(timezone.utc)
    except (TypeError, ValueError):
        raise ValueError('Enter a valid UK meeting date and time. Avoid the repeated or missing hour when the clocks change.')


class Meetings:
    def __init__(self, app, db):
        self.app, self.db, self.rows = app, db, db.meetings
        self.signer = URLSafeTimedSerializer(app.secret_key, salt='meeting-creation')
        self.rows.create_index('reference', unique=True)
        self.rows.create_index([('created_by', 1), ('meeting_date', -1)])
        self.rows.create_index([('forum_id', 1), ('meeting_date', -1)])
        db.planning_records.create_index([('source_meeting_id', 1), ('kind', 1)])

    def forums_for(self, user=None, managed=False):
        user = user if user is not None else getattr(g, 'user', None)
        if not user or user.get('status') != 'active' or user.get('role') not in ('admin', 'member', 'viewer'):
            return []
        key = (str(user['_id']), user.get('email', ''), user.get('role'), managed)
        cache = getattr(g, 'meeting_forum_access', {})
        if key not in cache:
            uid, email = str(user['_id']), user.get('email', '')
            clauses = [{'meeting_manager_ids': uid}]
            for role in ('chair', 'deputy'):
                clauses.append({role + '_id': uid})
                if email:
                    clauses.append({role + '_id': {'$in': ['', None]}, role + '_email': email})
            query = {'kind': 'forum', **({'$or': clauses} if managed else {})}
            cache[key] = list(self.db.planning_lookups.find(query,
                {'name': 1, 'active': 1, 'chair_id': 1, 'chair_email': 1, 'chair_name': 1,
                 'deputy_id': 1, 'deputy_email': 1, 'deputy_name': 1, 'meeting_manager_ids': 1}).sort('name', 1))
            g.meeting_forum_access = cache
        return cache[key]

    def forum_ids(self, managed=False):
        return [forum['_id'] for forum in self.forums_for(managed=managed)]

    def can_write(self, fid=None):
        if not can_manage() or g.user.get('role') not in ('admin', 'member'):
            return False
        assigned = self.forum_ids(managed=True)
        return fid in assigned if fid is not None else bool(assigned)

    def require_forum(self, fid, write=False):
        if fid not in self.forum_ids():
            abort(404)
        if write and not self.can_write(fid):
            abort(403)

    def scope(self, managed=False):
        return {'forum_id': {'$in': self.forum_ids(managed=managed)}}

    def query(self, criteria=None):
        return {'$and': [self.scope(), criteria or {}]}

    def get(self, mid):
        if not can_manage():
            abort(403)
        row = self.rows.find_one({'_id': mid, **self.scope()})
        if not row:
            abort(404)
        if row.get('pending_actions'):
            self.sync_actions(row)
            row = self.rows.find_one({'_id': mid, **self.scope()})
        return row

    def token(self):
        return self.signer.dumps({'id': uuid.uuid4().hex, 'by': str(g.user['_id'])})

    def identity(self, token):
        try:
            identity = self.signer.loads(token, max_age=43200)
            if identity['by'] != str(g.user['_id']) or not re.fullmatch(r'[a-f0-9]{32}', identity['id']):
                raise BadSignature('identity')
            return identity['id']
        except (BadSignature, KeyError, TypeError):
            raise ValueError('The meeting form expired. Reopen Schedule meeting and try again.')

    def event(self, action, detail='', before=None, after=None):
        return {'at': now(), 'by': str(g.user['_id']), 'name': g.user['name'], 'action': action,
                'detail': detail, 'before': before or {}, 'after': after or {}}

    def update(self, row, revision, patch, action, detail=''):
        self.require_forum(row['forum_id'], write=True)
        try:
            revision = int(revision)
        except (ValueError, TypeError):
            raise ValueError('Reopen the meeting before saving.')
        before = {key: row.get(key) for key in patch if key not in ('pending_actions', 'confirmed_versions')}
        after = {key: value for key, value in patch.items() if key not in ('pending_actions', 'confirmed_versions')}
        if 'agenda' in patch:
            old_items = {item['id']: item for item in row['agenda']}
            new_items = {item['id']: item for item in patch['agenda']}
            changed = {key for key in old_items.keys() | new_items.keys() if old_items.get(key) != new_items.get(key)}
            before['agenda'] = [item for key, item in old_items.items() if key in changed]
            after['agenda'] = [item for key, item in new_items.items() if key in changed]
        saved = self.rows.find_one_and_update({'_id': row['_id'], 'revision': revision, **self.scope(managed=True)},
            {'$set': {**patch, 'updated': now()}, '$inc': {'revision': 1},
             '$push': {'history': self.event(action, detail, before, after)}}, return_document=ReturnDocument.AFTER)
        if not saved:
            abort(409)
        return saved

    def editable(self, row):
        if row['status'] in ('Confirmed', 'Cancelled'):
            raise ValueError('Reopen this meeting before changing its record or adding actions.')

    def scheduling(self, form, old=None):
        fid = form.get('forum_id', '')
        self.require_forum(fid, write=True)
        forum = self.db.planning_lookups.find_one({'_id': fid, 'kind': 'forum'})
        if not forum or not forum.get('active') and (not old or old['forum_id'] != fid):
            raise ValueError('Select an active forum.')
        day = text(form, 'meeting_date', 'Meeting date', 10, True)
        clock = form.get('start_time', (old or {}).get('start_time', '00:00'))
        starts = local_start(day, clock)
        try:
            duration = int(form.get('duration', (old or {}).get('duration', 60)))
            if not 5 <= duration <= 720:
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('Duration must be between 5 and 720 minutes.')
        pid = form.get('period_id', (old or {}).get('period_id'))
        period = self.db.planning_periods.find_one({'_id': pid}) if pid or 'period_id' in form else self.db.planning_periods.find_one({'start': {'$lte': day}, 'end': {'$gte': day}})
        if not period:
            raise ValueError('Select a valid review period from the railway calendar in Settings.')
        values = dict(form)
        if 'chair_contact' not in values and 'chair_id' not in values:
            values['chair_contact'] = (old or forum).get((old or {}).get('chaired_by', 'chair') + '_email', '')
        leaders = self.app.extensions['assignments'].resolve(values, 'chair_id')
        person = self.db.users.find_one({'email': leaders['chair_email']}, {'name': 1}) if leaders['chair_email'] else None
        leaders['chair_name'] = person['name'] if person else leaders['chair_email']
        # Forum deputies stay in Settings. The meeting's Chair is whoever actually chairs it.
        leaders.update({'deputy' + suffix: (old or forum).get('deputy' + suffix, '') for suffix in ('_id', '_email', '_name')})
        return {'forum_id': fid, 'forum_name': forum['name'], 'title': text(form, 'title', 'Meeting title', 200) or (old or {}).get('title') or forum['name'] + ' meeting',
                'meeting_date': day, 'start_time': clock, 'starts_at': starts, 'duration': duration,
                'location': text(form, 'location', 'Location / joining information', 500) if 'location' in form else (old or {}).get('location', ''),
                'period_id': period['_id'], 'chaired_by': 'chair', **leaders}

    def roster(self, row):
        """Read old name-only records without rewriting their attendance or history."""
        if 'attendance_roster' in row:
            return row['attendance_roster']
        result = []
        for name in row.get('attendees', []) + row.get('apologies', []):
            if not any(p['name'].casefold() == name.casefold() for p in result):
                result.append({'id': uuid.uuid5(uuid.NAMESPACE_URL, 'meeting-person:' + name.casefold()).hex, 'name': name, 'email': ''})
        for role in ('chair', 'deputy'):
            email = row.get(role + '_email', '')
            if not email:
                continue
            person = self.db.users.find_one({'email': email}, {'name': 1})
            name = person['name'] if person else row.get(role + '_name') or email
            match = next((p for p in result if p['email'] == email or not p['email'] and p['name'].casefold() == name.casefold()), None)
            if match:
                match['email'] = email
            else:
                result.append({'id': uuid.uuid5(uuid.NAMESPACE_URL, 'meeting-person:' + email).hex, 'name': name, 'email': email})
        return result[:80]

    def remembered_roster(self, fid):
        if not fid:
            return []
        self.require_forum(fid)
        previous = self.rows.find_one(self.query({'forum_id': fid, 'status': {'$ne': 'Cancelled'}}), sort=[('created', -1), ('_id', -1)])
        if previous:
            return self.roster(previous)
        forum = self.db.planning_lookups.find_one({'_id': fid, 'kind': 'forum'}) or {}
        return self.roster(forum)

    def attendance(self, form, old=None, fid=None):
        old = old or {}
        if form.get('attendance_submitted') != 'yes':
            # Preserve already-open older forms and historical name-only records.
            attendees = lines(text(form, 'attendees', 'Attendees', 16000), 'Attendees') if 'attendees' in form else old.get('attendees', [])
            apologies = lines(text(form, 'apologies', 'Apologies', 16000), 'Apologies') if 'apologies' in form else old.get('apologies', [])
            if {p.casefold() for p in attendees} & {p.casefold() for p in apologies}:
                raise ValueError('A person cannot be both an attendee and an apology.')
            seed = {**old, 'attendees': attendees, 'apologies': apologies}
            if 'attendees' in form or 'apologies' in form:
                seed.pop('attendance_roster', None)
            roster = self.roster(seed) if old or attendees or apologies else self.remembered_roster(fid)
            return {'attendance_roster': roster, 'attendees': attendees, 'apologies': apologies,
                'attendee_ids': [p['id'] for p in roster if p['name'] in attendees],
                'apology_ids': [p['id'] for p in roster if p['name'] in apologies]}
        if fid and form.get('attendance_forum') != fid:
            raise ValueError('Select the forum to load its remembered attendees before saving.')
        encoded = form.getlist('attendance_person')
        if len(encoded) > 80:
            raise ValueError('A meeting can have up to 80 people on its attendance list.')
        roster, ids = [], set()
        for value in encoded:
            try:
                person = json.loads(value)
                pid, name, email = person['id'], person['name'].strip(), person.get('email', '').strip()
                if not isinstance(pid, str) or not re.fullmatch(r'[a-f0-9]{32}', pid) or not name or len(name) > 200 or '\n' in name or '\r' in name:
                    raise ValueError()
                email = normalise_email(email) if email else ''
            except (ValueError, TypeError, KeyError, AttributeError):
                raise ValueError('Choose valid people for the attendance list, with names up to 200 characters.')
            known = self.db.users.find_one({'email': email}, {'name': 1}) if email else None
            if known:
                name = known['name']
            if pid in ids or any((email and email == p['email']) or (not email or not p['email']) and name.casefold() == p['name'].casefold() for p in roster):
                raise ValueError('Each person must appear only once on the attendance list.')
            roster.append({'id': pid, 'name': name, 'email': email})
            ids.add(pid)
        attended, apologies = set(form.getlist('attendee')), set(form.getlist('apology'))
        if not (attended | apologies) <= ids:
            raise ValueError('Attendance ticks must match people on this meeting’s list.')
        if attended & apologies:
            raise ValueError('A person cannot be both an attendee and an apology.')
        return {'attendance_roster': roster, 'attendees': [p['name'] for p in roster if p['id'] in attended],
                'apologies': [p['name'] for p in roster if p['id'] in apologies],
                'attendee_ids': [p['id'] for p in roster if p['id'] in attended],
                'apology_ids': [p['id'] for p in roster if p['id'] in apologies]}

    def creation_values(self, form, mid):
        values = self.scheduling(form)
        titles = lines(text(form, 'agenda', 'Agenda', 6000), 'Agenda', 40, 200)
        values['agenda'] = [{'id': uuid.uuid5(uuid.NAMESPACE_URL, mid + '/' + str(i)).hex,
            'title': title, 'presenter': '', 'discussion': '', 'outcome': '', 'key_topic': False}
            for i, title in enumerate(titles)]
        values.update(self.attendance(form, fid=values['forum_id']),
            summary='', decisions='', attendees=[], apologies=[], attendee_ids=[], apology_ids=[])
        if form.get('attendance_setup') == 'yes':
            expected = set(form.getlist('expected_attendee'))
            if not expected <= {p['id'] for p in values['attendance_roster']}:
                raise ValueError('Choose expected attendees from this meeting’s list.')
            values['attendance_roster'] = [p for p in values['attendance_roster'] if p['id'] in expected]
        return values

    @staticmethod
    def creation_signature(values):
        return hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()

    def persist_creation(self, mid, values):
        self.require_forum(values['forum_id'], write=True)
        signature = self.creation_signature(values)
        existing = self.rows.find_one({'_id': mid, **self.scope()})
        if existing:
            if existing['creation_signature'] != signature:
                abort(409)
            return existing
        counter = self.db.planning_counters.find_one_and_update({'_id': 'meeting-reference'}, {'$inc': {'value': 1}},
            upsert=True, return_document=ReturnDocument.AFTER)
        row = {'_id': mid, 'reference': f"MT{counter['value']:04d}", **values, 'status': 'Scheduled', 'revision': 1,
            'key_topics': [],
            'actions_reviewed': False, 'confirmed_versions': [], 'pending_actions': [], 'creation_signature': signature,
            'created_by': str(g.user['_id']), 'created': now(), 'updated': now(),
            'history': [self.event('Meeting scheduled', after=values)]}
        try:
            self.rows.insert_one(row)
        except DuplicateKeyError:
            saved = self.rows.find_one({'_id': mid, **self.scope()})
            if not saved or saved['creation_signature'] != signature:
                abort(409)
            return saved
        return row

    def create(self, form):
        mid = self.identity(form.get('creation_token', ''))
        return self.persist_creation(mid, self.creation_values(form, mid))

    def create_many(self, form):
        dates, periods = form.getlist('additional_date'), form.getlist('additional_period_id')
        if len(dates) != len(periods) or len(dates) > 23:
            raise ValueError('Add up to 24 meeting dates, each with its review period.')
        if not dates:
            return [self.create(form)]
        days = [form.get('meeting_date', '').strip()] + [day.strip() for day in dates]
        if len(set(days)) != len(days):
            raise ValueError('Use each meeting date once. Remove any duplicate dates.')
        root = self.identity(form.get('creation_token', ''))
        plans = []
        for index, day in enumerate(days):
            data = form.copy()
            data['meeting_date'] = day
            if index:
                pid = periods[index - 1]
                period = self.db.planning_periods.find_one({'start': {'$lte': day}, 'end': {'$gte': day}}) if not pid else None
                data['period_id'] = pid or (period or {}).get('_id', '')
            mid = root if not index else uuid.uuid5(uuid.NAMESPACE_URL, root + '/meeting/' + day).hex
            values = self.creation_values(data, mid)
            if index:
                # Copy the preparation, never the first meeting's minutes or attendance ticks.
                values.update(attendees=[], apologies=[], attendee_ids=[], apology_ids=[], summary='', decisions='')
            plans.append((mid, values))
        signature = self.creation_signature(plans)
        for mid, values in plans:
            values.update(creation_batch_id=root, creation_batch_signature=signature, creation_batch_size=len(plans))
            existing = self.rows.find_one({'_id': mid, **self.scope()})
            if existing and existing['creation_signature'] != self.creation_signature(values):
                abort(409)
        # Validate the whole request first. Stable identities recover an interrupted save on retry.
        return [self.persist_creation(mid, values) for mid, values in plans]

    def sync_actions(self, row):
        for action in row.get('pending_actions', []):
            self.db.planning_records.update_one({'_id': action['_id']}, {'$setOnInsert': action}, upsert=True)
            self.app.extensions['assignments'].queue_record(action['_id'], send=False)
            self.rows.update_one({'_id': row['_id'], **self.scope()}, {'$pull': {'pending_actions': {'_id': action['_id']}}})

    def actions(self, rows):
        mids = self.rows.distinct('_id', self.query({'_id': {'$in': [row['_id'] for row in rows]}})) if rows else []
        data = list(self.db.planning_records.find({'kind': 'action', 'source_meeting_id': {'$in': mids}}).sort('due_date', 1)) if mids else []
        people = {str(p['_id']): p['name'] for p in self.db.users.find({}, {'name': 1})} if data else {}
        today = now().astimezone(UK).date().isoformat()
        for action in data:
            action['owner_name'] = people.get(action.get('owner_id'), action.get('owner_email') or action.get('external_owner') or 'Unassigned')
            action['meeting_status'] = 'Complete' if is_closed(action) else 'Late' if action.get('due_date', '9999') < today else 'Open'
        return data

    def gaps(self, row):
        if row['status'] == 'Cancelled':
            return []
        missing = []
        if not row.get(row.get('chaired_by', 'chair') + '_email'):
            missing.append('Meeting chair not recorded')
        if not row.get('agenda'):
            missing.append('Agenda missing')
        if not row.get('summary'):
            missing.append('Discussion summary missing')
        if not row.get('attendees'):
            missing.append('Attendees not recorded')
        if not row.get('decisions'):
            missing.append('Decisions not recorded')
        if not row.get('actions_reviewed'):
            missing.append('Actions not reviewed')
        return missing

    def change(self, row, form):
        self.require_forum(row['forum_id'], write=True)
        action = form.get('operation')
        revision = form.get('revision')
        if action == 'status':
            target = form.get('status')
            transitions = {'Scheduled': ('Held', 'Cancelled'), 'Held': ('Confirmed', 'Cancelled'),
                'Confirmed': ('Held',), 'Cancelled': ('Scheduled',)}
            if target not in transitions[row['status']]:
                raise ValueError('Choose a valid next meeting status.')
            patch = {'status': target}
            note = text(form, 'reason', 'Reason', 1000)
            if row['status'] in ('Confirmed', 'Cancelled'):
                if target != 'Held' and not (row['status'] == 'Cancelled' and target == 'Scheduled'):
                    raise ValueError('Reopen the meeting before making this change.')
                if not note:
                    raise ValueError('Give a reason for reopening this meeting.')
            if target in ('Held', 'Confirmed') and row['starts_at'] > now():
                raise ValueError('A future meeting cannot be marked as held or confirmed.')
            if target == 'Cancelled' and not note:
                raise ValueError('Give a reason for cancelling this meeting.')
            if target == 'Confirmed':
                if row['status'] != 'Held':
                    raise ValueError('Mark the meeting as held before confirming its minutes.')
                required = self.gaps(row)
                if required:
                    raise ValueError('Complete the record before confirming: ' + '; '.join(required) + '.')
                if len(row.get('confirmed_versions', [])) >= 20:
                    raise ValueError('This meeting already has 20 confirmed versions. Create a follow-up meeting for further changes.')
                snapshot = {key: row.get(key) for key in ('title', 'forum_name', 'meeting_date', 'start_time', 'chair_name', 'deputy_name',
                    'chaired_by', 'agenda', 'summary', 'key_topics', 'decisions', 'attendees', 'apologies', 'period_id')}
                snapshot.update(confirmed_at=now(), confirmed_by=g.user['name'], revision=row['revision'],
                    actions=[{'id': a['_id'], 'reference': a['reference'], 'title': a['title'], 'status': a['meeting_status']} for a in self.actions([row])])
                patch.update(confirmed_at=now(), confirmed_by=g.user['name'],
                    confirmed_versions=row.get('confirmed_versions', []) + [snapshot])
            return self.update(row, revision, patch, 'Meeting status changed', note)
        self.editable(row)
        if action == 'schedule':
            patch = self.scheduling(form, row)
            if row['status'] == 'Held' and patch['starts_at'] > now():
                raise ValueError('A held meeting must keep an actual meeting date in the past.')
            if patch['forum_id'] != row['forum_id'] and self.actions([row]):
                raise ValueError('This meeting already has actions. Keep its forum to preserve their governance link.')
            return self.update(row, revision, patch, 'Meeting schedule updated', text(form, 'reason', 'Reason', 1000, True))
        if action == 'minutes':
            patch = {'summary': text(form, 'summary', 'Summary of meeting', 8000),
                'key_topics': lines(text(form, 'key_topics', 'Key topics', 6000), 'Key topics', 40) if 'key_topics' in form else row.get('key_topics', []),
                'decisions': text(form, 'decisions', 'Decisions made', 6000),
                **self.attendance(form, row), 'actions_reviewed': form.get('actions_reviewed') == 'yes'}
            return self.update(row, revision, patch, 'Meeting minutes updated')
        if action == 'agenda':
            identity = form.get('item_id', '')
            old = next((item for item in row['agenda'] if item['id'] == identity), None)
            if identity and not old:
                abort(404)
            if not old and len(row['agenda']) >= 40:
                raise ValueError('A meeting can have up to 40 agenda items.')
            item = {'id': identity or uuid.uuid4().hex, 'title': text(form, 'title', 'Agenda item', 200, True),
                'presenter': text(form, 'presenter', 'Presenter', 150), 'discussion': text(form, 'discussion', 'Discussion', 5000),
                'outcome': text(form, 'outcome', 'Outcome / decision', 3000), 'key_topic': form.get('key_topic') == 'yes'}
            agenda = [item if entry['id'] == identity else entry for entry in row['agenda']] if old else row['agenda'] + [item]
            return self.update(row, revision, {'agenda': agenda}, 'Agenda item updated' if old else 'Agenda item added', item['title'])
        if action == 'remove_agenda':
            identity = form.get('item_id', '')
            item = next((entry for entry in row['agenda'] if entry['id'] == identity), None)
            if not item:
                abort(404)
            if self.db.planning_records.find_one({'kind': 'action', 'source_meeting_id': row['_id'], 'source_meeting_agenda_id': identity}):
                raise ValueError('This item has linked actions. Keep its source and update the wording instead.')
            return self.update(row, revision, {'agenda': [entry for entry in row['agenda'] if entry['id'] != identity]},
                'Agenda item removed', item['title'])
        raise ValueError('Choose a valid meeting update.')


def register_meetings(app, db, protected, page):
    service = Meetings(app, db)
    app.extensions['meetings'] = service
    app.context_processor(lambda: {'can_manage_meetings': can_manage(), 'can_edit_meetings': service.can_write(),
        'can_schedule_meetings': service.can_write() and any(f.get('active') for f in service.forums_for(managed=True)),
        'can_manage_meeting_forum': service.can_write})
    bp = Blueprint('meetings', __name__)

    def private(handler):
        @protected
        @wraps(handler)
        def checked(*args, **kwargs):
            if not can_manage():
                abort(403)
            if request.method == 'POST' and not service.can_write():
                abort(403)
            return handler(*args, **kwargs)
        return checked

    def render(screen, **kwargs):
        people = list(db.users.find({'status': {'$in': ['active', 'invited', 'pending']}}, {'name': 1, 'email': 1}).sort('name', 1))
        forums = service.forums_for(managed=screen == 'create')
        periods = list(db.planning_periods.find().sort('start', -1))
        row = kwargs.get('meeting', {})
        selected = kwargs.get('values', {}).get('forum_id', '')
        roster = service.roster(row) if row else service.remembered_roster(selected) if selected else []
        attendance = {'attendance_roster': roster,
            'attendee_ids': row.get('attendee_ids', [p['id'] for p in roster if p['name'] in row.get('attendees', [])]),
            'apology_ids': row.get('apology_ids', [p['id'] for p in roster if p['name'] in row.get('apologies', [])])}
        if request.method == 'POST' and request.form.get('attendance_submitted') == 'yes':
            try:
                attendance = service.attendance(request.form, row)
            except ValueError:
                pass
        today = now().astimezone(UK).date().isoformat()
        kwargs.setdefault('meeting_tab', 'scheduled' if screen == 'create' or row.get('status') == 'Scheduled' and row.get('meeting_date', '') >= today else 'past')
        return page('meetings', meeting_screen=screen, title=kwargs.pop('title', 'Meetings'),
            meeting_statuses=STATUSES, people=people, forums=forums, periods=periods,
            period_name=lambda pid: next((p['name'] for p in periods if p['_id'] == pid), 'Not recorded'),
            attendance_people=attendance['attendance_roster'], attended_ids=attendance['attendee_ids'], apology_ids=attendance['apology_ids'],
            expected_ids=request.form.getlist('expected_attendee') if request.method=='POST' and request.form.get('attendance_setup')=='yes' else [p['id'] for p in attendance['attendance_roster']],
            attendance_directory=[{'id': uuid.uuid5(uuid.NAMESPACE_URL, 'meeting-person:' + p['email']).hex, 'name': p['name'], 'email': p['email']} for p in people],
            forum_rosters={f['_id']: service.remembered_roster(f['_id']) for f in forums if f.get('active')} if screen == 'create' else {},
            uk_datetime=lambda value: value.astimezone(UK).strftime('%d %b %Y, %H:%M %Z'),
            **kwargs)

    def review_period_filter(period):
        # Earlier records already have the date-derived period; older missing fields still work.
        return {'$or': [{'period_id': period['_id']}, {'period_id': {'$exists': False},
            'meeting_date': {'$gte': period['start'], '$lte': period['end']}}]}

    @bp.get('/planning/meetings')
    @private
    def index():
        criteria = service.scope()
        tab = request.args.get('view', 'scheduled')
        if tab not in ('scheduled', 'past'):
            abort(400)
        today = now().astimezone(UK).date().isoformat()
        upcoming = {'status': 'Scheduled', 'meeting_date': {'$gte': today}}
        criteria['$and'] = [upcoming if tab == 'scheduled' else {'$nor': [upcoming]}]
        if request.args.get('forum_id'):
            service.require_forum(request.args['forum_id'])
            criteria['forum_id'] = request.args['forum_id']
        status = request.args.get('status', '')
        if status and status not in STATUSES:
            abort(400)
        if status:
            criteria['status'] = status
        if request.args.get('period_id'):
            period = db.planning_periods.find_one({'_id': request.args['period_id']})
            if not period:
                abort(400)
            criteria['$and'].append(review_period_filter(period))
        term = request.args.get('q', '').strip()[:120]
        if term:
            criteria['$or'] = [{key: {'$regex': re.escape(term), '$options': 'i'}} for key in ('title', 'reference', 'forum_name', 'key_topics', 'agenda.title')]
        number = max(1, min(request.args.get('page', 1, type=int), 10000))
        rows = list(service.rows.find(criteria).sort('starts_at', 1 if tab == 'scheduled' else -1).skip((number-1)*25).limit(26))
        all_rows = list(service.rows.find(service.scope(), {'status': 1, 'meeting_date': 1}))
        actions = service.actions(all_rows)
        counts = {'upcoming': sum(row['status'] == 'Scheduled' and row['meeting_date'] >= today for row in all_rows),
            'drafts': sum(row['status'] == 'Held' for row in all_rows), 'open': sum(a['meeting_status'] != 'Complete' for a in actions),
            'late': sum(a['meeting_status'] == 'Late' for a in actions)}
        page_actions = service.actions(rows[:25])
        return render('index', meetings=rows[:25], counts=counts, page_number=number, more=len(rows)>25, meeting_tab=tab,
            action_counts={row['_id']: sum(a['source_meeting_id'] == row['_id'] and a['meeting_status'] != 'Complete' for a in page_actions) for row in rows[:25]})

    @bp.route('/planning/meetings/new', methods=['GET', 'POST'])
    @private
    def create():
        if not service.can_write() or not any(f.get('active') for f in service.forums_for(managed=True)):
            abort(403)
        error = None
        token = request.form.get('creation_token') if request.method == 'POST' else service.token()
        if request.args.get('forum_id'):
            service.require_forum(request.args['forum_id'], write=True)
        selected = db.planning_lookups.find_one({'_id': request.args.get('forum_id', ''), 'kind': 'forum'}) or {}
        today = now().astimezone(UK).date().isoformat()
        period = db.planning_periods.find_one({'start': {'$lte': today}, 'end': {'$gte': today}}) or {}
        values = request.form if request.method == 'POST' else {'forum_id': selected.get('_id', ''),
            'meeting_date': today, 'period_id': period.get('_id', ''), 'chair_contact': selected.get('chair_email', '')}
        if request.method == 'POST':
            try:
                rows = service.create_many(request.form)
                if len(rows) > 1:
                    flash(f'{len(rows)} meetings scheduled. Each has its own minutes and actions.')
                    upcoming = any(row['meeting_date'] >= today for row in rows)
                    return redirect(url_for('meetings.index', view='scheduled' if upcoming else 'past', forum_id=rows[0]['forum_id']), 303)
                row = rows[0]
                flash('Meeting scheduled.')
                return redirect(url_for('meetings.detail', mid=row['_id']), 303)
            except ValueError as exc:
                error = str(exc)
        dates, pids = request.form.getlist('additional_date'), request.form.getlist('additional_period_id')
        extra_dates = [{'date': day, 'period_id': pids[index] if index < len(pids) else ''} for index, day in enumerate(dates[:23])]
        return render('create', title='Schedule meeting', values=values, creation_token=token, error=error,
            extra_dates=extra_dates), 400 if error else 200

    @bp.get('/planning/meetings/diary')
    @private
    def diary():
        today = now().astimezone(UK).date()
        current = db.planning_periods.find_one({'start': {'$lte': today.isoformat()}, 'end': {'$gte': today.isoformat()}})
        available = list(db.planning_periods.find().sort('start', 1))
        if not available:
            abort(400)
        current = current or available[-1]
        view = request.args.get('view', 'mine')
        try:
            year = int(request.args.get('year', current['year']))
            choices = [p for p in available if p['year'] == year]
            default_number = current['number'] if year == current['year'] else (choices[0]['number'] if choices else 1)
            number = int(request.args.get('period', default_number))
        except (ValueError, TypeError):
            abort(400)
        selected = next((p for p in choices if p['number'] == number), None)
        if view not in ('mine', 'all') or not selected:
            abort(400)
        try:
            first, last = date.fromisoformat(selected['start']), date.fromisoformat(selected['end'])
        except ValueError:
            abort(400)
        criteria = {**service.scope(), 'meeting_date': {'$gte': selected['start'], '$lte': selected['end']}}
        if view == 'mine':
            uid, email = str(g.user['_id']), g.user['email']
            named = {'$regex': '^' + re.escape(g.user['name']) + '$', '$options': 'i'}
            criteria['$or'] = [{key: email} for key in ('chair_email', 'deputy_email', 'attendance_roster.email')]
            criteria['$or'] += [{key: uid} for key in ('chair_id', 'deputy_id')]
            criteria['$or'] += [{'attendance_roster': {'$elemMatch': {'email': {'$in': ['', None]}, 'name': named}}},
                {'attendees': named}, {'apologies': named}]
            criteria['$or'].append({'forum_id': {'$in': [f['_id'] for f in service.forums_for(managed=True) if uid in f.get('meeting_manager_ids', [])]}})
        rows = list(service.rows.find(criteria).sort([('meeting_date', 1), ('starts_at', 1), ('reference', 1)]))
        days = {}
        for row in rows:
            days.setdefault(row['meeting_date'], []).append(row)
        grid_start = first - timedelta(days=first.weekday())
        grid_end = last + timedelta(days=6-last.weekday())
        cells = [{'date': day.isoformat(), 'day': day.day, 'month': day.strftime('%b'), 'label': day.strftime('%A %d %B %Y'),
            'outside': not first <= day <= last, 'today': day == today, 'meetings': days.get(day.isoformat(), [])}
            for day in (grid_start + timedelta(days=i) for i in range((grid_end-grid_start).days+1))]
        weeks = [cells[i:i+7] for i in range(0, len(cells), 7)]
        index = next(i for i, p in enumerate(available) if p['_id'] == selected['_id'])
        return render('diary', title='Meeting diary', meeting_tab='diary', diary_view=view, diary_period=selected,
            weeks=weeks, meetings=rows, diary_years=sorted({p['year'] for p in available}), diary_period_options=choices,
            diary_calendar=[{'year': p['year'], 'number': p['number']} for p in available],
            previous_period=available[index-1] if index else None, next_period=available[index+1] if index+1<len(available) else None,
            current_period=current, date_range=first.strftime('%d %b %Y') + ' – ' + last.strftime('%d %b %Y'))

    @bp.route('/planning/meetings/<mid>', methods=['GET', 'POST'])
    @private
    def detail(mid):
        row, error = service.get(mid), None
        if request.method == 'POST':
            try:
                service.change(row, request.form)
                flash('Meeting updated.')
                return redirect(url_for('meetings.detail', mid=mid), 303)
            except ValueError as exc:
                error = str(exc)
        return render('detail', title=row['title'], meeting=row, actions=service.actions([row]),
            gaps=service.gaps(row), editable=service.can_write(row['forum_id']) and row['status'] not in ('Confirmed', 'Cancelled'),
            values=row, error=error), 400 if error else 200

    def report_data():
        pid = request.args.get('period_id')
        day = now().astimezone(UK).date().isoformat()
        period = db.planning_periods.find_one({'_id': pid}) if pid else db.planning_periods.find_one({'start': {'$lte': day}, 'end': {'$gte': day}})
        if not period:
            abort(400)
        criteria = service.scope()
        if request.args.get('forum_id'):
            service.require_forum(request.args['forum_id'])
            criteria['forum_id'] = request.args['forum_id']
        rows = list(service.rows.find({**criteria, **review_period_filter(period)}).sort('starts_at', 1))
        prior_ids = [p['_id'] for p in db.planning_periods.find({'start': {'$lt': period['start']}}, {'_id': 1})]
        previous = list(service.rows.find({**criteria, '$or': [{'period_id': {'$in': prior_ids}},
            {'period_id': {'$exists': False}, 'meeting_date': {'$lt': period['start']}}]}))
        actions = service.actions(rows + previous)
        for row in rows:
            row['gaps'] = service.gaps(row)
            row['report_actions'] = [action for action in actions if action['source_meeting_id'] == row['_id']]
        carried = [action for action in actions if action['source_meeting_id'] not in {row['_id'] for row in rows} and not is_closed(action)]
        completed = [action for action in actions if is_closed(action) and isinstance(action.get('closed_at'), datetime)
            and period['start'] <= action['closed_at'].astimezone(UK).date().isoformat() <= period['end']]
        totals = {'scheduled': len(rows), 'held': sum(row['status'] in ('Held', 'Confirmed') for row in rows),
            'confirmed': sum(row['status'] == 'Confirmed' for row in rows), 'cancelled': sum(row['status'] == 'Cancelled' for row in rows),
            'open': sum(not is_closed(action) for action in actions), 'late': sum(action['meeting_status'] == 'Late' for action in actions),
            'completed': len(completed)}
        return period, rows, actions, carried, completed, totals

    @bp.get('/planning/meetings/report')
    @private
    def report():
        period, rows, actions, carried, completed, totals = report_data()
        return render('report', title='Meeting period report', period=period, meetings=rows, actions=actions,
            carried=carried, completed=completed, totals=totals, generated_at=now())

    @bp.get('/planning/meetings/report.xlsx')
    @private
    def export():
        period, rows, actions, carried, completed, totals = report_data()
        book = Workbook()
        book.remove(book.active)
        sheets = {
            'Meeting outcomes': [['Review period', 'Reference', 'Forum', 'Title', 'Meeting date', 'Status', 'Chair',
                'Summary of meeting', 'Key topics', 'Decisions made', 'Attendees', 'Apologies', 'Governance gaps', 'Agenda item count', 'Action references']],
            'Actions': [['Period', 'Reference', 'Meeting', 'Title', 'Owner', 'Due date', 'Current status', 'Completed at (UTC)', 'Carried forward']],
            'Governance summary': [['Period', 'Meetings scheduled', 'Held', 'Minutes confirmed', 'Cancelled', 'Open actions now', 'Late actions now', 'Actions completed in period', 'Generated at (UTC)']],
            'Agenda discussions': [['Period', 'Meeting', 'Forum', 'Meeting date', 'Item', 'Key topic', 'Agenda title', 'Presenter', 'Discussion', 'Outcome / decision']],
        }
        for row in rows:
            sheets['Meeting outcomes'].append([period['name'], row['reference'], row['forum_name'], row['title'], row['meeting_date'],
                row['status'], row.get(row.get('chaired_by', 'chair') + '_name'), row['summary'],
                '\n'.join(dict.fromkeys(row['key_topics'] + [item['title'] for item in row['agenda'] if item['key_topic']])), row['decisions'],
                '\n'.join(row['attendees']), '\n'.join(row['apologies']), '\n'.join(row['gaps']),
                len(row['agenda']),
                ', '.join(a['reference'] for a in row['report_actions'])])
            for index, item in enumerate(row['agenda'], 1):
                sheets['Agenda discussions'].append([period['name'], row['reference'], row['forum_name'], row['meeting_date'], index,
                    'Yes' if item['key_topic'] else 'No', item['title'], item['presenter'], item['discussion'], item['outcome']])
        carried_ids = {action['_id'] for action in carried}
        for action in actions:
            # Completed actions from old meetings are included only when completed in the selected period.
            completed = action.get('closed_at')
            if action['source_meeting_id'] not in {row['_id'] for row in rows} and is_closed(action) and not (
                    isinstance(completed, datetime) and period['start'] <= completed.astimezone(UK).date().isoformat() <= period['end']):
                continue
            sheets['Actions'].append([period['name'], action['reference'], action.get('source_meeting_reference', ''), action['title'],
                action['owner_name'], action.get('due_date', ''), action['meeting_status'], completed.isoformat() if isinstance(completed, datetime) else '',
                'Yes' if action['_id'] in carried_ids else 'No'])
        sheets['Governance summary'].append([period['name'], totals['scheduled'], totals['held'], totals['confirmed'], totals['cancelled'], totals['open'], totals['late'], totals['completed'], now().isoformat()])
        for name, data in sheets.items():
            sheet = book.create_sheet(name)
            for row in data:
                sheet.append(row)
            for row in sheet:
                for cell in row:
                    if isinstance(cell.value, str):
                        cell.data_type = 's'
                    cell.alignment = Alignment(vertical='top', wrap_text=True)
            for cell in sheet[1]:
                cell.fill = PatternFill('solid', fgColor='B51C3B')
                cell.font = Font(color='FFFFFF', bold=True)
            sheet.freeze_panes = 'A2'
            sheet.auto_filter.ref = sheet.dimensions
            for column in sheet.columns:
                sheet.column_dimensions[column[0].column_letter].width = min(55, max(16, len(str(column[0].value)) + 3))
        output = io.BytesIO()
        book.save(output)
        output.seek(0)
        return send_file(output, as_attachment=True, download_name='Meeting_outcomes_' + period['_id'] + '.xlsx',
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

    app.register_blueprint(bp)
