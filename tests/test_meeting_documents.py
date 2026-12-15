"""Recording links and durable documents follow meeting viewing and management rights."""
import html
import io
import re

import pytest
from openpyxl import load_workbook
from pymongo.errors import PyMongoError
from werkzeug.exceptions import Conflict

from app import create_app
from feedback_attachments import MAX_REQUEST_BYTES
from test_accounts import env, owner, get, post, BASE
from test_meeting_access import colleague, configure
from test_meetings import schedule, hidden, minutes, change
from test_feedback_attachments import PDF, PNG, office


def upload_token(client, row):
    return html.unescape(hidden(get(client, '/planning/meetings/' + row['_id']), 'upload_token'))


def resource_post(client, row, suffix, data, json=True):
    csrf = html.unescape(hidden(get(client, '/account'), 'csrf_token'))
    return client.post('/planning/meetings/' + row['_id'] + suffix, base_url=BASE,
        data={'revision': row['revision'], 'csrf_token': csrf, **data},
        headers={'Referer': BASE + '/account', **({'Accept': 'application/json'} if json else {})})


def files():
    return [(io.BytesIO(PDF), 'evidence.pdf', 'application/pdf')]


def upload(client, row, token=None, selected=None, **values):
    return resource_post(client, row, '/attachments', {'upload_token': token or upload_token(client, row),
        'attachments': files() if selected is None else selected, **values})


def test_meeting_sections_start_closed_for_editors_and_readers(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    reader, _ = colleague(app, db, role='viewer')
    for client in (admin, reader):
        page = get(client, '/planning/meetings/' + row['_id'])
        for name, heading, content in [
            ('recording', 'Teams recording', 'data-meeting-recording-view'),
            ('documents', 'Documents &amp; attachments', 'data-meeting-documents-list'),
            ('actions', 'Actions and deliverables', 'data-meeting-actions-list'),
        ]:
            panel = re.search(rf'<details class="meeting-card meeting-section" id="meeting-{name}">(.*?)</details>', page.text, re.S)
            assert panel and f'<summary><h2>{heading}' in panel[1]
            assert content in panel[1].split('</summary>')[1]
        assert ('data-meeting-add-action' in panel[1]) == (client is admin)


@pytest.mark.parametrize('path,section', [('/recording', 'recording'), ('/attachments', 'documents')])
def test_resource_error_expands_only_the_relevant_meeting_section(env, path, section):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    data = {'recording_url': 'http://invalid.example'} if path == '/recording' else {'upload_token': upload_token(admin, row)}
    response = resource_post(admin, row, path, data, json=False)
    assert response.status_code == 400
    opened = re.findall(r'<details class="meeting-card meeting-section" id="meeting-(\w+)" open>', response.text)
    assert opened == [section]


def test_existing_notes_use_new_label_without_rewriting_content(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    _, row = minutes(admin, db, row)
    original = row['summary']
    page = get(admin, '/planning/meetings/' + row['_id'])
    assert 'Meeting Key Notes' in page.text and original in page.text
    assert 'Summary of meeting' not in page.text and 'Save meeting notes' in page.text
    reader, _ = colleague(app, db, role='viewer')
    readonly = get(reader, '/planning/meetings/' + row['_id'])
    assert 'Meeting Key Notes' in readonly.text and original in readonly.text
    assert 'name="recording_url"' not in readonly.text and 'type="file"' not in readonly.text
    assert 'name="recording_url"' not in get(admin, '/planning/meetings/new').text
    assert db.meetings.find_one({'_id': row['_id']})['summary'] == original


@pytest.mark.parametrize('link', [
    'https://teams.microsoft.com/l/meetingrecap?chatId=fixture&tenantId=example',
    'https://lner.sharepoint.com/:v:/r/sites/meeting/recording.mp4?web=1',
    'https://company-my.sharepoint.com/personal/chair/Documents/recording.mp4',
])
def test_recording_link_save_keeps_notes_and_is_in_reports(env, link):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    _, row = minutes(admin, db, row)
    before = row['revision']
    response = resource_post(admin, row, '/recording', {'recording_url': link})
    assert response.status_code == 200 and response.json['previous_revision'] == before
    assert response.json['revision'] == before + 1 and not response.json['conflict']
    saved = db.meetings.find_one({'_id': row['_id']})
    assert saved['recording_url'] == link and saved['summary'] == row['summary']
    assert saved['history'][-1]['action'] == 'Teams recording link updated'
    assert 'Open Teams recording' in response.json['html']
    report = get(admin, '/planning/meetings/report?period_id=' + row['period_id'])
    assert 'Open Teams recording' in report.text
    book = load_workbook(io.BytesIO(get(admin, '/planning/meetings/report.xlsx?period_id=' + row['period_id']).data))
    assert book['Meeting outcomes']['H1'].value == 'Meeting Key Notes'
    assert book['Meeting outcomes']['P2'].value == link
    assert book['Meeting outcomes']['H2'].value == row['summary']
    removed = resource_post(admin, saved, '/recording', {'recording_url': ''})
    assert removed.status_code == 200 and not db.meetings.find_one({'_id': row['_id']})['recording_url']


@pytest.mark.parametrize('link', ['javascript:alert(1)', 'data:text/html,<script>x</script>',
    'http://teams.microsoft.com/recording', '//teams.microsoft.com/recording',
    'https://user:password@teams.microsoft.com/recording', 'https://@teams.microsoft.com/recording',
    'https://teams.microsoft.com:bad/recording', 'https://', 'https://teams.microsoft.com/one\ntwo'])
def test_bad_recording_urls_do_not_change_the_meeting(env, link):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    response = resource_post(admin, row, '/recording', {'recording_url': link})
    assert response.status_code == 400 and 'HTTPS' in response.json['error']
    assert db.meetings.find_one({'_id': row['_id']})['revision'] == row['revision']


def test_documents_are_stored_separately_reused_on_retry_and_survive_restart(env):
    app, db = env
    admin = owner(app)
    row, data = schedule(admin, db)
    token = upload_token(admin, row)
    selected = [(io.BytesIO(PDF), '../../meeting evidence.pdf', 'application/pdf'),
        (io.BytesIO(office()), 'agenda.docx', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document')]
    response = upload(admin, row, token, selected)
    assert response.status_code == 200 and not response.json['conflict']
    saved = db.meetings.find_one({'_id': row['_id']})
    assert len(saved['attachments']) == 2 and db.meeting_attachments.count_documents({}) == 2
    assert [item['name'] for item in saved['attachments']] == ['meeting_evidence.pdf', 'agenda.docx']
    assert 'data' not in str(saved['attachments']) and 'Binary(' not in str(saved['history'])
    identity = saved['attachments'][0]['id']
    path = '/planning/meetings/' + row['_id'] + '/attachments/' + identity
    downloaded = get(admin, path)
    assert downloaded.data == PDF and downloaded.mimetype == 'application/octet-stream'
    assert downloaded.headers['Content-Disposition'].startswith('attachment;')
    assert downloaded.headers['X-Content-Type-Options'] == 'nosniff'
    assert downloaded.headers['Cache-Control'] == 'no-store'
    retry = upload(admin, row, token, [(io.BytesIO(b'malicious retry'), 'replacement.exe', 'application/octet-stream')])
    assert retry.status_code == 200 and retry.json['revision'] == saved['revision']
    assert db.meeting_attachments.count_documents({}) == 2
    assert db.meetings.find_one({'_id': row['_id']})['attachments'] == saved['attachments']
    # Scheduling retries from an older form cannot clear later uploaded documents.
    assert post(admin, '/planning/meetings/new', data).status_code == 303
    assert db.meetings.find_one({'_id': row['_id']})['attachments'] == saved['attachments']
    fresh = create_app(dict(app.config), db)
    reader, _ = colleague(fresh, db, role='viewer')
    assert get(reader, path).data == PDF
    assert get(fresh.test_client(), path).status_code == 302


def test_upload_requires_current_forum_management_but_all_approved_users_can_download(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    assert upload(admin, row).status_code == 200
    saved = db.meetings.find_one({'_id': row['_id']})
    for role in ['member', 'viewer', 'admin']:
        reader, _ = colleague(app, db, email=role + '@example.com', role=role)
        page = get(reader, '/planning/meetings/' + row['_id'])
        assert 'evidence.pdf' in page.text and 'Upload documents' not in page.text and 'Save recording link' not in page.text
        path = '/planning/meetings/' + row['_id'] + '/attachments/' + saved['attachments'][0]['id']
        assert get(reader, path).data == PDF
        assert upload(reader, saved, token='forged').status_code == 403
        assert resource_post(reader, saved, '/recording', {'recording_url': 'https://teams.microsoft.com/test'}).status_code == 403
    other, _ = schedule(admin, db, db.planning_lookups.find_one({'_id': row['forum_id']}), title='Other meeting')
    assert get(admin, '/planning/meetings/' + other['_id'] + '/attachments/' + saved['attachments'][0]['id']).status_code == 404


def test_upload_token_is_bound_to_meeting_user_and_csrf(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    token = upload_token(admin, row)
    other, _ = schedule(admin, db, db.planning_lookups.find_one({'_id': row['forum_id']}), title='Other meeting')
    assert upload(admin, other, token).status_code == 400
    manager, person = colleague(app, db)
    selected = db.planning_lookups.find_one({'_id': row['forum_id']})
    assert configure(admin, db, selected, meeting_manager_ids=[str(person['_id'])]).status_code == 303
    assert upload(manager, row, token).status_code == 400
    bad_csrf = upload(admin, row, token, csrf_token='forged')
    assert bad_csrf.status_code == 400 and db.meeting_attachments.count_documents({}) == 0


@pytest.mark.parametrize('selected', [[], [(b'', 'empty.pdf')], [(b'MZ fake pdf', 'fake.pdf')],
    [(PDF, 'proof.pdf'), (b'<script>x</script>', 'page.html')], [(PDF, str(i) + '.pdf') for i in range(6)]])
def test_invalid_batches_save_neither_metadata_nor_blobs(env, selected):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    response = upload(admin, row, selected=[(io.BytesIO(data), name) for data, name in selected])
    assert response.status_code == 400 and response.json['error']
    assert not db.meetings.find_one({'_id': row['_id']})['attachments']
    assert db.meeting_attachments.count_documents({}) == 0


def test_stale_requests_and_staged_blobs_cannot_overwrite_notes_or_be_downloaded(env, monkeypatch):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    token = upload_token(admin, row)
    _, newer = minutes(admin, db, row)
    assert upload(admin, row, token).status_code == 409
    assert resource_post(admin, row, '/recording', {'recording_url': 'https://teams.microsoft.com/test'}).status_code == 409
    assert db.meeting_attachments.count_documents({}) == 0
    update = app.extensions['meetings'].update
    monkeypatch.setattr(app.extensions['meetings'], 'update', lambda *a, **kw: (_ for _ in ()).throw(Conflict()))
    response = upload(admin, newer, token)
    assert response.status_code == 409 and response.json['conflict']
    blob = db.meeting_attachments.find_one({})
    assert get(admin, '/planning/meetings/' + row['_id'] + '/attachments/' + blob['_id']).status_code == 404
    assert db.meetings.find_one({'_id': row['_id']})['summary'] == newer['summary']
    monkeypatch.setattr(app.extensions['meetings'], 'update', update)
    assert upload(admin, newer, token).status_code == 200
    assert db.meeting_attachments.count_documents({}) == 1


def test_interrupted_storage_does_not_publish_partial_batch_and_retry_recovers(env, monkeypatch):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    token = upload_token(admin, row)
    original = db.meeting_attachments.update_one
    calls = []
    def interrupted(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise PyMongoError('fixture interruption')
        return original(*args, **kwargs)
    monkeypatch.setattr(db.meeting_attachments, 'update_one', interrupted)
    selected = [(io.BytesIO(PDF), 'proof.pdf'), (io.BytesIO(PNG), 'picture.png')]
    assert upload(admin, row, token, selected).status_code == 503
    assert not db.meetings.find_one({'_id': row['_id']})['attachments']
    monkeypatch.setattr(db.meeting_attachments, 'update_one', original)
    selected = [(io.BytesIO(PDF), 'proof.pdf'), (io.BytesIO(PNG), 'picture.png')]
    assert upload(admin, row, token, selected).status_code == 200
    assert len(db.meetings.find_one({'_id': row['_id']})['attachments']) == 2
    assert db.meeting_attachments.count_documents({}) == 2


def test_upload_limits_do_not_expand_other_forms(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    assert upload(admin, row, selected=[(io.BytesIO(b'x' * 40000), 'notes.txt')]).status_code == 200
    saved = db.meetings.find_one({'_id': row['_id']})
    assert upload(admin, saved, selected=[(io.BytesIO(b'x' * (MAX_REQUEST_BYTES + 1)), 'huge.txt')]).status_code == 413
    assert len(db.meetings.find_one({'_id': row['_id']})['attachments']) == 1
    assert admin.post('/login', base_url=BASE, data={'email': 'x' * 40000}).status_code == 413


def test_confirmation_preserves_recording_and_documents_in_its_snapshot(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    assert resource_post(admin, row, '/recording', {'recording_url': 'https://teams.microsoft.com/recap/fixture'}).status_code == 200
    row = db.meetings.find_one({'_id': row['_id']})
    token = upload_token(admin, row)
    assert upload(admin, row, token).status_code == 200
    row = db.meetings.find_one({'_id': row['_id']})
    _, row = minutes(admin, db, row)
    _, row = change(admin, db, row, operation='status', status='Held')
    response, row = change(admin, db, row, operation='status', status='Confirmed')
    assert response.status_code == 303
    snapshot = row['confirmed_versions'][0]
    assert snapshot['recording_url'] == row['recording_url'] and snapshot['attachments'] == row['attachments']
    assert upload(admin, row, token).status_code == 200  # Safe replay of the committed upload.
    assert upload(admin, row, token=app.extensions['meetings'].document_signer.dumps({'id': 'a' * 32,
        'meeting': row['_id'], 'by': row['created_by']})).status_code == 400
    assert resource_post(admin, row, '/recording', {'recording_url': ''}).status_code == 400
