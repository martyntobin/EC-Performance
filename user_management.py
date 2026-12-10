"""One account directory, with existing account actions and permission boundaries."""
import re
from datetime import timezone
from zoneinfo import ZoneInfo

from bson import ObjectId
from flask import abort, request, url_for


STATUS_LABELS = {'all': 'All accounts', 'pending': 'Pending approval',
                 'invited': 'Awaiting activation', 'active': 'Active',
                 'recovery': 'Recovery requested', 'declined': 'Declined', 'revoked': 'Revoked'}
ROLE_LABELS = {'viewer': 'Viewer', 'member': 'Member', 'admin': 'Administrator'}
ACCOUNT_FIELDS = {key: 1 for key in (
    'name', 'email', 'org', 'function', 'subfunction', 'org_id', 'function_id',
    'subfunction_id', 'status', 'role', 'owner', 'version', 'created', 'recovery',
    'access_requested_at', 'legacy_imported', 'pbr_access',
    'performance_feedback_approval', 'last_login_at')}
LOGIN_ACTIONS = ['Sign in', 'Activation / recovery redemption', 'Administrator setup']


class UserManagement:
    def __init__(self, db, hierarchy, page):
        self.db, self.hierarchy, self.page = db, hierarchy, page
        db.security_events.create_index([('target_id', 1), ('action', 1), ('outcome', 1), ('at', -1)])

    def render(self, *, default_status='all', error=None):
        status = request.args.get('status', default_status)
        if status not in STATUS_LABELS:
            abort(400)
        query = {} if status == 'all' else (
            {'status': 'active', 'recovery': True} if status == 'recovery' else {'status': status})
        search = request.args.get('q', '').strip()[:150]
        if search:
            query['$or'] = [{key: {'$regex': re.escape(search), '$options': 'i'}} for key in ('name', 'email')]
        number = max(1, min(request.args.get('page', 1, type=int), 10000))
        if status == 'pending':
            records = list(self.db.users.aggregate([
                {'$match': query}, {'$project': ACCOUNT_FIELDS},
                {'$addFields': {'_requested': {'$ifNull': ['$access_requested_at', '$created']}}},
                {'$sort': {'_requested': -1, '_id': -1}}, {'$skip': (number-1)*25}, {'$limit': 26},
            ]))
        else:
            records = list(self.db.users.find(query, ACCOUNT_FIELDS).sort([('name', 1), ('_id', 1)])
                           .skip((number-1)*25).limit(26))
        chosen = None
        uid = request.form.get('id') if request.method == 'POST' else request.args.get('id')
        if uid:
            if not ObjectId.is_valid(uid):
                abort(404)
            chosen = self.db.users.find_one({'_id': ObjectId(uid)}, ACCOUNT_FIELDS)
            if not chosen:
                abort(404)
        displayed = records[:25] + ([chosen] if chosen else [])
        missing = [str(u['_id']) for u in displayed if not u.get('last_login_at')]
        historical = {row['_id']: row['at'] for row in self.db.security_events.aggregate([
            {'$match': {'target_id': {'$in': missing}, 'action': {'$in': LOGIN_ACTIONS},
                        'outcome': 'Succeeded', 'http_status': 303}},
            {'$group': {'_id': '$target_id', 'at': {'$max': '$at'}}},
        ])} if missing else {}
        for user in displayed:
            user.update(self.hierarchy.profile(user) or {})
            timestamp = user.get('last_login_at') or historical.get(str(user['_id']))
            if timestamp:
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=timezone.utc)
                timestamp = timestamp.astimezone(ZoneInfo('Europe/London'))
            user['last_login_display'] = timestamp
        counts = {key: self.db.users.count_documents({'status': key})
                  for key in STATUS_LABELS if key not in ('all', 'recovery')}
        counts['all'] = self.db.users.count_documents({})
        counts['recovery'] = self.db.users.count_documents({'status': 'active', 'recovery': True})
        def directory_url(**changes):
            values = {'status': status, 'q': search, 'page': number, **changes}
            return url_for('planning.config', section='people', **{k: v for k, v in values.items() if v})
        return self.page('users', title='Users and access', records=records[:25], chosen=chosen,
                         status=status, status_labels=STATUS_LABELS, role_labels=ROLE_LABELS,
                         counts=counts, number=number, more=len(records)>25, search=search,
                         directory_url=directory_url, error=error), 400 if error else 200
