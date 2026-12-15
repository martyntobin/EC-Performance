"""Separate, application-append-only security history. Never copy request payloads."""
from datetime import datetime, timezone
from bson import ObjectId
from flask import abort, g, request
from pymongo.errors import PyMongoError
from werkzeug.exceptions import HTTPException

FIELDS = ('role', 'status', 'pbr_access', 'performance_feedback_approval')

def register_security_history(app, db, protected, page):
    events = db.security_events
    events.create_index([('at', -1)])

    def account_for_request(form=None):
        uid = (request.view_args or {}).get('uid')
        if request.endpoint == 'action_owner_person':
            uid = getattr(g, 'action_owner_target_id', None)
        if request.endpoint == 'planning.config' and (request.view_args or {}).get('section') == 'people':
            uid = (request.form if form is None else form).get('id')
        if uid and ObjectId.is_valid(uid):
            return db.users.find_one({'_id': ObjectId(uid)}, {'name':1,'email':1, **{k:1 for k in FIELDS}})
        return None

    @app.before_request
    def security_before():
        if request.method == 'POST' and request.endpoint in ('decide', 'planning.config'):
            g.security_before = account_for_request()

    @app.after_request
    def security_after(response):
        if request.method != 'POST':
            return response
        endpoint = request.endpoint
        if endpoint not in ('login', 'logout', 'activate', 'forgot', 'setup', 'register',
                            'decide', 'account', 'planning.config', 'reporting.settings', 'action_owner_person'):
            return response
        try:
            form = request.form
        except HTTPException:
            # Preserve the original rejection (for example an oversized body).
            # Reading a rejected request again must not turn it into a 500.
            form = {}
        action = {'login':'Sign in', 'logout':'Sign out', 'activate':'Activation / recovery redemption',
                  'forgot':'Recovery requested', 'setup':'Administrator setup', 'register':'Access requested',
                  'action_owner_person':'Person requested from action'}.get(endpoint)
        if endpoint == 'decide':
            action = {'approve':'Access approved', 'reissue':'Activation link reissued', 'reset':'Recovery link issued',
                      'decline':'Access declined', 'revoke':'Access revoked', 'promote':'Administrator granted',
                      'demote':'Administrator removed'}.get(form.get('action'), 'Account action rejected')
        if endpoint == 'account' and form.get('action') == 'password':
            action = 'Password changed'
        if endpoint == 'planning.config' and (request.view_args or {}).get('section') == 'people':
            action = 'Permissions updated'
        if endpoint == 'reporting.settings':
            action = 'Reporting credential changed'
        if not action:
            return response
        try:
            actor = getattr(g, 'user', None)
            identity = getattr(g, 'security_identity', None)
            target = account_for_request(form) or identity
            before = getattr(g, 'security_before', None)
            if not target and endpoint in ('account','logout'):
                target = actor
            # A failed sign-in has no authenticated actor. Submitted addresses are
            # explicitly labelled and bounded; no passwords, keys, tokens or URLs.
            attempted = form.get('email', '').strip().lower()[:254] if endpoint in ('login','forgot','register') else ''
            success = response.status_code < 400 and response.status_code != 302
            event = {'at':datetime.now(timezone.utc), 'action':action,
                     'outcome':'Succeeded' if success else 'Rejected', 'http_status':response.status_code,
                     'actor_id':str((actor or identity or {}).get('_id','')),
                     'actor':(actor or identity or {}).get('email','Unauthenticated request'),
                     'target_id':str((target or {}).get('_id','')),
                     'target':(target or {}).get('email',''), 'submitted_address':attempted,
                     'before':{k:before.get(k) for k in FIELDS} if before else {},
                     'after':{k:target.get(k) for k in FIELDS} if target and before else {}}
            events.insert_one(event)
        except PyMongoError:
            # Do not turn an already completed account action into a misleading
            # failure or log sensitive exception/request details.
            app.logger.error('Security history write failed; investigate database availability.')
        return response

    @app.get('/security-history')
    @protected(admin=True)
    def security_history():
        cursor = request.args.get('before', '')
        if cursor and not ObjectId.is_valid(cursor):
            abort(400)
        query = {'_id':{'$lt':ObjectId(cursor)}} if cursor else {}
        rows = list(events.find(query).sort('_id', -1).limit(51))
        return page('security_history', events=rows[:50], more=len(rows)>50)
