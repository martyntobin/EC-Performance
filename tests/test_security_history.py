import json
from pymongo.errors import PyMongoError
from test_accounts import env, owner, request_member, issue, activate, get, post, ADMIN, EMAIL, PW
from test_planning import MEMBERSHIP


def test_history_permissions_and_secret_exclusion(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    token = issue(admin, user['_id'])
    activate(member, token)
    assert get(app.test_client(), '/security-history').status_code == 302
    assert get(member, '/security-history').status_code == 403
    response = get(admin, '/security-history')
    assert response.status_code == 200 and b'Access approved' in response.data
    events = list(db.security_events.find())
    approved = next(e for e in events if e['action'] == 'Access approved')
    assert approved['actor'] == ADMIN and approved['target'] == EMAIL
    assert approved['before']['status'] == 'pending' and approved['after']['status'] == 'invited'
    assert any(e['action'] == 'Activation / recovery redemption' and e['actor'] == EMAIL for e in events)
    serialized = json.dumps(events, default=str)
    for secret in (PW, token, 'test-only-setup-key', 'password_hash', 'link_hash', '/activate#'):
        assert secret not in serialized
    assert admin.post('/security-history', base_url='https://planning.test').status_code in (400,405)


def test_failed_login_and_permission_changes(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    activate(member, issue(admin, user['_id']))
    anonymous = app.test_client()
    assert post(anonymous, '/login', {'email':EMAIL,'password':'never-store-this'}).status_code == 401
    failed = db.security_events.find_one({'action':'Sign in'})
    assert failed['outcome'] == 'Rejected' and failed['actor'] == 'Unauthenticated request'
    assert failed['submitted_address'] == EMAIL
    assert post(anonymous, '/login', {'email':EMAIL,'password':PW}).status_code == 303
    assert db.security_events.find_one({'action':'Sign in','outcome':'Succeeded'})['actor'] == EMAIL
    user = db.users.find_one({'_id':user['_id']})
    response = post(admin, '/planning/settings/people', {'id':str(user['_id']), 'revision':user['version'],
                    'role':'viewer', 'pbr_access':'yes', **MEMBERSHIP})
    assert response.status_code == 303
    changed = db.security_events.find_one({'action':'Permissions updated'})
    assert changed['before']['role'] == 'member' and changed['after']['role'] == 'viewer'
    assert changed['after']['pbr_access'] is True
    assert 'never-store-this' not in json.dumps(list(db.security_events.find()), default=str)


def test_rejected_account_action_and_pagination(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    activate(member, issue(admin, user['_id']))
    assert post(member, '/review/'+str(user['_id']), {'action':'promote'}, '/account').status_code == 403
    rejected = db.security_events.find_one({'action':'Administrator granted'})
    assert rejected['outcome'] == 'Rejected' and rejected['before'] == rejected['after']
    sample = {k:v for k,v in rejected.items() if k != '_id'}
    db.security_events.insert_many([dict(sample) for _ in range(55)])
    page = get(admin, '/security-history')
    assert b'Older events' in page.data
    rows = list(db.security_events.find().sort('_id',-1).limit(50))
    older = get(admin, '/security-history?before='+str(rows[-1]['_id']))
    assert older.status_code == 200
    assert get(admin, '/security-history?before=invalid').status_code == 400


def test_history_write_failure_keeps_completed_login(env, monkeypatch):
    app, db = env
    owner(app)
    def unavailable(*args, **kwargs):
        raise PyMongoError('test failure')
    monkeypatch.setattr(db.security_events, 'insert_one', unavailable)
    client = app.test_client()
    assert post(client, '/login', {'email':ADMIN,'password':PW}).status_code == 303
    assert get(client, '/account').status_code == 200
