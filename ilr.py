"""Private incident learning reviews, scoped questionnaires and meeting boards."""
import hashlib
import hmac
import re
import secrets
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import wraps
from pathlib import Path

from bson import ObjectId
from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError
from itsdangerous import BadSignature, URLSafeSerializer, URLSafeTimedSerializer

import ilr_mail

PUBLIC_ENDPOINTS = {'ilr.invitation', 'ilr.respond', 'ilr.unlock', 'ilr.leave'}
DEFAULT_QUESTIONS = [
    ('What was your role in the incident and which part of the response were you involved in?', True),
    ('From your perspective, what happened? Include the key sequence of events and timings where known.', True),
    ('What worked well and should be repeated?', False),
    ('What made the response or recovery harder? Consider information, decisions, coordination and resources.', False),
    ('What should change to prevent a recurrence or improve the response next time?', True),
]


def now():
    return datetime.now(timezone.utc)


def text(form, key, label, limit=2000, required=True):
    value = form.get(key, '').strip()
    if (required and not value) or len(value)>limit:
        raise ValueError(f'{label} must be {"between 1 and " if required else "no more than "}{limit:,} characters.')
    return value


def can_manage(user):
    return bool(user and user.get('status')=='active' and user.get('role') in ('member', 'admin')
                and user.get('ilr_access') is True)


class ILR:
    def __init__(self, app, db):
        self.app, self.db = app, db
        self.grants = URLSafeTimedSerializer(app.secret_key, salt='ilr-questionnaire')
        self.reviews, self.responses, self.mail = db.ilr_reviews, db.ilr_responses, db.ilr_mail
        self.reviews.create_index('reference', unique=True)
        self.reviews.create_index([('created_by', 1), ('updated', -1)])
        self.reviews.create_index('facilitator_ids')
        self.responses.create_index('review_id')
        self.mail.create_index('review_id')

    def scope(self):
        if not can_manage(g.user): return {'_id': {'$in': []}}
        uid = str(g.user['_id'])
        return {'$or': [{'created_by': uid}, {'facilitator_ids': uid}]}

    def get(self, rid):
        if not can_manage(g.user): abort(403)
        review = self.reviews.find_one({'_id': rid, **self.scope()})
        if not review: abort(404)
        if review.get('pending_actions'):
            self.sync_actions(review)
            review = self.reviews.find_one({'_id': rid, **self.scope()})
            if not review: abort(404)
        return review

    def linked_actions(self, review):
        grouped = {}
        for action in self.db.planning_records.find({'kind': 'action', 'source_ilr_id': review['_id']},
                {'reference': 1, 'title': 1, 'source_ilr_recommendation_id': 1}).sort('created', 1):
            grouped.setdefault(action['source_ilr_recommendation_id'], []).append(action)
        return grouped

    def people(self, managers_only=False):
        criteria = {'status': 'active', 'role': {'$in': ['member', 'admin']}}
        if managers_only: criteria['ilr_access'] = True
        return list(self.db.users.find(criteria,
                                      {'name': 1, 'email': 1}).sort('name', 1))

    def selected_people(self, values, maximum=50, managers_only=False):
        ids = list(dict.fromkeys(values))
        if len(ids)>maximum or any(not ObjectId.is_valid(uid) for uid in ids):
            raise ValueError(f'Choose no more than {maximum} people from the list.')
        people = {str(p['_id']): p for p in self.people(managers_only)}
        if any(uid not in people for uid in ids):
            raise ValueError('Choose people with ILR access as facilitators.' if managers_only else 'Choose active people from the list.')
        return [people[uid] for uid in ids]

    def participant(self, person):
        return {'id': uuid.uuid4().hex, 'user_id': str(person['_id']), 'name': person['name'],
                'email': person['email'], 'version': secrets.token_hex(16)}

    def token(self, review, participant):
        identity = review['_id']+'.'+participant['id']
        signature = hmac.new(self.app.secret_key.encode(),
                            ('ilr/'+identity+'/'+participant['version']).encode(), hashlib.sha256).hexdigest()
        return identity+'.'+signature

    def link(self, review, participant):
        # The visible prefix distinguishes invitations. Only the signed fragment grants access.
        path = '/ilr/respond/' + participant['id'][:12]
        return self.app.config['PUBLIC_BASE_URL'].rstrip('/') + path + '#' + self.token(review, participant)

    def action_token(self, review, recommendation):
        return URLSafeSerializer(self.app.secret_key, salt='ilr-recommendation-action').dumps({
            'id': uuid.uuid4().hex, 'review': review['_id'], 'recommendation': recommendation['id'],
            'by': str(g.user['_id']), 'revision': review['revision']})

    def event(self, action, detail='', actor=None):
        actor = actor or g.user
        return {'at': now(), 'name': actor['name'], 'by': str(actor['_id']), 'action': action, 'detail': detail}

    def update(self, review, patch, event):
        # Record the changed entries, not a new copy of the entire meeting board.
        before, after = {}, {}
        for key in ('themes', 'recommendations'):
            if key in patch:
                old = {item['id']: item for item in review[key]}
                new = {item['id']: item for item in patch[key]}
                changed = [identity for identity in old.keys() | new.keys() if old.get(identity)!=new.get(identity)]
                before[key] = [old[identity] for identity in changed if identity in old]
                after[key] = [new[identity] for identity in changed if identity in new]
        if 'response_themes' in patch:
            changed = [identity for identity, ids in patch['response_themes'].items()
                       if ids!=review['response_themes'].get(identity)]
            before['response_themes'] = {identity: review['response_themes'].get(identity, []) for identity in changed}
            after['response_themes'] = {identity: patch['response_themes'][identity] for identity in changed}
        for key in ('meeting_notes', 'facilitator_ids', 'status'):
            if key in patch: before[key], after[key] = review.get(key), patch[key]
        event.update(before=before, after=after)
        saved = self.reviews.find_one_and_update({'_id': review['_id'], 'revision': review['revision'], **self.scope()},
            {'$set': {**patch, 'updated': now()}, '$inc': {'revision': 1}, '$push': {'history': event}},
            return_document=ReturnDocument.AFTER)
        if not saved: abort(409)
        return saved

    def answers(self, review):
        responses = {r['_id']: r for r in self.responses.find({'review_id': review['_id'], 'submitted_at': {'$exists': True}},
                                                           {'answers': 0, 'submissions': 0})}
        answers = []
        for p in review['participants']:
            response = responses.get(p['id'])
            if not response: continue
            for question in review['questions']:
                body = response.get('published_answers', {}).get(question['id'], '')
                if body:
                    identity = p['id']+'-'+question['id']
                    answers.append({'id': identity, 'participant_id': p['id'], 'name': p['name'],
                        'question_id': question['id'], 'question': question['label'], 'body': body, 'at': response['submitted_at'],
                        'theme_ids': review.get('response_themes', {}).get(identity, [])})
        return answers, responses

    def private(self, pid):
        # Separate cookie paths let tabs work independently. Signing also binds the
        # grant to this participant and browser even if a cookie is sent on the wrong path.
        if not session.get('ilr_browser') or not pid:
            return None, None
        try:
            access = self.grants.loads(request.cookies.get('ilr_questionnaire', ''),
                                       max_age=self.app.permanent_session_lifetime.total_seconds())
        except BadSignature:
            return None, None
        if access['participant'] != pid or access['browser'] != session['ilr_browser']:
            return None, None
        review = self.reviews.find_one({'_id': access.get('review'), 'access_expires': {'$gt': now()}})
        participant = next((p for p in review['participants'] if p['id']==access.get('participant')
                            and hmac.compare_digest(p['version'], access.get('version', ''))), None) if review else None
        return review, participant


def register_ilr(app, db, protected, page, visitor_limit):
    service = ILR(app, db)
    app.extensions['ilr'] = service
    asset_versions = {name: hashlib.sha256((Path(app.static_folder) / name).read_bytes()).hexdigest()[:16]
                      for name in ('ilr.js', 'ilr.css')}
    app.context_processor(lambda: {'ilr_asset_versions': asset_versions, 'can_manage_ilr': can_manage(getattr(g, 'user', None)),
                                  'ilr_action_token': service.action_token})
    bp = Blueprint('ilr', __name__)

    def staff(handler):
        @protected
        @wraps(handler)
        def checked(*args, **kwargs):
            if not can_manage(g.user): abort(403)
            return handler(*args, **kwargs)
        return checked

    def staff_page(screen, **kwargs):
        return page('ilr', ilr_screen=screen, title=kwargs.pop('title', 'Incident Learning Review (ILR)'), **kwargs)

    @bp.get('/planning/ilr')
    @staff
    def index():
        query = service.scope()
        status = request.args.get('status', 'Open')
        if status in ('Open', 'Closed'): query['status'] = status
        q = request.args.get('q', '').strip()[:150]
        if q: query['title'] = {'$regex': re.escape(q), '$options': 'i'}
        try: number = max(1, min(10000, int(request.args.get('page', '1'))))
        except ValueError: abort(400)
        rows = list(service.reviews.find(query, {'questions': 0, 'response_themes': 0, 'history': 0})
                    .sort('updated', -1).skip((number-1)*30).limit(31))
        return staff_page('index', reviews=rows[:30], more=len(rows)>30, page_number=number, status_filter=status)

    @bp.route('/planning/ilr/new', methods=['GET', 'POST'])
    @staff
    def create():
        error = None
        if request.method=='GET':
            session['ilr_creation'] = uuid.uuid4().hex
        questions = [{'label': q, 'required': required} for q, required in DEFAULT_QUESTIONS]
        if request.method=='POST':
            visitor_limit('ilr-create', 20)
            try:
                rid = request.form.get('creation', '')
                if not re.fullmatch('[a-f0-9]{32}', rid) or rid!=session.get('ilr_creation'): abort(400)
                existing = service.reviews.find_one({'_id': rid, 'created_by': str(g.user['_id'])})
                if existing: return redirect(url_for('ilr.detail', rid=rid), 303)
                title = text(request.form, 'title', 'Title', 200)
                involved = service.selected_people(request.form.getlist('participants'))
                if not involved: raise ValueError('Choose at least one participant.')
                facilitators = service.selected_people(request.form.getlist('facilitators'), 20, managers_only=True)
                labels = request.form.getlist('question')
                required = set(request.form.getlist('question_required'))
                questions = [{'label': label.strip(), 'required': str(i) in required} for i, label in enumerate(labels)]
                if not 1<=len(questions)<=12 or any(not q['label'] or len(q['label'])>500 for q in questions):
                    raise ValueError('Add between 1 and 12 questions, each no longer than 500 characters.')
                counter = db.planning_counters.find_one_and_update({'_id': 'ilr-reference'}, {'$inc': {'value': 1}},
                    upsert=True, return_document=ReturnDocument.AFTER)
                review = {'_id': rid, 'reference': f"ILR{counter['value']:04d}", 'title': title,
                    'status': 'Open', 'created_by': str(g.user['_id']), 'created_by_name': g.user['name'],
                    'facilitator_ids': [str(p['_id']) for p in facilitators],
                    'participants': [service.participant(p) for p in involved],
                    'questions': [{'id': uuid.uuid4().hex, **q} for q in questions],
                    'themes': [], 'recommendations': [], 'response_themes': {}, 'meeting_notes': '',
                    'created': now(), 'updated': now(), 'access_expires': now()+timedelta(days=180),
                    'revision': 1, 'history': [service.event('ILR created', f'{len(involved)} questionnaires generated.')]}
                try: service.reviews.insert_one(review)
                except DuplicateKeyError: pass
                flash('ILR created. Questionnaire links are ready; no invitations have been sent.')
                return redirect(url_for('ilr.detail', rid=rid), 303)
            except ValueError as exc: error = str(exc)
        return staff_page('create', title='Create an Incident Learning Review', people=service.people(), facilitator_people=service.people(True),
                          questions=questions, creation=session.get('ilr_creation', ''), error=error), (400 if error else 200)

    def board_context(review):
        answers, responses = service.answers(review)
        selected_question = next((q for q in review['questions'] if q['id']==request.args.get('question')), None)
        visible_answers = sum(not selected_question or a['question_id']==selected_question['id'] for a in answers)
        people = service.people()
        return {'review': review, 'answers': answers, 'responses': responses, 'people': people,
                'selected_question': selected_question, 'visible_answer_count': visible_answers,
                'recommendation_actions': service.linked_actions(review),
                'facilitator_people': service.people(True),
                'names': {str(p['_id']): p['name'] for p in people},
                'mail': {m['_id']: m for m in service.mail.find({'review_id': review['_id']})},
                'questionnaire_link': lambda p: service.link(review, p)}

    @bp.get('/planning/ilr/<rid>')
    @staff
    def detail(rid):
        review = service.get(rid)
        return staff_page('detail', title=review['reference'], **board_context(review))

    @bp.get('/planning/ilr/<rid>/responses/<pid>')
    @staff
    def response_history(rid, pid):
        review = service.get(rid)
        participant = next((p for p in review['participants'] if p['id']==pid), None)
        response = service.responses.find_one({'_id': pid, 'review_id': rid, 'submitted_at': {'$exists': True}},
                                              {'submissions': 1})
        if not participant or not response: abort(404)
        return staff_page('response_history', title='Response history · '+review['reference'], review=review,
                          participant=participant, submissions=response.get('submissions', []))

    @bp.post('/planning/ilr/<rid>/board')
    @staff
    def board(rid):
        review = service.get(rid)
        json_requested = request.accept_mimetypes.best=='application/json'
        if request.form.get('revision')!=str(review['revision']):
            if json_requested: return {'error': 'Another change has been saved. Refresh before saving; your unsaved text is still here.'}, 409
            abort(409)
        action = request.form.get('action', '')
        identity = request.form.get('id', '')
        card_kind, card, remove = None, None, False
        try:
            if action in ('theme', 'recommendation'):
                key = 'themes' if action=='theme' else 'recommendations'
                entries = list(review[key]); old = next((item for item in entries if item['id']==identity), None)
                if identity and not old: abort(404)
                if not old and len(entries)>=100: raise ValueError('This review already has 100 '+key+'.')
                if action=='theme':
                    card = {'id': identity or uuid.uuid4().hex, 'title': text(request.form, 'title', 'Theme', 120),
                            'notes': text(request.form, 'notes', 'Theme notes', 3000, False)}
                else:
                    selected = list(dict.fromkeys(request.form.getlist('theme_ids')))
                    if not set(selected)<=set(t['id'] for t in review['themes']): raise ValueError('Choose themes from this ILR.')
                    # Retain any earlier delivery metadata without showing or editing it here.
                    card = {**(old or {}), 'id': identity or uuid.uuid4().hex,
                            'text': text(request.form, 'text', 'Recommendation', 3000), 'theme_ids': selected}
                entries = [card if item['id']==identity else item for item in entries] if old else entries+[card]
                review = service.update(review, {key: entries}, service.event(action.title()+(' updated' if old else ' added'),
                    str((old or {}).get('title') or (old or {}).get('text') or '')+' → '+str(card.get('title') or card.get('text'))))
                card_kind = action
            elif action in ('remove_theme', 'remove_recommendation'):
                if request.form.get('confirm')!='yes': raise ValueError('Confirm removal first.')
                key = 'themes' if action=='remove_theme' else 'recommendations'
                old = next((item for item in review[key] if item['id']==identity), None)
                if not old: abort(404)
                if key=='recommendations' and (service.linked_actions(review).get(identity) or
                        any(a.get('source_ilr_recommendation_id')==identity for a in review.get('pending_actions', []))):
                    raise ValueError('This recommendation has linked actions. Keep it to preserve their source; you can edit its wording.')
                if key=='themes' and (any(identity in ids for ids in review['response_themes'].values()) or
                                      any(identity in rec['theme_ids'] for rec in review['recommendations'])):
                    raise ValueError('Unassign responses and recommendations from this theme before removing it.')
                review = service.update(review, {key: [item for item in review[key] if item['id']!=identity]},
                    service.event('Theme removed' if key=='themes' else 'Recommendation removed', old.get('title') or old['text']))
                card_kind, remove = ('theme' if key=='themes' else 'recommendation'), True
            elif action=='assign':
                answer = next((a for a in service.answers(review)[0] if a['id']==identity), None)
                if not answer: abort(404)
                selected = list(dict.fromkeys(request.form.getlist('theme_ids')))
                if not set(selected)<=set(t['id'] for t in review['themes']): raise ValueError('Choose themes from this ILR.')
                assignments = {**review['response_themes'], identity: selected}
                review = service.update(review, {'response_themes': assignments}, service.event('Response themes updated',
                    answer['name']+' · '+answer['question']+': '+', '.join(t['title'] for t in review['themes'] if t['id'] in selected)))
                card_kind, card = 'answer', {**answer, 'theme_ids': selected}
            elif action=='notes':
                notes = text(request.form, 'meeting_notes', 'Meeting notes', 8000, False)
                review = service.update(review, {'meeting_notes': notes}, service.event('Meeting notes updated', notes))
            elif action=='access':
                if review['created_by']!=str(g.user['_id']): abort(403)
                people = service.selected_people(request.form.getlist('facilitators'), 20, managers_only=True)
                review = service.update(review, {'facilitator_ids': [str(p['_id']) for p in people]},
                    service.event('Facilitators updated', ', '.join(p['name'] for p in people)))
            elif action=='participants':
                people = service.selected_people(request.form.getlist('participants'))
                existing = {p['user_id'] for p in review['participants']}
                extra = [service.participant(p) for p in people if str(p['_id']) not in existing]
                if review['status']!='Open': raise ValueError('Reopen the ILR before adding participants.')
                if not extra or len(review['participants'])+len(extra)>50: raise ValueError('Add new participants, up to 50 in total.')
                review = service.update(review, {'participants': review['participants']+extra},
                    service.event('Participants added', ', '.join(p['name'] for p in extra)))
            elif action=='status':
                status = request.form.get('status')
                if status not in ('Open', 'Closed'): raise ValueError('Choose Open or Closed.')
                review = service.update(review, {'status': status}, service.event('ILR status changed', review['status']+' → '+status))
            else: abort(400)
            if json_requested:
                fragment = render_template('ilr_card.html', card_kind=card_kind, card=card, review=review,
                    recommendation_actions=service.linked_actions(review)) if card and not remove else ''
                return {'revision': review['revision'], 'kind': card_kind, 'id': (card or {}).get('id', identity),
                        'html': fragment, 'remove': remove, 'themes': review['themes']}
            flash('ILR updated.')
            return redirect(url_for('ilr.detail', rid=rid)+'#meeting-board', 303)
        except ValueError as exc:
            if json_requested: return {'error': str(exc)}, 400
            return staff_page('detail', title=review['reference'], error=str(exc), **board_context(review)), 400

    @bp.route('/planning/ilr/<rid>/invitations', methods=['GET', 'POST'])
    @staff
    def invitations(rid):
        review = service.get(rid)
        if review['status']!='Open' or review['access_expires']<=now(): abort(409)
        error = None
        deliveries = {m['_id']: m for m in service.mail.find({'review_id': rid})}
        if request.method=='POST':
            visitor_limit('ilr-invitations', 20)
            try:
                if request.form.get('confirm')!='yes': raise ValueError('Confirm the recipients before sending.')
                if request.form.get('revision')!=str(review['revision']): abort(409)
                ids = set(request.form.getlist('participants'))
                participants = [p for p in review['participants'] if p['id'] in ids]
                if not participants or len(participants)!=len(ids): raise ValueError('Choose recipients from this ILR.')
                if not ilr_mail.ready(app.config): raise ValueError('Invitation email is unavailable. You can copy the individual links from the ILR.')
                claimed = []
                for participant in participants:
                    service.mail.update_one({'_id': participant['id']}, {'$setOnInsert': {
                        'review_id': rid, 'status': 'pending', 'created': now()}}, upsert=True)
                    claim = service.mail.find_one_and_update({'_id': participant['id'], 'status': {'$in': ['pending', 'disabled']}},
                        {'$set': {'status': 'sending', 'attempted_at': now(), 'sent_by': str(g.user['_id'])}}, return_document=ReturnDocument.AFTER)
                    if claim: claimed.append(participant)
                # Requests are explicit, recipient-scoped, claimed once and bounded.
                def send(participant):
                    result = ilr_mail.send(app.config, review, participant, service.link(review, participant))
                    service.mail.update_one({'_id': participant['id'], 'status': 'sending'},
                                            {'$set': {**result, 'finished_at': now()}})
                    return result['status']
                with ThreadPoolExecutor(max_workers=4) as executor:
                    results = list(executor.map(send, claimed))
                if claimed:
                    service.reviews.update_one({'_id': rid}, {'$set': {'updated': now()}, '$inc': {'revision': 1},
                        '$push': {'history': service.event('Invitations requested', ', '.join(p['name'] for p in claimed))}})
                flash(f"{results.count('accepted')} invitation(s) sent. "+
                      ('Some outcomes are unconfirmed; check before sending again.' if 'unconfirmed' in results else 'Already sent invitations were not repeated.'))
                return redirect(url_for('ilr.detail', rid=rid)+'#participants', 303)
            except ValueError as exc: error = str(exc)
        return staff_page('invitations', title='Preview ILR invitations', review=review, deliveries=deliveries,
                          invitation_text=ilr_mail.invitation_text, mail_ready=ilr_mail.ready(app.config), error=error), (400 if error else 200)

    def public_page(**kwargs):
        response = app.make_response(render_template('ilr_public.html', **kwargs))
        response.headers['X-Robots-Tag'] = 'noindex, nofollow'
        return response

    def recover_response():
        visitor_limit('ilr-form-refresh', 30)
        review, participant = service.private(request.view_args.get('pid'))
        if not participant:
            return public_page(error='Your response has not been saved. Reopen your invitation link to continue.'), 400
        response = service.responses.find_one({'_id': participant['id']}) or {'revision': 0, 'answers': {}}
        return public_page(review=review, participant=participant, response=response,
            error='Your response has not been saved. The form has been refreshed and your entries are still below. Check them and press Save draft or Submit response again.'), 400

    @bp.get('/ilr/respond')
    @bp.get('/ilr/respond/<code>')
    def invitation(code=None):
        # Old invitations use /ilr/respond#token. Always process the fragment on
        # a neutral page, even when another questionnaire is already open.
        session.pop('ilr_access', None)
        session.setdefault('ilr_browser', secrets.token_hex(16))
        return public_page(code=code)

    @bp.post('/ilr/unlock')
    @bp.post('/ilr/unlock/<code>')
    def unlock(code=None):
        visitor_limit('ilr-unlock', 30)
        token = request.form.get('token', '')
        if not re.fullmatch(r'[a-f0-9]{32}\.[a-f0-9]{32}\.[a-f0-9]{64}', token):
            return public_page(error='This questionnaire link is unavailable or has expired.'), 400
        rid, pid, _ = token.split('.')
        review = service.reviews.find_one({'_id': rid, 'access_expires': {'$gt': now()}})
        participant = next((p for p in review['participants'] if p['id']==pid), None) if review else None
        if (not participant or (code is not None and code != pid[:12])
                or not hmac.compare_digest(token, service.token(review, participant))):
            return public_page(error='This questionnaire link is unavailable or has expired.'), 400
        grant = service.grants.dumps({'review': rid, 'participant': pid, 'version': participant['version'],
                                      'browser': session.setdefault('ilr_browser', secrets.token_hex(16))})
        path = url_for('ilr.respond', pid=pid)
        result = redirect(path, 303)
        result.set_cookie('ilr_questionnaire', grant, path=path, secure=True, httponly=True, samesite='Lax')
        return result

    @bp.post('/ilr/respond')
    @bp.route('/ilr/questionnaire/<pid>', methods=['GET', 'POST'])
    def respond(pid=None):
        if pid is None:
            # Forms open before the switch to scoped paths did not identify
            # their participant. Never infer one from the last link opened.
            entries = [value for key, value in request.form.items() if key.startswith('answer_')]
            return public_page(unsaved=entries,
                error='These answers have not been saved. Open your original invitation in another tab, check your name and copy your answers across.'), 400
        review, participant = service.private(pid)
        if not participant:
            return public_page(error='Reopen your individual invitation link to continue.'), 400
        response = service.responses.find_one({'_id': participant['id']}) or {'revision': 0, 'answers': {}}
        error = None
        if request.method=='POST':
            visitor_limit('ilr-response', 60)
            try:
                if review['status']!='Open': raise ValueError('This ILR is closed. Please contact the review creator.')
                if request.form.get('revision')!=str(response['revision']): abort(409)
                action = request.form.get('action')
                if action not in ('draft', 'submit'): abort(400)
                answers = {q['id']: text(request.form, 'answer_'+q['id'], q['label'], 5000,
                                        action=='submit' and q['required']) for q in review['questions']}
                changes = {'answers': answers, 'updated': now(), 'review_id': review['_id']}
                update = {'$set': changes, '$inc': {'revision': 1}}
                if action=='submit':
                    changes.update(published_answers=answers, submitted_at=now())
                    update['$push'] = {'submissions': {'at': now(), 'answers': answers}}
                try:
                    saved = service.responses.update_one({'_id': participant['id'], 'revision': response['revision']},
                                                          update, upsert=response['revision']==0)
                except DuplicateKeyError: abort(409)
                if not saved.matched_count and not saved.upserted_id: abort(409)
                if action=='submit':
                    service.reviews.update_one({'_id': review['_id']}, {'$set': {'updated': now()}, '$inc': {'revision': 1},
                        '$push': {'history': service.event('Response submitted', participant['name'],
                                                           actor={'_id': participant['id'], 'name': participant['name']})}})
                flash('Your response has been submitted.' if action=='submit' else 'Draft saved. The facilitators cannot see your draft.')
                return redirect(url_for('ilr.respond', pid=pid), 303)
            except ValueError as exc: error = str(exc)
        return public_page(review=review, participant=participant, response=response, error=error), (400 if error else 200)

    @bp.post('/ilr/leave')
    @bp.post('/ilr/questionnaire/<pid>/leave')
    def leave(pid=None):
        session.pop('ilr_access', None)
        result = redirect(url_for('ilr.invitation'), 303)
        if pid:
            result.delete_cookie('ilr_questionnaire', path=url_for('ilr.respond', pid=pid), secure=True, httponly=True, samesite='Lax')
        return result

    app.register_blueprint(bp)
    return recover_response
