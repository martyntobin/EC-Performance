"""Migration checks use mocked accounts and synthetic frontend data only."""
from pathlib import Path
from test_accounts import env, owner, request_member, issue, activate, get, post, BASE, ADMIN, PW

GR = 'https://gr.ecperformance.co.uk'


def test_requires_toolkit_login_for_page_and_every_asset(env):
    app, _ = env
    c = app.test_client()
    for asset in ['', 'app.js', 'ocr/lang/eng.traineddata.gz']:
        r = get(c, '/golden-rules/' + asset)
        assert r.status_code == 302 and r.location == '/login'
        assert r.headers['Cache-Control'] == 'no-store'


def test_existing_owner_can_load_tool_and_approved_member_cannot(env):
    app, db = env
    c = owner(app)
    r = get(c, '/golden-rules/')
    assert r.status_code == 200
    assert b'VIS one-page summary' in r.data and b'Restore workspace' in r.data
    member, user = request_member(app, db)
    activate(member, issue(c, str(user['_id'])))
    for asset in ['', 'app.js', 'ocr/core/tesseract-core-lstm.wasm.js']:
        assert get(member, '/golden-rules/' + asset).status_code == 403


def test_tool_headers_are_scoped_and_all_dependencies_are_same_origin(env):
    app, _ = env
    c = owner(app)
    tool = get(c, '/golden-rules/')
    assert "worker-src 'self' blob:" in tool.headers['Content-Security-Policy']
    assert "img-src 'self' data: blob:" in tool.headers['Content-Security-Policy']
    assert tool.headers['X-Frame-Options'] == 'DENY'
    portal = get(c, '/workspace')
    assert 'worker-src' not in portal.headers['Content-Security-Policy']
    assert "style-src 'self';" in portal.headers['Content-Security-Policy']
    for path in ['app.js','mail-reader.js','pdf-reader.js','pdf.worker.min.mjs','snapshot-reader.js','ocr/worker.min.js','ocr/core/tesseract-core-lstm.wasm.js']:
        r = get(c, '/golden-rules/' + path)
        assert r.status_code == 200, path
        assert 'javascript' in r.headers['Content-Type'], path
        assert r.headers['Cache-Control'] == 'private, max-age=3600'
    language = get(c, '/golden-rules/ocr/lang/eng.traineddata.gz')
    assert language.status_code == 200 and language.data[:2] == b'\x1f\x8b'
    assert 'Content-Encoding' not in language.headers


def test_private_supplied_emails_screenshots_and_path_traversal_are_unavailable(env):
    app, _ = env
    c = owner(app)
    for path in ['provided-start-of-day.txt','tsrdb-supplied-snapshot.webp','../app.py','%2e%2e/app.py','package.json']:
        assert get(c, '/golden-rules/' + path).status_code == 404


def test_gr_host_opens_tool_directly_and_redirects_back_after_sign_in(env):
    app, db = env
    owner(app)
    c = app.test_client()
    assert c.get('/', base_url=GR).location == '/golden-rules/'
    login = c.get('/golden-rules/', base_url=GR)
    assert login.status_code == 302 and login.location == '/login'
    import re
    page = c.get('/login', base_url=GR)
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()
    signed = c.post('/login', base_url=GR, data={'email':ADMIN,'password':PW,'csrf_token':csrf}, headers={'Referer':GR+'/login'})
    assert signed.status_code == 303 and signed.location == '/workspace'
    assert c.get('/workspace', base_url=GR).location == '/golden-rules/'
    assert c.get('/golden-rules/', base_url=GR).status_code == 200
    assert c.get('/planning', base_url=GR).status_code == 404
    assert c.get('/register', base_url=GR).status_code == 404


def test_toolkit_link_is_owner_only_and_existing_account_routes_stay_local(env):
    app, db = env
    c = owner(app)
    assert b'https://gr.ecperformance.co.uk' in get(c, '/workspace').data
    member, user = request_member(app, db)
    activate(member, issue(c, str(user['_id'])))
    assert b'https://gr.ecperformance.co.uk' not in get(member, '/workspace').data
    assert get(c, '/').location == '/workspace'


def test_revoked_owner_session_cannot_continue_loading_tool(env):
    app, db = env
    c = owner(app)
    db.users.update_one({'email':ADMIN},{'$set':{'status':'revoked'}})
    assert get(c, '/golden-rules/').status_code == 302
