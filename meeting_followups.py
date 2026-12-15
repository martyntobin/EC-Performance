"""Chair tasks live in My actions, separate from the meeting's agreed deliverables."""
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from pymongo.errors import DuplicateKeyError

from record_references import RecordReferences

UK = ZoneInfo('Europe/London')
FIELDS = {'reference': 1, 'title': 1, 'status': 1, 'starts_at': 1, 'start_time': 1,
          'duration': 1, 'meeting_date': 1, 'revision': 1, 'forum_id': 1, 'chaired_by': 1,
          'chair_email': 1, 'deputy_email': 1, 'chair_id': 1, 'deputy_id': 1, 'confirmed_at': 1}


def action_id(mid):
    return 'meeting-notes-' + mid


def deadline(row):
    return (date.fromisoformat(row['meeting_date']) + timedelta(days=5)).isoformat()


def scheduled_end(row):
    # Date-only meetings have a placeholder midnight start, not an actual finish time.
    if row.get('start_time') in ('00:00', '', None):
        following_day = date.fromisoformat(row['meeting_date']) + timedelta(days=1)
        return datetime.combine(following_day, time.min, UK).astimezone(timezone.utc)
    return row['starts_at'] + timedelta(minutes=row.get('duration', 60))


def action_values(db, row, hierarchy, now, waiting):
    role = row.get('chaired_by') or 'chair'
    email = row.get(role + '_email', '')
    person = db.users.find_one({'email': email, 'status': 'active'}) if email else None
    profile = hierarchy.profile(person) if person else None
    keys = ('org_id', 'org', 'function_id', 'function', 'subfunction_id', 'subfunction')
    membership = {key: (profile or person or {}).get(key, '') for key in keys}
    cancelled = row['status'] == 'Cancelled'
    confirmed = row['status'] == 'Confirmed'
    hidden = cancelled or waiting or not email
    note = ('Meeting cancelled.' if cancelled else 'Meeting rearranged. Waiting for the new meeting date.' if waiting else
            'Meeting chair removed.' if not email else 'Meeting minutes confirmed and actions reviewed.' if confirmed else '')
    return {**membership, 'title': ('Complete meeting notes and actions · ' + row['reference'] + ' · ' + row['title'])[:200],
            'description': 'Record Meeting Key Notes and decisions, check attendance and review the agreed actions. Confirm the minutes to complete this action.',
            'minutes_meeting_id': row['_id'], 'source_meeting_reference': row['reference'],
            'owner_id': str(person['_id']) if person else '', 'owner_email': email, 'forum_id': row['forum_id'],
            'due_date': deadline(row), 'status': 'Closed' if note else 'Open', 'archived': hidden,
            'closed_at': (row.get('confirmed_at') or now) if note else None,
            'closed_by': 'system' if note else '', 'closure_comment': note}


def apply(db, hierarchy, row, now, waiting):
    records = db.planning_records
    rid = action_id(row['_id'])
    existing = records.find_one({'_id': rid})
    if not existing and (waiting or row['status'] in ('Confirmed', 'Cancelled') or
                         not row.get((row.get('chaired_by') or 'chair') + '_email')):
        return True
    values = action_values(db, row, hierarchy, now, waiting)
    actor = {'at': now, 'by': 'system', 'name': 'System'}
    note = values['closure_comment'] or 'Complete the meeting record within five calendar days of the meeting date.'
    if not existing:
        entry = {**actor, 'action': 'Chair follow-up created', 'before': {}, 'after': values, 'message': note}
        record = RecordReferences(db).prepare({'_id': rid, 'kind': 'action', **values,
            'created': now, 'created_by': 'system', 'updated': now, 'revision': 1,
            'assignment_events': [], 'history': [entry], 'comments': []})
        try:
            records.insert_one(record)
        except DuplicateKeyError:
            return False
        return True
    if existing.get('minutes_meeting_id') != row['_id']:
        return False
    if values['archived'] and existing['archived'] and values['closure_comment'] == existing.get('closure_comment'):
        values['closed_at'] = existing.get('closed_at')
    changed = {k: v for k, v in values.items() if existing.get(k) != v}
    if not changed:
        return True
    entry = {**actor, 'action': 'Chair follow-up updated', 'message': note,
             'before': {k: existing.get(k) for k in changed}, 'after': changed}
    push = {'history': entry}
    if 'status' in changed:
        push['comments'] = {**actor, 'body': note if values['status']=='Closed' else 'Meeting reopened or rearranged. ' + note}
    return records.update_one({'_id': rid, 'revision': existing['revision']},
        {'$inc': {'revision': 1}, '$set': {**changed, 'updated': now}, '$push': push}).matched_count == 1


def sync(db, hierarchy, row, now):
    # Meeting edits queue a fresh check in the same write. Re-read on a concurrent
    # cancellation, reschedule or duplicate request before acknowledging that check.
    for _ in range(4):
        if not row:
            return
        end = scheduled_end(row) if row['status'] == 'Scheduled' else None
        waiting = bool(end and end > now)
        if apply(db, hierarchy, row, now, waiting):
            result = db.meetings.update_one({'_id': row['_id'], 'revision': row['revision']},
                {'$set': {'chair_check_at': end if waiting else None}})
            if result.matched_count:
                return
        row = db.meetings.find_one({'_id': row['_id']}, FIELDS)
    if row:
        db.meetings.update_one({'_id': row['_id']}, {'$set': {'chair_check_at': now}})


def reconcile(db, hierarchy, now):
    query = {'$or': [{'chair_check_at': {'$lte': now}},
                     {'chair_check_at': {'$exists': False}, 'status': {'$in': ['Scheduled', 'Held']}}]}
    for row in db.meetings.find(query, FIELDS):
        sync(db, hierarchy, row, now)
