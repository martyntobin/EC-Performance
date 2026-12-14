"""Owner-only meeting governance pilot; deliverables use the shared action tracker."""
import hashlib
import io
import json
import re
import uuid
from datetime import datetime, timezone
from functools import wraps
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, flash, g, redirect, request, url_for, send_file
from itsdangerous import BadSignature, URLSafeTimedSerializer
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from scoring import is_closed

UK = ZoneInfo('Europe/London')
STATUSES = ('Scheduled', 'Held', 'Confirmed', 'Cancelled')
QUORUM = ('Not recorded', 'Quorate', 'Not quorate', 'Not required')


def now():
    return datetime.now(timezone.utc)


def can_manage(user=None):
    user = user if user is not None else getattr(g, 'user', None)
    return bool(user and user.get('owner') is True and user.get('status') == 'active'
                and user.get('role') == 'admin')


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

    def scope(self):
        return {'created_by': str(g.user['_id'])} if can_manage() else {'_id': {'$in': []}}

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
        saved = self.rows.find_one_and_update({'_id': row['_id'], 'revision': revision, **self.scope()},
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
        forum = self.db.planning_lookups.find_one({'_id': fid, 'kind': 'forum'})
        if not forum or not forum.get('active') and (not old or old['forum_id'] != fid):
            raise ValueError('Select an active forum.')
        day = text(form, 'meeting_date', 'Meeting date', 10, True)
        clock = text(form, 'start_time', 'Start time', 5, True)
        starts = local_start(day, clock)
        try:
            duration = int(form.get('duration', '60'))
            if not 5 <= duration <= 720:
                raise ValueError()
        except (ValueError, TypeError):
            raise ValueError('Duration must be between 5 and 720 minutes.')
        period = self.db.planning_periods.find_one({'start': {'$lte': day}, 'end': {'$gte': day}})
        if not period:
            raise ValueError('Add the railway reporting period covering this date in Settings first.')
        values = dict(form)
        for role in ('chair', 'deputy'):
            if role + '_contact' not in values and role + '_id' not in values:
                values[role + '_contact'] = (old or forum).get(role + '_email', '')
        leaders = leadership(values, self.app.extensions['assignments'], self.db.users)
        chaired_by = form.get('chaired_by', 'chair')
        if chaired_by not in ('chair', 'deputy'):
            raise ValueError('Choose Chair or Deputy as the person chairing this meeting.')
        return {'forum_id': fid, 'forum_name': forum['name'], 'title': text(form, 'title', 'Meeting title', 200) or forum['name'] + ' meeting',
                'meeting_date': day, 'start_time': clock, 'starts_at': starts, 'duration': duration,
                'location': text(form, 'location', 'Location / joining information', 500), 'period_id': period['_id'],
                'chaired_by': chaired_by, **leaders}

    def create(self, form):
        mid = self.identity(form.get('creation_token', ''))
        values = self.scheduling(form)
        titles = lines(text(form, 'agenda', 'Agenda', 6000), 'Agenda', 40, 200)
        values['agenda'] = [{'id': uuid.uuid5(uuid.NAMESPACE_URL, mid + '/' + str(i)).hex,
            'title': title, 'presenter': '', 'discussion': '', 'outcome': '', 'key_topic': False}
            for i, title in enumerate(titles)]
        signature = hashlib.sha256(json.dumps(values, sort_keys=True, default=str).encode()).hexdigest()
        existing = self.rows.find_one({'_id': mid, **self.scope()})
        if existing:
            if existing['creation_signature'] != signature:
                abort(409)
            return existing
        counter = self.db.planning_counters.find_one_and_update({'_id': 'meeting-reference'}, {'$inc': {'value': 1}},
            upsert=True, return_document=ReturnDocument.AFTER)
        row = {'_id': mid, 'reference': f"MT{counter['value']:04d}", **values, 'status': 'Scheduled', 'revision': 1,
            'summary': '', 'key_topics': [], 'decisions': '', 'attendees': [], 'apologies': [], 'quorum': 'Not recorded',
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

    def sync_actions(self, row):
        for action in row.get('pending_actions', []):
            self.db.planning_records.update_one({'_id': action['_id']}, {'$setOnInsert': action}, upsert=True)
            self.app.extensions['assignments'].queue_record(action['_id'], send=False)
            self.rows.update_one({'_id': row['_id'], **self.scope()}, {'$pull': {'pending_actions': {'_id': action['_id']}}})

    def actions(self, rows):
        mids = [row['_id'] for row in rows]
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
        if row.get('quorum') == 'Not recorded':
            missing.append('Quoracy not recorded')
        elif row.get('quorum') == 'Not quorate':
            missing.append('Meeting was not quorate')
        return missing

    def change(self, row, form):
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
                required = [issue for issue in self.gaps(row) if issue not in ('Quoracy not recorded', 'Meeting was not quorate')]
                if required:
                    raise ValueError('Complete the record before confirming: ' + '; '.join(required) + '.')
                if len(row.get('confirmed_versions', [])) >= 20:
                    raise ValueError('This meeting already has 20 confirmed versions. Create a follow-up meeting for further changes.')
                snapshot = {key: row[key] for key in ('title', 'forum_name', 'meeting_date', 'start_time', 'chair_name', 'deputy_name',
                    'chaired_by', 'agenda', 'summary', 'key_topics', 'decisions', 'attendees', 'apologies', 'quorum')}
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
            attendees = lines(text(form, 'attendees', 'Attendees', 6000), 'Attendees')
            apologies = lines(text(form, 'apologies', 'Apologies', 6000), 'Apologies')
            if {name.casefold() for name in attendees} & {name.casefold() for name in apologies}:
                raise ValueError('A person cannot be both an attendee and an apology.')
            quorum = form.get('quorum', 'Not recorded')
            if quorum not in QUORUM:
                raise ValueError('Select a valid quoracy status.')
            patch = {'summary': text(form, 'summary', 'Meeting discussion summary', 8000),
                'key_topics': lines(text(form, 'key_topics', 'Key topics', 6000), 'Key topics', 40),
                'decisions': text(form, 'decisions', 'Decisions / outcomes', 6000), 'attendees': attendees,
                'apologies': apologies, 'quorum': quorum, 'actions_reviewed': form.get('actions_reviewed') == 'yes'}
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
    app.context_processor(lambda: {'can_manage_meetings': can_manage()})
    bp = Blueprint('meetings', __name__)

    def private(handler):
        @protected
        @wraps(handler)
        def checked(*args, **kwargs):
            if not can_manage():
                abort(403)
            return handler(*args, **kwargs)
        return checked

    def render(screen, **kwargs):
        people = list(db.users.find({'status': {'$in': ['active', 'invited', 'pending']}}, {'name': 1, 'email': 1}).sort('name', 1))
        return page('meetings', meeting_screen=screen, title=kwargs.pop('title', 'Meetings'),
            meeting_statuses=STATUSES, quorum_options=QUORUM, people=people,
            forums=list(db.planning_lookups.find({'kind': 'forum'}).sort('name', 1)),
            periods=list(db.planning_periods.find().sort('start', -1)), uk_datetime=lambda value: value.astimezone(UK).strftime('%d %b %Y, %H:%M %Z'),
            **kwargs)

    @bp.get('/planning/meetings')
    @private
    def index():
        criteria = service.scope()
        if request.args.get('forum_id'):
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
            criteria['meeting_date'] = {'$gte': period['start'], '$lte': period['end']}
        term = request.args.get('q', '').strip()[:120]
        if term:
            criteria['$or'] = [{key: {'$regex': re.escape(term), '$options': 'i'}} for key in ('title', 'reference', 'forum_name', 'key_topics', 'agenda.title')]
        number = max(1, min(request.args.get('page', 1, type=int), 10000))
        rows = list(service.rows.find(criteria).sort('starts_at', -1).skip((number-1)*25).limit(26))
        all_rows = list(service.rows.find(service.scope(), {'status': 1, 'starts_at': 1}))
        actions = service.actions(all_rows)
        counts = {'upcoming': sum(row['status'] == 'Scheduled' and row['starts_at'] >= now() for row in all_rows),
            'drafts': sum(row['status'] == 'Held' for row in all_rows), 'open': sum(a['meeting_status'] != 'Complete' for a in actions),
            'late': sum(a['meeting_status'] == 'Late' for a in actions)}
        page_actions = service.actions(rows[:25])
        return render('index', meetings=rows[:25], counts=counts, page_number=number, more=len(rows)>25,
            action_counts={row['_id']: sum(a['source_meeting_id'] == row['_id'] and a['meeting_status'] != 'Complete' for a in page_actions) for row in rows[:25]})

    @bp.route('/planning/meetings/new', methods=['GET', 'POST'])
    @private
    def create():
        error = None
        token = request.form.get('creation_token') if request.method == 'POST' else service.token()
        selected = db.planning_lookups.find_one({'_id': request.args.get('forum_id', ''), 'kind': 'forum'}) or {}
        values = request.form if request.method == 'POST' else {'forum_id': selected.get('_id', ''), 'duration': 60,
            'chaired_by': 'chair', 'chair_contact': selected.get('chair_email', ''), 'deputy_contact': selected.get('deputy_email', '')}
        if request.method == 'POST':
            try:
                row = service.create(request.form)
                flash('Meeting scheduled.')
                return redirect(url_for('meetings.detail', mid=row['_id']), 303)
            except ValueError as exc:
                error = str(exc)
        return render('create', title='Schedule meeting', values=values, creation_token=token, error=error), 400 if error else 200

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
            gaps=service.gaps(row), editable=row['status'] not in ('Confirmed', 'Cancelled'),
            values=row, error=error), 400 if error else 200

    def report_data():
        pid = request.args.get('period_id')
        day = now().astimezone(UK).date().isoformat()
        period = db.planning_periods.find_one({'_id': pid}) if pid else db.planning_periods.find_one({'start': {'$lte': day}, 'end': {'$gte': day}})
        if not period:
            abort(400)
        criteria = service.scope()
        if request.args.get('forum_id'):
            criteria['forum_id'] = request.args['forum_id']
        rows = list(service.rows.find({**criteria, 'meeting_date': {'$gte': period['start'], '$lte': period['end']}}).sort('starts_at', 1))
        previous = list(service.rows.find({**criteria, 'meeting_date': {'$lt': period['start']}}))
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
            'Meeting outcomes': [['Period', 'Reference', 'Forum', 'Title', 'Meeting date', 'UK start time', 'Status', 'Chair', 'Deputy', 'Chaired by',
                'Discussion summary', 'Key topics', 'Decisions / outcomes', 'Attendees', 'Apologies', 'Quoracy', 'Governance gaps', 'Agenda item count', 'Action references']],
            'Actions': [['Period', 'Reference', 'Meeting', 'Title', 'Owner', 'Due date', 'Current status', 'Completed at (UTC)', 'Carried forward']],
            'Governance summary': [['Period', 'Meetings scheduled', 'Held', 'Minutes confirmed', 'Cancelled', 'Open actions now', 'Late actions now', 'Actions completed in period', 'Generated at (UTC)']],
            'Agenda discussions': [['Period', 'Meeting', 'Forum', 'Meeting date', 'Item', 'Key topic', 'Agenda title', 'Presenter', 'Discussion', 'Outcome / decision']],
        }
        for row in rows:
            sheets['Meeting outcomes'].append([period['name'], row['reference'], row['forum_name'], row['title'], row['meeting_date'], row['start_time'],
                row['status'], row['chair_name'], row['deputy_name'], row.get(row['chaired_by'] + '_name'), row['summary'],
                '\n'.join(dict.fromkeys(row['key_topics'] + [item['title'] for item in row['agenda'] if item['key_topic']])), row['decisions'],
                '\n'.join(row['attendees']), '\n'.join(row['apologies']), row['quorum'], '\n'.join(row['gaps']),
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
