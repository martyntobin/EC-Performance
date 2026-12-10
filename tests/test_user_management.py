from datetime import datetime, timezone

from test_accounts import env, owner, request_member, issue, activate, get, post, BASE, ADMIN, EMAIL, PW
from test_planning import MEMBERSHIP

PANEL = '/planning/settings/people'


def test_single_panel_and_legacy_links_share_directory(env):
    app, db = env
    admin = owner(app)
    _, member = request_member(app, db)
    for path in (PANEL, '/review', '/planning/feedback-access'):
        page = get(admin, path)
        assert page.status_code == 200
        assert '<h1 id="page-title">Users and access</h1>' in page.text
        assert 'Last logged in' in page.text
        assert EMAIL in page.text
        assert '>Performance feedback approval</a>' not in page.text
        assert '>Account approvals</a>' not in page.text
        assert '>Users and permissions</a>' not in page.text
        assert '>Approvals</a>' not in page.text
    page = get(admin, PANEL+'?id='+str(member['_id']))
    assert 'Portal role' in page.text and 'Approve and create link' in page.text
    assert 'data-confirm="Approve access for Member ('+EMAIL+')' in page.text
    assert 'Available once the account is active' in page.text
    assert db.users.find_one({'_id': member['_id']})['status'] == 'pending'
    assert post(admin, PANEL, {'id':str(member['_id']), 'revision':member['version'],
        'role':'admin', **MEMBERSHIP}).status_code == 400
    assert db.users.find_one({'_id':member['_id']})['role'] == 'member'


def test_search_status_and_pagination_preserve_scope(env):
    app, db = env
    admin = owner(app)
    _, member = request_member(app, db)
    assert EMAIL in get(admin, PANEL+'?q=MEMBER@EXAMPLE.COM&status=pending').text
    assert EMAIL not in get(admin, PANEL+'?q=MEMBER@EXAMPLE.COM&status=active').text
    assert 'No accounts match these filters' in get(admin, PANEL+'?q=.*').text
    assert get(admin, PANEL+'?status=invalid').status_code == 400
    assert get(admin, PANEL+'?id=invalid').status_code == 404
    template = {k:v for k,v in member.items() if k != '_id'}
    db.users.insert_many([{**template, 'name':f'Fixture {i:02}', 'email':f'fixture-{i}@example.com'} for i in range(30)])
    first = get(admin, PANEL+'?q=Fixture&status=pending')
    assert first.text.count('class="user-name"') == 25
    assert 'q=Fixture' in first.text and 'Next page' in first.text
    second = get(admin, PANEL+'?q=Fixture&status=pending&page=2')
    assert second.text.count('class="user-name"') == 5
    assert EMAIL not in first.text and EMAIL not in second.text


def test_latest_login_tracks_success_not_failed_attempts_or_page_views(env, monkeypatch):
    app, db = env
    admin = owner(app)
    assert db.users.find_one({'owner': True})['last_login_at']
    # Use a future timestamp for the fixture to avoid the existing admin session expiry.
    later = datetime(2027, 7, 1, 11, 30, tzinfo=timezone.utc)
    monkeypatch.setattr('app.now', lambda: later)
    client = app.test_client()
    assert post(client, '/login', {'email':ADMIN, 'password':PW}).status_code == 303
    assert db.users.find_one({'owner':True})['last_login_at'] == later
    assert get(client, '/account').status_code == 200
    assert post(app.test_client(), '/login', {'email':ADMIN, 'password':'wrong password'}).status_code == 401
    assert db.users.find_one({'owner':True})['last_login_at'] == later
    page = get(client, PANEL)
    assert '01 Jul 2027' in page.text and '12:30 BST' in page.text
    monkeypatch.setattr('app.now', lambda: later.replace(hour=12))
    assert post(client, '/account', {'action':'password', 'current':PW,
        'password':'a completely different password', 'confirm':'a completely different password'}).status_code == 303
    assert db.users.find_one({'owner':True})['last_login_at'] == later


def test_history_fallback_is_successful_authentication_only_and_read_only(env):
    app, db = env
    admin = owner(app)
    _, member = request_member(app, db)
    target = str(member['_id'])
    event = {'target_id':target, 'action':'Sign in', 'outcome':'Succeeded', 'http_status':303}
    recorded = datetime(2026, 12, 1, 8, 5, tzinfo=timezone.utc)
    db.security_events.insert_many([
        {**event, 'at':recorded},
        {**event, 'at':recorded.replace(day=2), 'outcome':'Rejected', 'http_status':401},
        {**event, 'at':recorded.replace(day=3), 'action':'Access approved'},
    ])
    page = get(admin, PANEL+'?id='+target)
    assert '01 Dec 2026' in page.text and '08:05 GMT' in page.text
    assert '02 Dec 2026' not in page.text and '03 Dec 2026' not in page.text
    assert 'last_login_at' not in db.users.find_one({'_id':member['_id']})
    db.security_events.delete_many({'target_id':target})
    assert 'Not recorded' in get(admin, PANEL+'?q='+EMAIL).text


def test_unified_permission_controls_preserve_authorisation(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    activate(member, issue(admin, user['_id']))
    uid = str(user['_id'])
    assert get(member, PANEL).status_code == 403
    assert get(app.test_client(), PANEL).status_code == 302
    assert post(admin, '/planning/feedback-access', {'id':uid, 'enabled':'yes'}).status_code == 303
    assert get(member, '/planning/feedback').status_code == 200
    assert 'Save feedback access' in get(admin, PANEL+'?id='+uid).text
    assert 'Feedback: Yes' in get(admin, PANEL).text
    user = db.users.find_one({'_id':user['_id']})
    assert post(admin, PANEL, {'id':uid, 'revision':user['version'], 'role':'member',
        'pbr_access':'yes', **MEMBERSHIP}).status_code == 303
    saved = db.users.find_one({'_id':user['_id']})
    assert saved['performance_feedback_approval'] and saved['pbr_access']
    assert post(admin, PANEL, {'id':uid, 'revision':user['version'], 'role':'viewer', **MEMBERSHIP}).status_code == 409
    # An ordinary administrator can approve members but cannot grant feedback access.
    db.users.update_one({'_id':user['_id']}, {'$set':{'role':'admin'}})
    reviewer = app.test_client()
    assert post(reviewer, '/login', {'email':EMAIL, 'password':PW}).status_code == 303
    assert 'Save feedback access' not in get(reviewer, PANEL+'?id='+uid).text
    assert post(reviewer, '/planning/feedback-access', {'id':uid, 'enabled':'yes'}, '/account').status_code == 403
    owner_id = str(db.users.find_one({'owner':True})['_id'])
    assert 'Save user permissions' not in get(reviewer, PANEL+'?id='+owner_id).text
    assert post(reviewer, '/review/'+owner_id, {'action':'revoke'}, '/account').status_code == 403


def test_account_activation_records_first_login(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    assert 'last_login_at' not in user
    token = issue(admin, user['_id'])
    assert 'last_login_at' not in db.users.find_one({'_id':user['_id']})
    activate(member, token)
    assert db.users.find_one({'_id':user['_id']})['last_login_at']
