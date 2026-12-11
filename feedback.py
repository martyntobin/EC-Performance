"""Public feedback and a separately authorised staff inbox.

Feedback never grants a planning account. Private conversation capabilities are
case-scoped, kept out of URLs sent to the server, and revocable by staff.
"""
import hashlib
import hmac
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from bson import ObjectId
from flask import (Blueprint, abort, current_app, flash, g, redirect,
                   render_template, request, session, url_for)
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from werkzeug.exceptions import NotFound

from assignments import normalise_email
from headcodes import (compatibility_fields, decorate_services, form_rows,
                      operator_metadata, service_payload, stored_services)
from performance_regions import region_labels
from problem_statements import LDG_AREAS
from rail_locations import LOCATION_FIELDS, location_payload, search_locations
from scoring import CLOSED_STATUSES, is_closed
import feedback_mail
import feedback_attachments

STATUSES = ('Received', 'Investigating', 'Reviewed', 'Awaiting further information', 'Closed')
CONVERSIONS = {'plan': 'Plan', 'risk': 'Risk', 'opportunity': 'Problem statement', 'action': 'Action'}
PUBLIC_ENDPOINTS = {'feedback.submit', 'feedback.track', 'feedback.unlock', 'feedback.leave',
                    'feedback.rail_location_search', 'feedback.public_attachment'}


def now():
    return datetime.now(timezone.utc)


def can_manage(user=None):
    user = user if user is not None else getattr(g, 'user', None)
    return bool(user and user.get('status') == 'active' and user.get('role') in ('admin', 'member') and
                user.get('performance_feedback_approval'))


def is_public_host():
    origin = current_app.config.get('FEEDBACK_BASE_URL', '')
    return bool(origin and request.host.split(':')[0].lower() == urlsplit(origin).hostname)


def required(form, key, label, maximum):
    value = form.get(key, '').strip()
    if not value or len(value) > maximum:
        raise ValueError(f'{label} is required and must be no longer than {maximum:,} characters.')
    return value


def feedback_geography(case):
    """Use planning fields; retain earlier free-text feedback without inventing a pin."""
    values = {key: case[key] for key in LOCATION_FIELDS if key in case}
    if not values and case.get('location'):
        values = {'location_detail': case['location'], 'location_mode': 'manual'}
    return {**values, 'ldg_area': case.get('ldg_area', ''),
            **compatibility_fields(stored_services(case))}


def submitter_name(case):
    return case.get('name') or ('Name not provided' if case.get('email') else 'Anonymous submitter')


def response_due(case):
    return case.get('response_due_date') or ((case.get('received_at') or case['created']).astimezone(ZoneInfo('Europe/London')).date()+timedelta(days=7)).isoformat()


class Feedback:
    def __init__(self, app, db):
        self.app, self.db = app, db
        self.cases, self.messages = db.feedback_cases, db.feedback_messages
        self.cases.create_index('reference', unique=True)
        self.cases.create_index([('status', 1), ('updated', -1)])
        self.cases.create_index('linked_ids')
        self.messages.create_index([('feedback_id', 1), ('created', 1)])
        db.feedback_attachments.create_index([('feedback_id', 1), ('created', 1)])
        self.mail = db.feedback_mail
        self.mail.create_index([('feedback_id', 1), ('created', 1)])
        db.planning_records.create_index('feedback_ids')
        db.planning_records.create_index('source_feedback_id')
        for old, new in [('Acknowledged','Investigating'), ('Investigate','Investigating'), ('Awaiting further details','Awaiting further information')]:
            for case in self.cases.find({'status':old}, {'revision':1}):
                self.cases.update_one({'_id':case['_id'],'revision':case['revision'],'status':old},
                    {'$set':{'status':new,'updated':now()},'$inc':{'revision':1},'$push':{'history':{
                        'at':now(),'by':'system','name':'System','action':'Feedback status renamed',
                        'detail':old+' → '+new+'. Investigation workflow updated.'}}})

    def get(self, fid):
        case = self.cases.find_one({'_id': fid, 'deleted': {'$ne': True}})
        if not case:
            abort(404)
        return case

    def event(self, action, detail='', actor=None):
        actor = actor or getattr(g, 'user', None)
        return {'at': now(), 'action': action, 'detail': detail,
                'by': str(actor['_id']) if actor else 'submitter',
                'name': actor['name'] if actor else 'Submitter'}

    def update(self, case, patch, event, notification=None):
        pushes = {'history': event}
        if notification:
            pushes['notifications'] = notification
        if not self.cases.update_one({'_id': case['_id'], 'revision': case['revision'], 'deleted': {'$ne': True}},
                {'$set': {**patch, 'updated': now()}, '$inc': {'revision': 1},
                 '$push': pushes}).matched_count:
            abort(409)

    def publish_reply(self, case, message, mode):
        if mode not in ('email', 'portal'):
            abort(400)
        if mode == 'email' and (not feedback_mail.ready(self.app.config) or not feedback_mail.opted_in(case)):
            abort(409)
        if message['delivery'] != 'draft':
            return
        attachments = feedback_attachments.email_files(self.db, case['_id'], message.get('attachments', [])) if mode=='email' else []
        claimed = self.messages.find_one_and_update({'_id': message['_id'], 'delivery': 'draft'},
            {'$set': {'delivery': 'sending' if mode=='email' else 'published', 'visibility': 'public',
                      'sent_at': now(), 'sent_by': str(g.user['_id'])}}, return_document=ReturnDocument.AFTER)
        if not claimed:
            return
        self.cases.update_one({'_id': case['_id']}, {'$set': {'access_expires': now()+timedelta(days=180), 'updated': now()},
            '$inc': {'revision': 1}, '$push': {'history': self.event('Response published',
                ('Email notification requested.' if mode=='email' else 'Published to private conversation; no email sent.')+
                (f" {len(message['attachments'])} attachment(s)." if message.get('attachments') else ''))}})
        if mode == 'email':
            result = feedback_mail.send_reply(self.app.config, case, claimed, self.link(case), attachments=attachments)
            self.messages.update_one({'_id': message['_id'], 'delivery': 'sending'}, {'$set': {
                'delivery': result['status'], 'provider_id': result.get('provider_id', ''),
                'failure_reason': result.get('failure_reason', ''), 'http_status': result.get('http_status')}})

    def finish_events(self, case):
        # Persisted allocation intent allows a later request to repair an
        # interrupted action creation without duplicating the action or email.
        case = self.get(case['_id'])
        if case.get('pending_review_assignment'):
            self.sync_review_action(case)
            case = self.get(case['_id'])
        for notification in case.get('notifications', []):
            self.mail.update_one({'_id': notification['id']}, {'$setOnInsert': {
                'feedback_id': case['_id'], 'kind': notification['kind'],
                'created': notification['at'], 'status': 'pending', 'attempt_count':0}}, upsert=True)
            if notification['kind']=='allocation' and notification.get('owner_id') != case.get('assigned_to'):
                self.mail.update_one({'_id':notification['id'],'status':'pending'}, {'$set':{'status':'superseded'}})
                continue
            claimed = self.mail.find_one_and_update({'_id': notification['id'], 'status': 'pending'},
                {'$set': {'status': 'sending', 'attempted_at': now()}, '$inc':{'attempt_count':1}}, return_document=ReturnDocument.AFTER)
            if not claimed:
                continue
            result = feedback_mail.send_notification(self.app.config, case, notification, self.link(case))
            self.mail.update_one({'_id': notification['id'], 'status': 'sending'}, {'$set': {
                'status': result['status'], 'provider_id': result.get('provider_id',''), 'finished_at': now(),
                'failure_reason':result.get('failure_reason',''), 'http_status':result.get('http_status')}})
        return case

    def token(self, case):
        value = f"feedback-private/{case['_id']}/{case['access_version']}"
        signature = hmac.new(self.app.secret_key.encode(), value.encode(), hashlib.sha256).hexdigest()
        return case['_id'] + '.' + signature

    def link(self, case):
        return self.app.config['FEEDBACK_BASE_URL'].rstrip('/') + '/feedback/track#' + self.token(case)

    def private_case(self):
        access = session.get('feedback_access', {})
        case = self.cases.find_one({'_id': access.get('id'), 'access_version': access.get('version'), 'deleted': {'$ne': True},
                                    'access_expires': {'$gt': now()}})
        return case

    def linked_query(self, fid):
        case = self.cases.find_one({'_id': fid}, {'linked_ids': 1}) or {}
        return {'$or': [{'source_feedback_id': fid}, {'feedback_ids': fid},
                        {'_id': {'$in': case.get('linked_ids', [])}}]}

    def linked(self, fid):
        return list(self.db.planning_records.find(self.linked_query(fid),
            {'reference': 1, 'kind': 1, 'title': 1, 'status': 1, 'owner_id': 1,
             'owner_email': 1, 'due_date': 1, 'archived': 1, 'feedback_review':1,
             'source_feedback_id': 1}).sort('created', 1))

    def outstanding_actions(self, fid):
        # Archiving does not complete an action; it must still block closure.
        return list(self.db.planning_records.find(
            {**self.linked_query(fid), 'kind': 'action', 'status': {'$nin': list(CLOSED_STATUSES)}},
            {'reference': 1, 'title': 1}).sort('created', 1))

    def reopen_for_action(self, record):
        """Keep a concurrent action creation/reopening from leaving closed feedback with open work."""
        if record.get('kind') != 'action' or is_closed(record):
            return
        identities = list(record.get('feedback_ids', []))
        if record.get('source_feedback_id'): identities.append(record['source_feedback_id'])
        self.cases.update_many({'$or': [{'_id': {'$in': identities}}, {'linked_ids': record['_id']}],
                               'status': 'Closed', 'deleted': {'$ne': True}},
            {'$set': {'status': 'Investigating', 'updated': now()}, '$inc': {'revision': 1},
             '$push': {'history': self.event('Feedback reopened',
                'An outstanding linked action requires follow-up: '+record.get('reference', record['_id']))}})

    def record_link(self, case, record, *, created=True):
        # Deterministic event identity makes repairing a partial conversion safe.
        update = {'$addToSet': {'feedback_ids': case['_id']}}
        if not created:
            when = now()
            update.update({'$set': {'updated': when}, '$inc': {'revision': 1}, '$push': {'history': {
                'at': when, 'by': str(g.user['_id']), 'name': g.user['name'], 'action': 'Feedback linked',
                'before': {}, 'after': {'feedback_reference': case['reference']},
                'message': 'Linked to feedback '+case['reference']+'.'}}})
        self.db.planning_records.update_one({'_id': record['_id'], 'feedback_ids': {'$ne': case['_id']}}, update)
        self.cases.update_one({'_id': case['_id'], 'linked_ids': {'$ne': record['_id']}},
            {'$addToSet': {'linked_ids': record['_id']}, '$set': {'updated': now()},
             '$inc': {'revision': 1}, '$push': {'history': self.event('Linked record created' if created else 'Existing record linked',
                 f"{CONVERSIONS[record['kind']]} {record.get('reference',record['_id'])}: {record['title']}")}})
        self.cases.update_one({'_id': case['_id'], 'status': 'Received'},
            {'$set': {'status': 'Investigating', 'updated': now()}, '$inc': {'revision': 1},
             '$push': {'history': self.event('Status changed', 'Received → Investigating; follow-up work assigned.')}})
        self.reopen_for_action(record)


def register_feedback(app, db, protected, page, visitor_limit, throttle):
    service = Feedback(app, db)
    app.extensions['feedback'] = service
    app.context_processor(lambda: {'can_manage_feedback': can_manage()})
    bp = Blueprint('feedback', __name__)

    def staff(handler):
        @wraps(handler)
        @protected
        def checked(*args, **kwargs):
            if not can_manage():
                abort(403)
            return handler(*args, **kwargs)
        return checked

    def staff_page(screen, **kwargs):
        if kwargs.get('case'):
            kwargs.update(geography_context(kwargs['case']))
        return page('feedback', title=kwargs.pop('title', 'Feedback'), feedback_screen=screen,
                    statuses=STATUSES, conversion_types=CONVERSIONS, ldg_areas=LDG_AREAS,
                    email_ready=feedback_mail.ready(app.config) and feedback_mail.opted_in(kwargs.get('case', {})),
                    attachment_accept=feedback_attachments.ACCEPT, attachment_help=feedback_attachments.HELP,
                    submitter_name=submitter_name, **kwargs)

    def public_page(screen, **kwargs):
        kwargs['show_performance_region'] = False
        kwargs.update(attachment_accept=feedback_attachments.ACCEPT, attachment_help=feedback_attachments.HELP)
        if screen == 'form':
            kwargs.update(values=request.form,
                headcode_form_rows=form_rows,
                headcode_operators=[operator_metadata(u) for u in db.org_units.find(
                    {'kind': 'organisation', 'active': True}, {'name': 1, 'active': 1}).sort('name', 1)],
                location_search_url=url_for('feedback.rail_location_search'),
                location_help_text='Search the GB rail directory and select a location, or add a manual location / map pin. Leave blank if it does not apply.',
                headcode_help_text='Add one headcode and its train operator per row. Selected operators show their TOC code. Leave blank if it does not apply.')
        elif kwargs.get('case'):
            kwargs.update(geography_context(kwargs['case']))
            kwargs['response_due_display'] = datetime.fromisoformat(response_due(kwargs['case'])).strftime('%d %b %Y')
        response = app.make_response(render_template('feedback_public.html', screen=screen, **kwargs))
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def geography_context(case):
        values = feedback_geography(case)
        units = {u['_id']: u for u in db.org_units.find({'kind': 'organisation'}, {'name': 1})}
        return {'feedback_location': {**values, **decorate_services(values, units)},
                'feedback_regions': region_labels(db)}

    def submission_token(*, fresh=False):
        # Retain a small, signed-session allowlist for open tabs and POST retries.
        # The current token alone used to bind every later form to the first case.
        current = session.get('feedback_submission')
        issued = list(session.get('feedback_submissions', []))
        if current and current not in issued:
            issued.append(current)  # Accept forms opened before this change.
        token = uuid.uuid4().hex if fresh or not current else current
        if token not in issued:
            issued.append(token)
        session['feedback_submission'] = token
        session['feedback_submissions'] = issued[-8:]
        return token

    def recover_submission():
        # A rejected POST must never save a case. Re-render the submitted values
        # with fresh form credentials so the user can review and submit again.
        visitor_limit('feedback-form-refresh', 30)
        token = submission_token(fresh=True)
        attachment_notice = ' Please select your attachments again.' if any(
            file.filename for file in request.files.getlist('attachments')) else ''
        return public_page('form', submission=token,
            error='Your feedback has not been submitted. The form has been refreshed and your entries are still below. Please check them and press Submit feedback again.'+attachment_notice), 400

    @bp.errorhandler(413)
    def upload_too_large(error):
        if request.endpoint in ('feedback.review', 'feedback.prepare_reply'):
            return_url = url_for('feedback.detail', fid=request.view_args['fid'])
        elif request.endpoint == 'feedback.manual':
            return_url = url_for('feedback.manual')
        else:
            return_url = url_for('feedback.track' if request.endpoint=='feedback.track' else 'feedback.submit')
        return public_page('upload_error', return_url=return_url), 413

    @bp.get('/feedback/rail-locations')
    def rail_location_search():
        if not app.config.get('FEEDBACK_PUBLIC_ENABLED'):
            abort(404)
        visitor_limit('feedback-location-search', 600)
        # Only the public reference catalogue; never planning records or user data.
        return {'locations': search_locations(request.args.get('q', '')), 'source_date': '2025-12-01'}

    @bp.route('/feedback', methods=['GET', 'POST'])
    def submit():
        if not app.config.get('FEEDBACK_PUBLIC_ENABLED'):
            abort(404)
        error = None
        token = submission_token()
        if request.method == 'GET' and (request.args.get('new') == '1' or
                service.cases.find_one({'_id': token}, {'_id': 1})):
            # A blank form must represent new feedback, even if the earlier case
            # was closed or deleted. POST retries still use their original token.
            token = submission_token(fresh=True)
        if request.method == 'POST':
            visitor_limit('feedback-submit', 12,)
            if request.form.get('website'):
                abort(400)
            token = request.form.get('submission', '')
            if token not in session['feedback_submissions']:
                return recover_submission()
            try:
                response_requested = request.form.get('response_requested') == 'yes'
                name = request.form.get('name', '').strip()
                email = request.form.get('email', '').strip()
                if response_requested:
                    name = required(request.form, 'name', 'Your name', 120)
                    email = required(request.form, 'email', 'Email address', 254)
                if len(name) > 120:
                    raise ValueError('Keep your name within 120 characters.')
                if len(email) > 254:
                    raise ValueError('Keep your email address within 254 characters.')
                if email:
                    email = normalise_email(email)
                data = {'name': name, 'email': email, 'response_requested': response_requested,
                        'title': required(request.form, 'title', 'Subject', 200),
                        'body': required(request.form, 'body', 'Feedback', 5000),
                        'organisation': '', 'ldg_area': ''}
                location_form = request.form.copy()
                if 'location_mode' not in location_form and location_form.get('location'):
                    # A form opened before this release can still be submitted.
                    location_form['location_mode'] = 'manual'
                    location_form['location_detail'] = location_form['location']
                data.update(**location_payload(location_form),
                            **service_payload(request.form, {}, db.org_units))
                existing = service.cases.find_one({'_id': token})
                if existing and existing.get('deleted'):
                    return recover_submission()
                if not existing:
                    uploads = feedback_attachments.validate_uploads(request.files.getlist('attachments'))
                    if email:
                        throttle('feedback-address', email, 5, window=3600)
                    number = db.planning_counters.find_one_and_update({'_id': 'feedback-reference'},
                        {'$inc': {'value': 1}}, upsert=True, return_document=ReturnDocument.AFTER)['value']
                    received = now()
                    due = response_due({'created':received})
                    notifications = [{'id': token+'-acknowledgement', 'kind':'acknowledgement',
                        'at':received, 'due_date':due}] if feedback_mail.opted_in(data) else []
                    attachments = feedback_attachments.save_uploads(db, token, 'submission', uploads, received)
                    case = {'_id': token, 'reference': f'F{number:04d}', **data, 'status': 'Received',
                            'created': received, 'updated': received, 'revision': 1, 'assigned_to': '',
                            'response_due_date':due, 'notifications':notifications,
                            'access_version': secrets.token_hex(16), 'access_expires': now()+timedelta(days=180),
                            'linked_ids': [], 'attachments': attachments,
                            'history': [service.event('Feedback received',
                                f'{len(attachments)} attachment(s) received.' if attachments else '')]}
                    try:
                        service.cases.insert_one(case)
                    except DuplicateKeyError:
                        pass  # The same browser submission has already been saved.
                try:
                    case = service.finish_events(service.get(token))
                except NotFound:
                    # A manager may have deleted the case during this request.
                    return recover_submission()
                session['feedback_access'] = {'id': token, 'version': case['access_version']}
                return redirect(url_for('feedback.track', received='1'), 303)
            except ValueError as exc:
                error = str(exc)
        return public_page('form', error=error, submission=token), (400 if error else 200)

    @bp.post('/feedback/unlock')
    def unlock():
        visitor_limit('feedback-unlock', 30)
        token = request.form.get('token', '')
        case = service.cases.find_one({'_id': token.split('.')[0], 'access_expires': {'$gt': now()}, 'deleted': {'$ne': True}})
        if not case or not hmac.compare_digest(token, service.token(case)):
            return public_page('unlock', error='This private link is unavailable or has expired.'), 400
        session['feedback_access'] = {'id': case['_id'], 'version': case['access_version']}
        return redirect(url_for('feedback.track'), 303)

    @bp.route('/feedback/track', methods=['GET', 'POST'])
    def track():
        case = service.private_case()
        if not case:
            return public_page('unlock')
        error = None
        if request.method == 'POST':
            visitor_limit('feedback-followup', 20)
            throttle('feedback-thread', case['_id'], 10, window=3600)
            try:
                body = required(request.form, 'body', 'Further details', 5000)
                mid = request.form.get('message_id', '')
                if not re.fullmatch(r'[a-f0-9]{32}', mid): abort(400)
                identity = case['_id']+'-submitter-'+mid
                existing = service.messages.find_one({'_id': identity}, {'_id': 1})
                attachments = [] if existing else feedback_attachments.save_uploads(db, case['_id'], mid,
                    feedback_attachments.validate_uploads(request.files.getlist('attachments')), now())
                saved = service.messages.update_one({'_id': identity}, {'$setOnInsert': {
                    'feedback_id': case['_id'], 'kind': 'submitter', 'visibility': 'public',
                    'body': body, 'created': now(), 'name': case['name'], 'attachments': attachments}}, upsert=True)
                # Status remains explicit; each manager's unread state is held on the messages.
                if saved.upserted_id:
                    service.cases.update_one({'_id': case['_id']}, {'$set': {'new_details': True, 'updated': now()},
                        '$inc': {'revision': 1}, '$push': {'history': service.event('Further details received',
                            f'{len(attachments)} attachment(s) received.' if attachments else 'Further details added by the submitter.')}})
                flash('Your additional details have been saved.')
                return redirect(url_for('feedback.track'), 303)
            except ValueError as exc:
                error = str(exc)
        messages = list(service.messages.find({'feedback_id': case['_id'], 'visibility': 'public'}).sort('created', 1))
        acknowledgement = service.mail.find_one({'_id':case['_id']+'-acknowledgement'})
        return public_page('thread', case=case, messages=messages, acknowledgement=acknowledgement,
                           message_id=uuid.uuid4().hex, error=error), (400 if error else 200)

    @bp.get('/feedback/attachments/<aid>')
    def public_attachment(aid):
        if not app.config.get('FEEDBACK_PUBLIC_ENABLED'):
            abort(404)
        visitor_limit('feedback-download', 120)
        case = service.private_case()
        if not case:
            abort(404)
        return feedback_attachments.download(db, case, aid)

    @bp.get('/planning/feedback/<fid>/attachments/<aid>')
    @staff
    def staff_attachment(fid, aid):
        return feedback_attachments.download(db, service.get(fid), aid, staff=True)

    @bp.post('/feedback/leave')
    def leave():
        session.pop('feedback_access', None)
        return redirect(url_for('feedback.submit', new='1'), 303)

    @bp.get('/planning/feedback')
    @staff
    def inbox():
        query = {'deleted': {'$ne': True}}
        status = request.args.get('status', 'open')
        if status not in ('open', '', *STATUSES): status = 'open'
        if status == 'open': query['status'] = {'$ne': 'Closed'}
        elif status in STATUSES: query['status'] = status
        if request.args.get('mine') == '1': query['assigned_to'] = str(g.user['_id'])
        search = request.args.get('q', '').strip()[:150]
        if search:
            query['$or'] = [{key: {'$regex': re.escape(search), '$options': 'i'}}
                            for key in ('reference', 'title', 'name')]
        try: page_number = max(1, min(int(request.args.get('page', '1')), 10000))
        except ValueError: abort(400)
        rows = list(service.cases.find(query, {'body': 0, 'history': 0, 'access_version': 0})
                    .sort('updated', -1).skip((page_number-1)*30).limit(31))
        unread_cases = set(service.messages.distinct('feedback_id', {
            'feedback_id': {'$in': [case['_id'] for case in rows[:30]]},
            'kind': 'submitter', 'visibility': 'public', 'read_by': {'$ne': str(g.user['_id'])}}))
        names = {str(p['_id']): p['name'] for p in db.users.find({}, {'name': 1})}
        return staff_page('inbox', cases=rows[:30], more=len(rows)>30, page_number=page_number,
                          counts={s: service.cases.count_documents({'status': s, 'deleted': {'$ne': True}}) for s in STATUSES}, names=names,
                          unread_cases=unread_cases, status_filter=status)

    @bp.post('/planning/feedback/<fid>/conversation/read')
    @staff
    def read_conversation(fid):
        service.get(fid)
        message_ids = request.form.getlist('message_id')
        if not message_ids or len(message_ids)>5000 or any(len(mid)>128 for mid in message_ids):
            abort(400)
        uid = str(g.user['_id'])
        query = {'feedback_id': fid, 'kind': 'submitter', 'visibility': 'public'}
        # A later arrival must stay unread: acknowledge only messages rendered in
        # this conversation, and only for the manager who opened it.
        service.messages.update_many({**query, '_id': {'$in': message_ids}}, {'$addToSet': {'read_by': uid}})
        if request.accept_mimetypes.best == 'application/json':
            return {'unread': bool(service.messages.find_one({**query, 'read_by': {'$ne': uid}}, {'_id': 1}))}
        return redirect(url_for('feedback.detail', fid=fid)+'#feedback-conversation', 303)

    @bp.route('/planning/feedback/<fid>', methods=['GET', 'POST'])
    @staff
    def detail(fid):
        deleted = service.cases.find_one({'_id':fid, 'deleted':True}, {'reference':1,'deleted_at':1})
        if deleted:
            if request.method != 'GET': abort(404)
            return staff_page('deleted', title=deleted['reference'], deleted_at=deleted['deleted_at'], linked=service.linked(fid))
        case = service.finish_events(service.get(fid))
        error = None
        if request.method == 'POST':
            try:
                if request.form.get('revision') != str(case['revision']): abort(409)
                action = request.form.get('action')
                if action == 'stage':
                    status = request.form.get('status')
                    if status not in STATUSES: raise ValueError('Choose a feedback status.')
                    if status in ('Reviewed','Closed') and not (status=='Closed' and case['status']=='Closed'):
                        return redirect(url_for('feedback.review',fid=fid,
                            disposition='close' if status=='Closed' else 'open'),303)
                    if status != case['status']:
                        service.update(case, {'status':status}, service.event('Status changed', f"{case['status']} → {status}"))
                        flash('Feedback status updated.')
                    else:
                        flash(f"Feedback is already {status}.")
                    return redirect(url_for('feedback.detail',fid=fid),303)
                elif action == 'status':
                    status = request.form.get('status')
                    if status not in STATUSES: raise ValueError('Choose a feedback status.')
                    assignee = request.form.get('assigned_to', '')
                    person = db.users.find_one({'_id': ObjectId(assignee), 'status': 'active'}) if ObjectId.is_valid(assignee) else None
                    if assignee and (not person or not can_manage(person)): raise ValueError('Choose a feedback owner.')
                    if person and assignee != case.get('assigned_to','') and status == 'Received':
                        status = 'Investigating'
                    area = request.form.get('ldg_area', case.get('ldg_area', '')).strip()
                    if area and area not in LDG_AREAS:
                        raise ValueError('Choose a valid Performance Region.')
                    note = request.form.get('note', '').strip()
                    if len(note)>2000: raise ValueError('Keep the review note within 2,000 characters.')
                    review_target = status if status != case['status'] and status in ('Reviewed','Closed') else None
                    if review_target:
                        status = 'Investigating' if person and assignee != case.get('assigned_to','') and case['status']=='Received' else case['status']
                    detail = f"{case['status']} → {status}. Manager: {person['name'] if person else 'Unassigned'}. {note}"
                    previous_area = case.get('ldg_area', '')
                    if area != previous_area:
                        labels = region_labels(db)
                        detail += f" Performance Region: {labels.get(previous_area, previous_area or 'Unassigned')} → {labels.get(area, area or 'Unassigned')}."
                    patch = {'status': status, 'assigned_to': assignee, 'ldg_area': area, 'new_details': False}
                    notification = None
                    if assignee != case.get('assigned_to',''):
                        assignment_id = fid+'-allocation-'+str(case['revision']+1)
                        action_values = service.prepare_review_action({**case, 'ldg_area':area}, person) if person else None
                        patch['pending_review_assignment'] = {'id':assignment_id, 'sequence':case['revision']+1,
                            'values':action_values, 'at':now(), 'by':str(g.user['_id']), 'name':g.user['name']}
                        patch['response_due_date'] = response_due(case)
                        if person and feedback_mail.opted_in(case):
                            notification = {'id':assignment_id,'kind':'allocation','owner_name':person['name'],'owner_id':assignee,
                                'at':now(),'due_date':response_due(case)}
                        detail += f" Feedback owner: {person['name'] if person else 'Unassigned'}. Review action synchronised."
                    event = service.event('Status / review updated', detail)
                    if area != previous_area:
                        event.update(before={'ldg_area': previous_area}, after={'ldg_area': area})
                    service.update(case, patch, event, notification)
                    service.finish_events(case)
                elif action == 'note':
                    body = required(request.form, 'body', 'Internal note', 5000)
                    service.update(case, {}, service.event('Internal note', body))
                elif action == 'rotate':
                    service.update(case, {'access_version': secrets.token_hex(16), 'access_expires': now()+timedelta(days=180)},
                                   service.event('Private link replaced', 'Earlier links and submitter sessions no longer work.'))
                else: abort(400)
                if action=='status' and review_target:
                    return redirect(url_for('feedback.review', fid=fid, disposition='close' if review_target=='Closed' else 'open'), 303)
                flash('Feedback updated.')
                return redirect(url_for('feedback.detail', fid=fid), 303)
            except ValueError as exc:
                error = str(exc)
        managers = [p for p in db.users.find({'status': 'active'}, {'name':1,'status':1,'role':1,'owner':1,'performance_feedback_approval':1}).sort('name', 1) if can_manage(p)]
        linked = service.linked(fid)
        names = {str(p['_id']):p['name'] for p in db.users.find({}, {'name':1})}
        notifications = list(service.mail.find({'feedback_id':fid}))
        audit_entries = [{'kind':'change','at':e['at'],'event':e} for e in case.get('history',[])]
        audit_entries.extend({'kind':'email','at':n.get('finished_at') or n.get('attempted_at') or n['created'],
                              'notification':n} for n in notifications)
        audit_entries.sort(key=lambda entry:entry['at'].replace(tzinfo=timezone.utc) if entry['at'].tzinfo is None else entry['at'], reverse=True)
        messages = list(service.messages.find({'feedback_id': fid}).sort('created', 1))
        unread_messages = [m['_id'] for m in messages if m['kind']=='submitter' and m.get('visibility')=='public'
                           and str(g.user['_id']) not in m.get('read_by', [])]
        return staff_page('detail', title=case['reference'], case=case, managers=managers,
             messages=messages, unread_messages=unread_messages,
             linked=linked, linked_kinds={r['kind'] for r in linked if not r.get('feedback_review')}, names=names,
             outstanding_actions=service.outstanding_actions(fid),
             draft_id=uuid.uuid4().hex, response_due_date=response_due(case),
             response_due_display=datetime.fromisoformat(response_due(case)).strftime('%d %b %Y'),
             audit_entries=audit_entries, error=error), (400 if error else 200)

    @bp.route('/planning/feedback/<fid>/delete', methods=['GET', 'POST'])
    @staff
    def delete(fid):
        # Keep the audit and linked work. Deleted cases cannot be opened by
        # submitters, replied to, converted or used to send pending emails.
        case = service.get(fid)
        if request.method == 'POST':
            if request.form.get('confirm') != 'yes': abort(400)
            if request.form.get('revision') != str(case['revision']): abort(409)
            removed_at = now()
            result = service.cases.update_one({'_id':fid,'revision':case['revision'],'deleted':{'$ne':True}},
                {'$set':{'deleted':True,'deleted_at':removed_at,'deleted_by':str(g.user['_id']),
                         'updated':removed_at,'access_version':secrets.token_hex(16),'access_expires':removed_at},
                 '$unset':{'pending_review_assignment':''}, '$inc':{'revision':1},
                 '$push':{'history':service.event('Feedback deleted',
                    'Removed from the inbox; submitter access disabled. Linked work and audit retained.')}})
            if not result.matched_count: abort(409)
            service.mail.update_many({'feedback_id':fid,'status':'pending'}, {'$set':{'status':'cancelled'}})
            flash('Feedback deleted. Any linked actions, risks and problem statements have been kept.')
            return redirect(url_for('feedback.inbox'), 303)
        return staff_page('delete', title='Delete '+case['reference'], case=case, linked=service.linked(fid))

    @bp.route('/planning/feedback/<fid>/retry-acknowledgement', methods=['GET', 'POST'])
    @staff
    def retry_acknowledgement(fid):
        case = service.get(fid)
        notification = next((n for n in case.get('notifications',[]) if n['kind']=='acknowledgement'),None)
        delivery = service.mail.find_one({'_id':notification['id']}) if notification else None
        if not delivery: abort(404)
        if not feedback_mail.opted_in(case) or not feedback_mail.ready(app.config): abort(409)
        if delivery['status'] not in ('unconfirmed','disabled'):
            return redirect(url_for('feedback.detail',fid=fid),303)
        if request.method=='POST':
            if request.form.get('confirm')!='yes': abort(400)
            if request.form.get('attempt_count')!=str(delivery.get('attempt_count',1)): abort(409)
            query={'_id':delivery['_id'],'status':delivery['status'],
                   'attempt_count':delivery['attempt_count'] if 'attempt_count' in delivery else {'$exists':False}}
            claimed=service.mail.find_one_and_update(query, {'$set':{'status':'sending','attempted_at':now(),
                'attempt_count':delivery.get('attempt_count',1)+1,'retried_by':str(g.user['_id'])}},
                return_document=ReturnDocument.AFTER)
            if not claimed: abort(409)
            service.cases.update_one({'_id':fid,'deleted':{'$ne':True}}, {'$set':{'updated':now()},
                '$inc':{'revision':1},'$push':{'history':service.event('Acknowledgement retry requested',
                    'Confirmed retry to the saved submitter address; original response target retained.')}})
            # Reuse the original notification identity; never change the recipient
            # or create a batch of historical acknowledgements.
            result=feedback_mail.send_notification(app.config,case,notification,service.link(case))
            service.mail.update_one({'_id':delivery['_id'],'status':'sending'}, {'$set':{
                'status':result['status'],'provider_id':result.get('provider_id',''),'finished_at':now(),
                'failure_reason':result.get('failure_reason',''),'http_status':result.get('http_status')}})
            flash('Acknowledgement retry processed. Check the audit history for the email update.')
            return redirect(url_for('feedback.detail',fid=fid),303)
        return staff_page('retry_ack',title='Retry acknowledgement',case=case,delivery=delivery,
            response_due_display=datetime.fromisoformat(response_due(case)).strftime('%d %b %Y'))

    @bp.post('/planning/feedback/<fid>/reply')
    @staff
    def prepare_reply(fid):
        case = service.get(fid)
        body = request.form.get('body', '').strip()
        if not body or len(body)>5000: abort(400)
        mid = request.form.get('draft_id', '')
        if not re.fullmatch(r'[a-f0-9]{32}', mid): abort(400)
        identity = fid+'-reply-'+mid
        attachments = []
        if not service.messages.find_one({'_id': identity}, {'_id': 1}):
            try:
                attachments = feedback_attachments.save_uploads(db, fid, identity,
                    feedback_attachments.validate_uploads(request.files.getlist('attachments')), now())
            except ValueError as exc:
                return staff_page('reply_form', title='Prepare response', case=case,
                    draft_id=mid, error=str(exc)), 400
        service.messages.update_one({'_id': identity}, {'$setOnInsert': {
            'feedback_id': fid, 'kind': 'reply', 'visibility': 'draft', 'body': body,
            'attachments': attachments,
            'name': g.user['name'], 'by': str(g.user['_id']), 'created': now(), 'delivery': 'draft'}}, upsert=True)
        return redirect(url_for('feedback.reply', fid=fid, mid=fid+'-reply-'+mid), 303)

    @bp.route('/planning/feedback/<fid>/reply/<mid>', methods=['GET', 'POST'])
    @staff
    def reply(fid, mid):
        case = service.get(fid)
        message = service.messages.find_one({'_id': mid, 'feedback_id': fid, 'kind': 'reply'})
        if not message: abort(404)
        if request.method == 'POST':
            if request.form.get('confirm') != 'yes': abort(400)
            mode = request.form.get('mode')
            try:
                service.publish_reply(case, message, mode)
            except ValueError as exc:
                return staff_page('reply',title='Review response',case=case,message=message,error=str(exc)),400
            flash('Response published to the private conversation.' if mode=='portal' else 'Response saved. Check the notification status below; acceptance does not confirm inbox delivery.')
            return redirect(url_for('feedback.detail', fid=fid), 303)
        return staff_page('reply', title='Review response', case=case, message=message)

    @bp.route('/planning/feedback-access', methods=['GET', 'POST'])
    @protected
    def permissions():
        if not g.user.get('owner'): abort(403)
        if request.method == 'POST':
            uid = request.form.get('id', '')
            if not ObjectId.is_valid(uid): abort(400)
            target = db.users.find_one({'_id': ObjectId(uid), 'status': 'active', 'role': {'$in': ['member','admin']}})
            if not target: abort(400)
            enabled = request.form.get('enabled') == 'yes'
            db.users.update_one({'_id': target['_id']}, {'$set': {'performance_feedback_approval': enabled},
                '$push': {'profile_history': service.event('Performance feedback approval changed', 'Granted' if enabled else 'Removed')}})
            db.security_events.insert_one({'at': now(), 'action': 'Performance feedback approval changed', 'outcome': 'Succeeded',
                'actor': g.user['email'], 'actor_id': str(g.user['_id']), 'target': target['email'], 'target_id': uid,
                'before': {'performance_feedback_approval': bool(target.get('performance_feedback_approval'))}, 'after': {'performance_feedback_approval': enabled}})
            flash('Performance feedback approval updated. The change applies immediately.')
            return redirect(url_for('planning.config', section='people', id=uid), 303)
        return app.extensions['user_management'].render()

    from feedback_review import register_review
    register_review(bp, app, db, service, staff, staff_page)
    from feedback_links import register_links
    register_links(bp, db, service, staff)
    from feedback_manual import register_manual
    register_manual(bp, app, db, service, staff, staff_page)
    app.register_blueprint(bp)
    return recover_submission
