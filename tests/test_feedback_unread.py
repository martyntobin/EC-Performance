import re
import uuid

from test_accounts import env, get, post, BASE, request_member, issue, activate
from test_feedback import owner, submit, public_get, public_post


def add_message(submitter, body='Additional evidence'):
    page = public_get(submitter, '/feedback/track')
    mid = re.search(rb'name="message_id" value="([^"]+)"', page.data)[1].decode()
    assert public_post(submitter, '/feedback/track', {'message_id': mid, 'body': body},
                       form='/feedback/track').status_code == 303


def read(client, case, ids):
    path = '/planning/feedback/' + case['_id']
    page = get(client, path)
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()
    return client.post(path + '/conversation/read', data={'message_id': ids, 'csrf_token': csrf},
                       base_url=BASE, headers={'Referer': BASE + path, 'Accept': 'application/json'})


def test_unread_only_clears_on_open_for_each_manager_and_returns_for_next_message(env, monkeypatch):
    app, db = env
    monkeypatch.setattr('feedback_mail.urlopen', lambda *a, **kw: (_ for _ in ()).throw(AssertionError('No email')))
    admin = owner(app)
    colleague, person = request_member(app, db)
    assert activate(colleague, issue(admin, person['_id'])).status_code == 303
    db.users.update_one({'_id': person['_id']}, {'$set': {'performance_feedback_approval': True}})
    submitter, case = submit(app, db)
    add_message(submitter)
    path = '/planning/feedback/' + case['_id']
    mid = db.feedback_messages.find_one({'feedback_id': case['_id']})['_id']
    for client in (admin, colleague):
        assert 'New message</a>' in get(client, '/planning/feedback').text
        assert 'data-feedback-unread' in get(client, path).text
    # Saving unrelated management details must not dismiss an unread message.
    saved = db.feedback_cases.find_one({'_id': case['_id']})
    assert post(admin, path, {'action': 'status', 'status': saved['status'],
                              'revision': saved['revision']}).status_code == 303
    assert 'data-feedback-unread' in get(admin, path).text
    before = db.feedback_cases.find_one({'_id': case['_id']})
    notifications = list(db.feedback_mail.find({}))
    assert read(admin, case, [mid]).json == {'unread': False}
    assert read(admin, case, [mid]).json == {'unread': False}
    assert 'data-feedback-unread' not in get(admin, path).text
    assert 'New message</a>' not in get(admin, '/planning/feedback').text
    assert 'data-feedback-unread' in get(colleague, path).text
    assert db.feedback_cases.find_one({'_id': case['_id']}) == before
    assert list(db.feedback_mail.find({})) == notifications
    add_message(submitter, 'A newer message')
    assert 'New message</a>' in get(admin, '/planning/feedback').text
    assert read(admin, case, [mid]).json == {'unread': True}  # An older page cannot clear the new arrival.


def test_read_acknowledgement_is_case_scoped_and_ignores_team_messages(env):
    app, db = env; admin = owner(app)
    submitter, case = submit(app, db); add_message(submitter)
    other_submitter, other = submit(app, db); add_message(other_submitter)
    incoming = db.feedback_messages.find_one({'feedback_id': case['_id']})
    foreign = db.feedback_messages.find_one({'feedback_id': other['_id']})
    draft = {**incoming, '_id': uuid.uuid4().hex, 'kind': 'reply', 'visibility': 'draft', 'delivery': 'draft'}
    db.feedback_messages.insert_one(draft)
    assert read(admin, case, [incoming['_id'], foreign['_id'], draft['_id']]).json == {'unread': False}
    assert 'read_by' not in db.feedback_messages.find_one({'_id': foreign['_id']})
    assert 'read_by' not in db.feedback_messages.find_one({'_id': draft['_id']})


def test_read_requires_permission_csrf_and_live_case_with_non_js_fallback(env):
    app, db = env; admin = owner(app); submitter, case = submit(app, db); add_message(submitter)
    mid = db.feedback_messages.find_one({'feedback_id': case['_id']})['_id']
    path = '/planning/feedback/' + case['_id']; endpoint = path + '/conversation/read'
    assert admin.post(endpoint, data={'message_id': mid}, base_url=BASE).status_code == 400
    assert read(admin, case, []).status_code == 400
    db.users.update_one({'owner': True}, {'$set': {'performance_feedback_approval': False}})
    assert post(admin, endpoint, {'message_id': mid}, form='/workspace').status_code == 403
    assert 'read_by' not in db.feedback_messages.find_one({'_id': mid})
    db.users.update_one({'owner': True}, {'$set': {'performance_feedback_approval': True}})
    result = post(admin, endpoint, {'message_id': mid}, form=path)
    assert result.status_code == 303 and result.location.endswith('#feedback-conversation')
    db.feedback_cases.update_one({'_id': case['_id']}, {'$set': {'deleted': True}})
    assert post(admin, endpoint, {'message_id': mid}, form='/planning/feedback').status_code == 404
