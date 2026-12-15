"""Approved users share meeting visibility; management follows current forum roles."""
import io
import secrets
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from bson import ObjectId
from openpyxl import load_workbook

from app import digest
from test_accounts import env, owner, get, post, ADMIN, BASE
from test_planning import MEMBERSHIP
from test_meetings import forum, schedule, change, add_action, hidden, roster_person, checkbox_attendance


def colleague(app, db, name='Meeting delegate', email='delegate@example.com', role='member', status='active'):
    uid, token = ObjectId(), secrets.token_urlsafe(32)
    person = {'_id': uid, 'name': name, 'email': email, 'role': role, 'status': status,
        'version': 1, 'org': 'Network Rail', **MEMBERSHIP}
    db.users.insert_one(person)
    db.sessions.insert_one({'_id': digest(token), 'uid': uid, 'version': 1,
        'expires': datetime.now(timezone.utc) + timedelta(hours=2)})
    client = app.test_client()
    with client.session_transaction(base_url=BASE) as session:
        session['access'] = token
    return client, person


def configure(client, db, selected, **values):
    current = db.planning_lookups.find_one({'_id': selected['_id']})
    data = {'id': current['_id'], 'revision': current['revision'], 'name': current['name'],
        'active': 'yes' if current.get('active') else '', 'chair_contact': current.get('chair_email', ''),
        'deputy_contact': current.get('deputy_email', ''), 'meeting_managers_present': 'yes',
        'meeting_manager_ids': current.get('meeting_manager_ids', []), **values}
    return post(client, '/planning/settings/forum', data)


@pytest.mark.parametrize('role', ['chair', 'deputy', 'manager'])
def test_current_forum_roles_grant_management_and_revocation_retains_shared_viewing(env, role):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    selected = db.planning_lookups.find_one({'_id': row['forum_id']})
    client, person = colleague(app, db)
    values = {role + '_contact': person['email']} if role != 'manager' else {'meeting_manager_ids': [str(person['_id'])]}
    assert configure(admin, db, selected, **values).status_code == 303
    assert '>Meetings</a>' in get(client, '/workspace').text
    assert row['title'] in get(client, '/planning/meetings?view=past').text
    assert get(client, '/planning/meetings/' + row['_id']).status_code == 200
    token = hidden(get(client, '/planning/meetings/new'), 'creation_token')
    response, row = change(client, db, row, operation='minutes', summary='Delegate discussion', decisions='Continue', attendees=person['name'])
    assert response.status_code == 303
    assert row['history'][-1]['by'] == str(person['_id'])
    response, action, _ = add_action(client, db, row)
    assert response.status_code == 303 and action['source_meeting_id'] == row['_id']
    assert 'Source meeting' in get(client, '/planning/record/' + action['_id']).text
    # Reassignment removes management rights, including previously issued creation tokens.
    assert configure(admin, db, selected, chair_contact=ADMIN, deputy_contact='', meeting_manager_ids=[]).status_code == 303
    assert '>Meetings</a>' in get(client, '/workspace').text
    for path in ['/planning/meetings', '/planning/meetings/diary', '/planning/meetings/report',
            '/planning/meetings/report.xlsx', '/planning/meetings/' + row['_id']]:
        assert get(client, path).status_code == 200, path
    for path in ['/planning/meetings/new', '/planning/meetings/' + row['_id'] + '/create-action']:
        assert get(client, path).status_code == 403
    assert post(client, '/planning/meetings/new', {'creation_token': token, 'forum_id': selected['_id'],
        'meeting_date': '2027-01-12'}, '/account').status_code == 403
    assert post(client, '/planning/meetings/' + row['_id'], {'operation': 'minutes', 'revision': row['revision'],
        'summary': 'Revoked edit'}, '/account').status_code == 403
    shared = get(client, '/planning/record/' + action['_id'])
    assert shared.status_code == 200 and action['title'] in shared.text
    assert 'Source meeting' in shared.text and 'Delegate discussion' not in shared.text


def test_shared_filters_and_exports_do_not_grant_management_through_snapshots_or_attendance(env):
    app, db = env
    admin = owner(app)
    client, person = colleague(app, db)
    allowed = forum(admin, db, name='Assigned forum')
    protected = forum(admin, db, name='Other managed forum')
    permitted, _ = schedule(admin, db, allowed, title='Assigned meeting')
    forbidden, _ = schedule(admin, db, protected, title='Other forum meeting', chair_contact=person['email'],
        **checkbox_attendance([roster_person(person['name'], person['email'])], fid=protected['_id']))
    assert configure(admin, db, allowed, meeting_manager_ids=[str(person['_id'])]).status_code == 303
    assert '>Meetings</a>' in get(client, '/workspace').text
    period = db.planning_periods.find_one({'_id': permitted['period_id']})
    for path in ['/planning/meetings?view=past', '/planning/meetings/report?period_id=' + period['_id'],
        f"/planning/meetings/diary?year={period['year']}&period={period['number']}&view=all"]:
        page = get(client, path)
        assert page.status_code == 200 and permitted['title'] in page.text and forbidden['title'] in page.text
    for path in ['/planning/meetings?forum_id=', '/planning/meetings/report?forum_id=',
            '/planning/meetings/report.xlsx?forum_id=']:
        assert get(client, path + protected['_id']).status_code == 200
    assert get(client, '/planning/meetings/new?forum_id=' + protected['_id']).status_code == 403
    page = get(client, '/planning/meetings/' + forbidden['_id'])
    assert page.status_code == 200 and forbidden['title'] in page.text
    for label in ('Save meeting summary', 'Mark as held', 'Add action', 'Change meeting arrangements', 'Cancel meeting'):
        assert label not in page.text
    assert get(client, '/planning/meetings/' + forbidden['_id'] + '/create-action').status_code == 403
    for operation in ['minutes', 'agenda', 'remove_agenda', 'status', 'schedule']:
        response = post(client, '/planning/meetings/' + forbidden['_id'], {'revision': forbidden['revision'],
            'operation': operation, 'summary': 'Forged edit', 'forum_id': allowed['_id'], 'status': 'Held'}, '/account')
        assert response.status_code == 403, operation
    page = get(client, '/planning/meetings/new')
    assert protected['name'] not in page.text
    assert post(client, '/planning/meetings/new', {'creation_token': hidden(page, 'creation_token'),
        'forum_id': protected['_id'], 'meeting_date': '2027-01-12'}).status_code == 403
    response, unchanged = change(client, db, permitted, operation='schedule', forum_id=protected['_id'],
        meeting_date='2026-12-10', reason='Attempted forum change')
    assert response.status_code == 403 and unchanged['forum_id'] == allowed['_id']
    assert db.meetings.find_one({'_id': forbidden['_id']})['revision'] == forbidden['revision']
    book = load_workbook(io.BytesIO(get(client, '/planning/meetings/report.xlsx?period_id=' + period['_id']).data))
    titles = [book['Meeting outcomes'].cell(i, 4).value for i in range(2, book['Meeting outcomes'].max_row+1)]
    assert set(titles) == {permitted['title'], forbidden['title']}
    assert post(client, '/planning/settings/forum', {'id': protected['_id'], 'revision': 1,
        'meeting_managers_present': 'yes', 'meeting_manager_ids': [str(person['_id'])]}, '/account').status_code == 403


def test_owners_and_administrators_share_viewing_but_have_no_implicit_management_rights(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    selected = db.planning_lookups.find_one({'_id': row['forum_id']})
    client, person = colleague(app, db)
    assert configure(admin, db, selected, chair_contact=person['email'], deputy_contact='').status_code == 303
    for viewer in [client, admin]:
        assert get(viewer, '/planning/meetings/' + row['_id']).status_code == 200
        assert '>Meetings</a>' in get(viewer, '/workspace').text
    assert get(admin, '/planning/meetings/new').status_code == 403
    assert get(admin, '/planning/settings/forum').status_code == 200
    db.users.update_one({'_id': person['_id']}, {'$set': {'role': 'admin'}})
    assert configure(admin, db, selected, chair_contact=ADMIN, deputy_contact='').status_code == 303
    assert get(client, '/planning/meetings/' + row['_id']).status_code == 200
    assert get(client, '/planning/meetings/new').status_code == 403


@pytest.mark.parametrize('role', ['member', 'viewer', 'admin'])
def test_all_approved_roles_can_view_meetings_diaries_reports_and_source_links_without_assignment(env, role):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    _, row = change(admin, db, row, operation='minutes', summary='Shared discussion', decisions='Shared decision')
    _, action, _ = add_action(admin, db, row)
    client, _ = colleague(app, db, role=role)
    assert '>Meetings</a>' in get(client, '/workspace').text
    period = db.planning_periods.find_one({'_id': row['period_id']})
    paths = ['/planning/meetings?view=past', '/planning/meetings/' + row['_id'],
        '/planning/meetings/report?period_id=' + period['_id'],
        f"/planning/meetings/diary?year={period['year']}&period={period['number']}&view=all"]
    for path in paths:
        response = get(client, path)
        assert response.status_code == 200 and row['title'] in response.text
        assert get(app.test_client(), path).status_code == 302
    detail = get(client, paths[1])
    assert 'Shared discussion' in detail.text and 'Shared decision' in detail.text
    assert 'data-meeting-add-action' not in detail.text and 'name="operation"' not in detail.text
    assert 'Source meeting' in get(client, '/planning/record/' + action['_id']).text
    export = '/planning/meetings/report.xlsx?period_id=' + period['_id']
    assert get(client, export).status_code == 200
    assert get(app.test_client(), export).status_code == 302
    assert get(client, '/planning/meetings/new').status_code == 403
    assert get(client, '/planning/meetings/' + row['_id'] + '/create-action?modal=1&meeting_revision=2').status_code == 403


@pytest.mark.parametrize('status', ['pending', 'invited', 'suspended'])
def test_unactivated_or_suspended_accounts_cannot_view_shared_meetings(env, status):
    app, db = env
    row, _ = schedule(owner(app), db)
    client, _ = colleague(app, db, status=status)
    for path in ['/planning/meetings', '/planning/meetings/' + row['_id'], '/planning/meetings/report.xlsx']:
        assert get(client, path).status_code in (302, 403)


def test_forum_manager_settings_are_validated_audited_and_old_forms_preserve_managers(env):
    app, db = env
    admin = owner(app)
    selected = forum(admin, db)
    client, person = colleague(app, db)
    uid = str(person['_id'])
    assert configure(admin, db, selected, meeting_manager_ids=[uid.upper(), uid]).status_code == 303
    saved = db.planning_lookups.find_one({'_id': selected['_id']})
    assert saved['meeting_manager_ids'] == [uid]
    assert saved['history'][-1]['after']['meeting_manager_ids'] == [uid]
    page = get(admin, '/planning/settings/forum?id=' + selected['_id'])
    assert 'Nominated meeting managers' in page.text and person['name'] in page.text
    assert 'name="meeting_manager_ids" value="' + uid + '" checked' in page.text
    assert configure(admin, db, selected, meeting_manager_ids=['not-a-user']).status_code == 400
    assert db.planning_lookups.find_one({'_id': selected['_id']})['revision'] == saved['revision']
    assert post(admin, '/planning/settings/forum', {'id': selected['_id'], 'revision': saved['revision'],
        'name': selected['name'], 'active': 'yes'}).status_code == 303
    assert db.planning_lookups.find_one({'_id': selected['_id']})['meeting_manager_ids'] == [uid]
    _, pending = colleague(app, db, email='pending@example.com', status='pending')
    assert configure(admin, db, selected, meeting_manager_ids=[str(pending['_id'])]).status_code == 400
    assert get(client, '/planning/meetings').status_code == 200
    assert db.assignment_mail.count_documents({}) == 0


def test_assigned_read_only_accounts_can_read_but_cannot_manage_or_create_actions(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    selected = db.planning_lookups.find_one({'_id': row['forum_id']})
    client, person = colleague(app, db, role='viewer')
    assert configure(admin, db, selected, meeting_manager_ids=[str(person['_id'])]).status_code == 303
    page = get(client, '/planning/meetings/' + row['_id'])
    assert page.status_code == 200
    for label in ('Save meeting summary', 'Mark as held', 'Add action', 'Change meeting arrangements', 'Cancel meeting'):
        assert label not in page.text
    assert '>Meetings</a>' in get(client, '/workspace').text
    assert get(client, '/planning/meetings/new').status_code == 403
    assert get(client, '/planning/meetings/' + row['_id'] + '/create-action').status_code == 403
    assert get(client, '/planning/meetings/report.xlsx?period_id=' + row['period_id']).status_code == 200
    assert post(client, '/planning/meetings/' + row['_id'], {'revision': row['revision'],
        'operation': 'status', 'status': 'Held'}, '/account').status_code == 403
    assert db.meetings.find_one({'_id': row['_id']})['revision'] == row['revision']


def test_archiving_a_forum_keeps_history_access_but_stops_new_scheduling(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    selected = db.planning_lookups.find_one({'_id': row['forum_id']})
    assert configure(admin, db, selected, active='').status_code == 303
    assert get(admin, '/planning/meetings/' + row['_id']).status_code == 200
    assert get(admin, '/planning/meetings/new').status_code == 403
    assert '>Schedule meeting</a>' not in get(admin, '/planning/meetings').text


def test_scheduling_saves_expected_people_and_leaves_all_minutes_blank(env):
    app, db = env
    admin = owner(app)
    selected = forum(admin, db)
    people = [roster_person('Expected guest'), roster_person('Not expected')]
    page = get(admin, '/planning/meetings/new')
    data = {'creation_token': hidden(page, 'creation_token'), 'forum_id': selected['_id'],
        'meeting_date': '2027-01-12', 'agenda': 'Introductions', 'attendance_setup': 'yes',
        'expected_attendee': [people[0]['id']], 'summary': 'Ignore scheduling summary', 'decisions': 'Ignore scheduling decisions',
        **checkbox_attendance(people, [people[0]['id']], [people[1]['id']], fid=selected['_id'])}
    response = post(admin, '/planning/meetings/new', data)
    assert response.status_code == 303
    row = db.meetings.find_one({})
    assert row['attendance_roster'] == [people[0]]
    assert row['attendees'] == [] and row['apologies'] == [] and row['summary'] == '' and row['decisions'] == ''
    notes = get(admin, '/planning/meetings/' + row['_id'])
    assert 'Attended · Expected guest' in notes.text and 'Apology · Expected guest' in notes.text
    assert 'name="summary"' in notes.text and 'name="decisions"' in notes.text
    invalid = {**data, 'creation_token': hidden(get(admin, '/planning/meetings/new'), 'creation_token'),
        'expected_attendee': [uuid.uuid4().hex]}
    assert post(admin, '/planning/meetings/new', invalid).status_code == 400
    assert db.meetings.count_documents({}) == 1
