"""Submission identities belong to forms, not every future visit in a browser."""
import re
from io import BytesIO

import pytest

from test_accounts import env
from test_feedback import PUBLIC, public_get, submit


def fields(page, **values):
    return {
        'csrf_token': re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode(),
        'submission': re.search(rb'name="submission" value="([^"]+)"', page.data)[1].decode(),
        'title': 'Another observation', 'body': 'New feedback from the same browser',
        **values,
    }


def send(client, data):
    return client.post('/feedback', data=data, base_url=PUBLIC,
                       headers={'Referer': PUBLIC+'/feedback'})


@pytest.mark.parametrize('previous_state', ['Received', 'Closed', 'deleted'])
def test_returning_to_blank_form_saves_new_feedback(env, previous_state):
    app, db = env
    client, original = submit(app, db, response_requested='')
    patch = {'deleted': True} if previous_state == 'deleted' else {'status': previous_state}
    db.feedback_cases.update_one({'_id': original['_id']}, {'$set': patch})
    data = fields(public_get(client))
    assert data['submission'] != original['_id']
    result = send(client, data)
    assert result.status_code == 303
    saved = db.feedback_cases.find_one({'_id': data['submission']})
    assert saved['title'] == data['title'] and saved['reference'] != original['reference']
    assert db.feedback_cases.count_documents({}) == 2
    assert data['title'] in public_get(client, result.location).text


def test_deleted_submission_retry_preserves_new_entries_for_confirmation(env):
    app, db = env
    client, original = submit(app, db, response_requested='')
    data = fields(public_get(client), submission=original['_id'],
                  location_mode='manual', location_detail='North of York',
                  location_latitude='54.02', location_longitude='-1.1')
    db.feedback_cases.update_one({'_id': original['_id']}, {'$set': {'deleted': True}})
    response = send(client, data)
    assert response.status_code == 400
    assert 'Your feedback has not been submitted' in response.text
    assert data['title'] in response.text and data['body'] in response.text
    assert 'North of York' in response.text and 'value="54.02"' in response.text
    assert 'href="/login"' not in response.text
    assert db.feedback_cases.count_documents({}) == 1
    refreshed = fields(response, **{k: v for k, v in data.items() if k not in ('csrf_token', 'submission')})
    assert refreshed['submission'] != original['_id']
    assert send(client, refreshed).status_code == 303
    assert send(client, refreshed).status_code == 303
    assert db.feedback_cases.count_documents({}) == 2
    assert db.feedback_cases.find_one({'_id': original['_id']})['deleted']


def test_two_open_forms_and_retries_keep_separate_identities(env):
    app, db = env
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True, FEEDBACK_BASE_URL=PUBLIC)
    client = app.test_client()
    first = fields(public_get(client), title='First observation')
    second = fields(public_get(client, '/feedback?new=1'), title='Second observation')
    assert first['submission'] != second['submission']
    assert send(client, first).status_code == 303
    assert send(client, second).status_code == 303
    assert send(client, first).status_code == 303
    assert send(client, second).status_code == 303
    assert db.feedback_cases.count_documents({}) == 2
    assert {c['title'] for c in db.feedback_cases.find({})} == {'First observation', 'Second observation'}


def test_other_browser_cannot_claim_submission_by_id(env):
    app, db = env
    _, original = submit(app, db, response_requested='')
    stranger = app.test_client()
    data = fields(public_get(stranger), submission=original['_id'])
    assert send(stranger, data).status_code == 400
    assert original['body'] not in public_get(stranger, '/feedback/track').text
    assert db.feedback_cases.count_documents({}) == 1


def test_legacy_deleted_form_refreshes_and_requests_attachment_reselection(env):
    app, db = env
    client, original = submit(app, db, response_requested='')
    data = fields(public_get(client), submission=original['_id'],
                  attachments=(BytesIO(b'Fixture evidence'), 'evidence.txt'))
    # A browser cookie from before this fix has only the single submission ID.
    with client.session_transaction(base_url=PUBLIC) as session:
        session.pop('feedback_submissions', None)
        session['feedback_submission'] = original['_id']
    db.feedback_cases.update_one({'_id': original['_id']}, {'$set': {'deleted': True}})
    response = send(client, data)
    assert response.status_code == 400
    assert 'Please select your attachments again.' in response.text
    assert data['body'] in response.text
    assert db.feedback_cases.count_documents({}) == 1
    assert db.feedback_attachments.count_documents({}) == 0


def test_concurrent_deletion_returns_recoverable_form(env, monkeypatch):
    from werkzeug.exceptions import NotFound
    app, db = env
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True, FEEDBACK_BASE_URL=PUBLIC)
    client = app.test_client()
    data = fields(public_get(client))
    service = app.extensions['feedback']
    def deletion(case):
        db.feedback_cases.update_one({'_id': case['_id']}, {'$set': {'deleted': True}})
        raise NotFound()
    monkeypatch.setattr(service, 'finish_events', deletion)
    result = send(client, data)
    assert result.status_code == 400 and data['body'] in result.text
    assert 'Your feedback has not been submitted' in result.text
    assert db.feedback_cases.count_documents({'deleted': {'$ne': True}}) == 0
