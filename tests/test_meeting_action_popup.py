"""Meeting actions save in place without silently upgrading stale meeting drafts."""
import html

import pytest
from werkzeug.exceptions import Conflict

from test_accounts import env, owner, get, ADMIN, BASE
from test_planning import MEMBERSHIP
from test_meetings import schedule, change, hidden
from test_meeting_access import colleague


def popup(client, row, item=None):
    path = '/planning/meetings/' + row['_id'] + '/create-action?modal=1&meeting_revision=' + str(row['revision'])
    if item:
        path += '&item_id=' + item['id']
    page = get(client, path)
    assert page.status_code == 200, page.text
    data = {'meeting_creation_token': html.unescape(hidden(page, 'meeting_creation_token')),
        'csrf_token': html.unescape(hidden(page, 'csrf_token')), 'title': 'Agreed meeting deliverable',
        'description': 'Check and report back', 'due_date': '2026-12-20', 'owner_contact': ADMIN,
        'forum_id': row['forum_id'], 'status': 'Open', **MEMBERSHIP}
    return path, data, page


def submit(client, path, data):
    return client.post(path, data=data, base_url=BASE, headers={'Referer': BASE + path})


@pytest.mark.parametrize('from_agenda', [False, True])
def test_popup_saves_shared_action_returns_current_list_and_retries_without_duplicates(env, from_agenda):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    item = row['agenda'][1] if from_agenda else None
    path, data, page = popup(client, row, item)
    if item:
        assert 'value="Resource resilience"' in page.text
    response = submit(client, path, data)
    assert response.status_code == 200 and response.is_json
    result = response.json
    action = db.planning_records.find_one({'source_meeting_id': row['_id']})
    assert action['forum_id'] == row['forum_id'] and action['owner_email'] == ADMIN
    assert action.get('source_meeting_agenda_id') == (item['id'] if item else None)
    assert result['previous_revision'] == row['revision'] and result['revision'] == row['revision'] + 1
    assert not result['conflict']
    assert action['reference'] in result['html'] and data['title'] in result['html']
    assert 'Meeting action created' in result['html'] and 'Actions not reviewed' in result['html']
    assert db.assignment_mail.find_one({'record_id': action['_id']})['status'] == 'pending'
    retry = submit(client, path, data)
    assert retry.status_code == 200 and retry.json == result
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 1
    assert db.meetings.find_one({'_id': row['_id']})['revision'] == row['revision'] + 1
    # A later replay still succeeds, but must not rebase the browser's unfinished notes.
    current = db.meetings.find_one({'_id': row['_id']})
    assert change(client, db, current, operation='minutes', summary='Another editor saved this.')[0].status_code == 303
    retry = submit(client, path, data)
    assert retry.status_code == 200 and retry.json['conflict']
    assert retry.json['previous_revision'] == row['revision']


@pytest.mark.parametrize('invalid, message', [
    ({'owner_contact': ''}, 'Assign an owner'),
    ({'due_date': 'invalid'}, 'date'),
    ({'status': 'Closed', 'comment': 'Fixture closing reason'}, 'Create the action as Open'),
])
def test_popup_validation_retains_entries_and_token_for_a_corrected_save(env, invalid, message):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    path, data, _ = popup(client, row)
    response = submit(client, path, {**data, **invalid})
    assert response.status_code == 400 and 'planning-form' in response.text
    assert message in response.text
    assert data['title'] in response.text and data['description'] in response.text
    assert hidden(response, 'meeting_creation_token') == data['meeting_creation_token']
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 0
    assert submit(client, path, data).status_code == 200


def test_stale_popup_get_and_post_block_writes_and_do_not_upgrade_meeting_revision(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    path, data, _ = popup(client, row)
    assert change(client, db, row, operation='minutes', summary='Saved by another editor.')[0].status_code == 303
    for response in (get(client, path), submit(client, path, data)):
        assert response.status_code == 409 and response.json['conflict']
        assert 'Copy any unfinished notes' in response.json['error']
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 0
    saved = db.meetings.find_one({'_id': row['_id']})
    assert saved['summary'] == 'Saved by another editor.' and saved['revision'] == row['revision'] + 1


def test_popup_compare_and_swap_conflict_returns_json_without_creating_an_action(env, monkeypatch):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    path, data, _ = popup(client, row)
    monkeypatch.setattr(app.extensions['meetings'], 'update', lambda *a, **kw: (_ for _ in ()).throw(Conflict()))
    response = submit(client, path, data)
    assert response.status_code == 409 and response.json['conflict']
    assert not db.planning_records.find_one({'source_meeting_id': row['_id']})


def test_popup_binds_token_to_user_and_agenda_and_enforces_csrf_and_current_access(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    item = row['agenda'][0]
    path, data, _ = popup(client, row, item)
    assert submit(client, path, {**data, 'csrf_token': 'bad'}).status_code == 400
    assert submit(client, path, {**data, 'meeting_creation_token': 'bad'}).status_code == 400
    assert submit(client, path.replace(item['id'], row['agenda'][1]['id']), data).status_code == 400
    delegate, person = colleague(app, db)
    db.planning_lookups.update_one({'_id': row['forum_id']}, {'$set': {'meeting_manager_ids': [str(person['_id'])]}})
    _, delegate_data, _ = popup(delegate, row, item)
    assert submit(delegate, path, {**delegate_data, 'meeting_creation_token': data['meeting_creation_token']}).status_code == 400
    db.planning_lookups.update_one({'_id': row['forum_id']}, {'$set': {'meeting_manager_ids': []}})
    assert submit(delegate, path, delegate_data).status_code == 403
    assert not db.planning_records.find_one({'source_meeting_id': row['_id']})


def test_popup_recovers_interrupted_shared_tracker_sync_on_same_token_retry(env, monkeypatch):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    path, data, _ = popup(client, row)
    queue = app.extensions['assignments'].queue_record
    monkeypatch.setattr(app.extensions['assignments'], 'queue_record', lambda *a, **kw: (_ for _ in ()).throw(RuntimeError('interrupted')))
    with pytest.raises(RuntimeError):
        submit(client, path, data)
    monkeypatch.setattr(app.extensions['assignments'], 'queue_record', queue)
    response = submit(client, path, data)
    assert response.status_code == 200 and not response.json['conflict']
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 1
    saved = db.meetings.find_one({'_id': row['_id']})
    assert saved['revision'] == row['revision'] + 1 and not saved['pending_actions']


def test_meeting_detail_supplies_modal_controls_and_full_page_fallback_links(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    page = get(client, '/planning/meetings/' + row['_id'])
    assert 'data-meeting-action-dialog' in page.text and '/static/meeting_actions.js' in page.text
    assert 'data-meeting-revision="1"' in page.text
    assert page.text.count('data-meeting-add-action') == len(row['agenda']) + 1
    assert '/static/rail_maps.js' in page.text and '/static/headcodes.js' in page.text
    assert get(client, '/planning/meetings/' + row['_id'] + '/create-action').status_code == 200
