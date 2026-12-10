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

from bson import ObjectId
from flask import (Blueprint, abort, current_app, flash, g, redirect,
                   render_template, request, session, url_for)
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from assignments import normalise_email
from headcodes import (compatibility_fields, decorate_services, form_rows,
                      operator_metadata, service_payload, stored_services)
from performance_regions import region_labels
from problem_statements import LDG_AREAS
from rail_locations import LOCATION_FIELDS, location_payload, search_locations
import feedback_mail

STATUSES = ('Received', 'Acknowledged', 'Reviewed', 'Awaiting further details')
CONVERSIONS = {'action': 'Action', 'risk': 'Risk', 'opportunity': 'Problem statement'}
PUBLIC_ENDPOINTS = {'feedback.submit', 'feedback.track', 'feedback.unlock', 'feedback.leave',
                    'feedback.rail_location_search'}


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


class Feedback:
    def __init__(self, app, db):
        self.app, self.db = app, db
        self.cases, self.messages = db.feedback_cases, db.feedback_messages
        self.cases.create_index('reference', unique=True)
        self.cases.create_index([('status', 1), ('updated', -1)])
        self.messages.create_index([('feedback_id', 1), ('created', 1)])

    def get(self, fid):
        case = self.cases.find_one({'_id': fid})
        if not case:
            abort(404)
        return case

    def event(self, action, detail='', actor=None):
        actor = actor or getattr(g, 'user', None)
        return {'at': now(), 'action': action, 'detail': detail,
                'by': str(actor['_id']) if actor else 'submitter',
                'name': actor['name'] if actor else 'Submitter'}

    def update(self, case, patch, event):
        if not self.cases.update_one({'_id': case['_id'], 'revision': case['revision']},
                {'$set': {**patch, 'updated': now()}, '$inc': {'revision': 1},
                 '$push': {'history': event}}).matched_count:
            abort(409)

    def token(self, case):
        value = f"feedback-private/{case['_id']}/{case['access_version']}"
        signature = hmac.new(self.app.secret_key.encode(), value.encode(), hashlib.sha256).hexdigest()
        return case['_id'] + '.' + signature

    def link(self, case):
        return self.app.config['FEEDBACK_BASE_URL'].rstrip('/') + '/feedback/track#' + self.token(case)

    def private_case(self):
        access = session.get('feedback_access', {})
        case = self.cases.find_one({'_id': access.get('id'), 'access_version': access.get('version'),
                                    'access_expires': {'$gt': now()}})
        return case

    def linked(self, fid):
        return list(self.db.planning_records.find({'source_feedback_id': fid},
            {'reference': 1, 'kind': 1, 'title': 1, 'status': 1, 'owner_id': 1,
             'owner_email': 1, 'due_date': 1, 'archived': 1}).sort('created', 1))

    def record_link(self, case, record):
        # Deterministic event identity makes repairing a partial conversion safe.
        self.cases.update_one({'_id': case['_id'], 'linked_ids': {'$ne': record['_id']}},
            {'$addToSet': {'linked_ids': record['_id']}, '$set': {'updated': now()},
             '$inc': {'revision': 1}, '$push': {'history': self.event('Linked record created',
                 f"{CONVERSIONS[record['kind']]} {record['reference']}: {record['title']}")}})
        self.cases.update_one({'_id': case['_id'], 'status': 'Received'},
            {'$set': {'status': 'Acknowledged', 'updated': now()}, '$inc': {'revision': 1},
             '$push': {'history': self.event('Status changed', 'Received → Acknowledged; follow-up work assigned.')}})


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
                    email_ready=feedback_mail.ready(app.config) and bool(kwargs.get('case', {}).get('email')),
                    submitter_name=submitter_name, **kwargs)

    def public_page(screen, **kwargs):
        kwargs['show_performance_region'] = False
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
        response = app.make_response(render_template('feedback_public.html', screen=screen, **kwargs))
        response.headers['Referrer-Policy'] = 'same-origin'
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def geography_context(case):
        values = feedback_geography(case)
        units = {u['_id']: u for u in db.org_units.find({'kind': 'organisation'}, {'name': 1})}
        return {'feedback_location': {**values, **decorate_services(values, units)},
                'feedback_regions': region_labels(db)}

    def recover_submission():
        # A rejected POST must never save a case. Re-render the submitted values
        # with fresh form credentials so the user can review and submit again.
        visitor_limit('feedback-form-refresh', 30)
        token = session.get('feedback_submission') or uuid.uuid4().hex
        session['feedback_submission'] = token
        return public_page('form', submission=token,
            error='Your feedback has not been submitted. The form has been refreshed and your entries are still below. Please check them and press Submit feedback again.'), 400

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
        token = session.get('feedback_submission') or uuid.uuid4().hex
        session['feedback_submission'] = token
        if request.method == 'POST':
            visitor_limit('feedback-submit', 12,)
            if request.form.get('website'):
                abort(400)
            if request.form.get('submission') != token:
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
                if not existing:
                    if email:
                        throttle('feedback-address', email, 5, window=3600)
                    number = db.planning_counters.find_one_and_update({'_id': 'feedback-reference'},
                        {'$inc': {'value': 1}}, upsert=True, return_document=ReturnDocument.AFTER)['value']
                    case = {'_id': token, 'reference': f'F{number:04d}', **data, 'status': 'Received',
                            'created': now(), 'updated': now(), 'revision': 1, 'assigned_to': '',
                            'access_version': secrets.token_hex(16), 'access_expires': now()+timedelta(days=180),
                            'linked_ids': [], 'history': [service.event('Feedback received')]}
                    try:
                        service.cases.insert_one(case)
                    except DuplicateKeyError:
                        pass  # The same browser submission has already been saved.
                case = service.get(token)
                session['feedback_access'] = {'id': token, 'version': case['access_version']}
                return redirect(url_for('feedback.track', received='1'), 303)
            except ValueError as exc:
                error = str(exc)
        if request.args.get('new') == '1' and request.method == 'GET':
            token = uuid.uuid4().hex
            session['feedback_submission'] = token
        return public_page('form', error=error, submission=token), (400 if error else 200)

    @bp.post('/feedback/unlock')
    def unlock():
        visitor_limit('feedback-unlock', 30)
        token = request.form.get('token', '')
        case = service.cases.find_one({'_id': token.split('.')[0], 'access_expires': {'$gt': now()}})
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
                saved = service.messages.update_one({'_id': case['_id']+'-submitter-'+mid}, {'$setOnInsert': {
                    'feedback_id': case['_id'], 'kind': 'submitter', 'visibility': 'public',
                    'body': body, 'created': now(), 'name': case['name']}}, upsert=True)
                # Status remains explicit; new details are highlighted until a manager reviews them.
                if saved.upserted_id:
                    service.cases.update_one({'_id': case['_id']}, {'$set': {'new_details': True, 'updated': now()},
                                                                 '$inc': {'revision': 1}})
                flash('Your additional details have been saved.')
                return redirect(url_for('feedback.track'), 303)
            except ValueError as exc:
                error = str(exc)
        messages = list(service.messages.find({'feedback_id': case['_id'], 'visibility': 'public'}).sort('created', 1))
        return public_page('thread', case=case, messages=messages, private_link=service.link(case),
                           message_id=uuid.uuid4().hex, error=error), (400 if error else 200)

    @bp.post('/feedback/leave')
    def leave():
        session.pop('feedback_access', None)
        return redirect(url_for('feedback.submit', new='1'), 303)

    @bp.get('/planning/feedback')
    @staff
    def inbox():
        query = {}
        status = request.args.get('status', '')
        if status in STATUSES: query['status'] = status
        if request.args.get('mine') == '1': query['assigned_to'] = str(g.user['_id'])
        search = request.args.get('q', '').strip()[:150]
        if search:
            query['$or'] = [{key: {'$regex': re.escape(search), '$options': 'i'}}
                            for key in ('reference', 'title', 'name')]
        try: page_number = max(1, min(int(request.args.get('page', '1')), 10000))
        except ValueError: abort(400)
        rows = list(service.cases.find(query, {'body': 0, 'history': 0, 'access_version': 0})
                    .sort('updated', -1).skip((page_number-1)*30).limit(31))
        names = {str(p['_id']): p['name'] for p in db.users.find({}, {'name': 1})}
        return staff_page('inbox', cases=rows[:30], more=len(rows)>30, page_number=page_number,
                          counts={s: service.cases.count_documents({'status': s}) for s in STATUSES}, names=names)

    @bp.route('/planning/feedback/<fid>', methods=['GET', 'POST'])
    @staff
    def detail(fid):
        case = service.get(fid)
        error = None
        if request.method == 'POST':
            try:
                if request.form.get('revision') != str(case['revision']): abort(409)
                action = request.form.get('action')
                if action == 'status':
                    status = request.form.get('status')
                    if status not in STATUSES: raise ValueError('Choose a feedback status.')
                    assignee = request.form.get('assigned_to', '')
                    person = db.users.find_one({'_id': ObjectId(assignee), 'status': 'active'}) if ObjectId.is_valid(assignee) else None
                    if assignee and (not person or not can_manage(person)): raise ValueError('Choose a feedback manager.')
                    area = request.form.get('ldg_area', case.get('ldg_area', '')).strip()
                    if area and area not in LDG_AREAS:
                        raise ValueError('Choose a valid Performance Region.')
                    note = request.form.get('note', '').strip()
                    if len(note)>2000: raise ValueError('Keep the review note within 2,000 characters.')
                    if status == 'Reviewed' and case['status'] != status and not note:
                        raise ValueError('Add a review outcome before marking this feedback Reviewed.')
                    detail = f"{case['status']} → {status}. Manager: {person['name'] if person else 'Unassigned'}. {note}"
                    previous_area = case.get('ldg_area', '')
                    if area != previous_area:
                        labels = region_labels(db)
                        detail += f" Performance Region: {labels.get(previous_area, previous_area or 'Unassigned')} → {labels.get(area, area or 'Unassigned')}."
                    event = service.event('Status / review updated', detail)
                    if area != previous_area:
                        event.update(before={'ldg_area': previous_area}, after={'ldg_area': area})
                    service.update(case, {'status': status, 'assigned_to': assignee, 'ldg_area': area,
                                          'new_details': False}, event)
                elif action == 'note':
                    body = required(request.form, 'body', 'Internal note', 5000)
                    service.update(case, {}, service.event('Internal note', body))
                elif action == 'rotate':
                    service.update(case, {'access_version': secrets.token_hex(16), 'access_expires': now()+timedelta(days=180)},
                                   service.event('Private link replaced', 'Earlier links and submitter sessions no longer work.'))
                else: abort(400)
                flash('Feedback updated.')
                return redirect(url_for('feedback.detail', fid=fid), 303)
            except ValueError as exc:
                error = str(exc)
        managers = [p for p in db.users.find({'status': 'active'}, {'name':1,'status':1,'role':1,'owner':1,'performance_feedback_approval':1}).sort('name', 1) if can_manage(p)]
        linked = service.linked(fid)
        names = {str(p['_id']):p['name'] for p in db.users.find({}, {'name':1})}
        return staff_page('detail', title=case['reference'], case=case, managers=managers,
             messages=list(service.messages.find({'feedback_id': fid}).sort('created', 1)),
             linked=linked, linked_kinds={r['kind'] for r in linked}, names=names,
             draft_id=uuid.uuid4().hex, private_link=service.link(case), error=error), (400 if error else 200)

    @bp.post('/planning/feedback/<fid>/reply')
    @staff
    def prepare_reply(fid):
        case = service.get(fid)
        body = request.form.get('body', '').strip()
        if not body or len(body)>5000: abort(400)
        mid = request.form.get('draft_id', '')
        if not re.fullmatch(r'[a-f0-9]{32}', mid): abort(400)
        service.messages.update_one({'_id': fid+'-reply-'+mid}, {'$setOnInsert': {
            'feedback_id': fid, 'kind': 'reply', 'visibility': 'draft', 'body': body,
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
            if mode not in ('email', 'portal'): abort(400)
            if mode == 'email' and (not feedback_mail.ready(app.config) or not case.get('email')): abort(409)
            # Do not silently retry ambiguous provider requests: no duplicate notifications.
            claimed = service.messages.find_one_and_update({'_id': mid, 'delivery': 'draft'},
                {'$set': {'delivery': 'sending' if mode=='email' else 'published', 'visibility': 'public',
                          'sent_at': now(), 'sent_by': str(g.user['_id'])}}, return_document=ReturnDocument.AFTER)
            if claimed:
                service.cases.update_one({'_id': fid}, {'$set': {'access_expires': now()+timedelta(days=180), 'updated': now()},
                    '$inc': {'revision': 1}, '$push': {'history': service.event('Response published',
                    'Email notification requested.' if mode=='email' else 'Published to private conversation; no email sent.')}})
                if mode == 'email':
                    result = feedback_mail.send_reply(app.config, case, claimed, service.link(case))
                    service.messages.update_one({'_id': mid, 'delivery': 'sending'}, {'$set': {'delivery': result['status'],
                        'provider_id': result.get('provider_id', '')}})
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
            return redirect(url_for('feedback.permissions'), 303)
        return staff_page('permissions', title='Performance feedback approval',
                          people=list(db.users.find({'status': 'active', 'role': {'$in': ['member','admin']}}, {'name':1,'email':1,'owner':1,'performance_feedback_approval':1}).sort('name', 1)))

    app.register_blueprint(bp)
    return recover_submission
