import io
import html
import json
import re
import uuid
from datetime import datetime, timezone

import pytest
from openpyxl import load_workbook

from test_accounts import env, owner, get, post, request_member, issue, activate, ADMIN, BASE
from test_planning import MEMBERSHIP
from meetings import local_start


def hidden(response, name):
    return re.search(r'name="' + name + r'" value="([^"]*)"', response.text)[1]


def forum(client, db, **values):
    response = post(client, '/planning/settings/forum', {'name': 'VIS fixture forum', 'active': 'yes',
        'chair_contact': ADMIN, 'deputy_contact': 'deputy@example.com', **values})
    assert response.status_code == 303, response.text
    return db.planning_lookups.find_one({'kind': 'forum', 'name': values.get('name', 'VIS fixture forum')})


def schedule(client, db, selected=None, **values):
    selected = selected or forum(client, db)
    creation = hidden(get(client, '/planning/meetings/new'), 'creation_token')
    data = {'creation_token': creation, 'forum_id': selected['_id'], 'title': 'Fixture governance meeting',
        'meeting_date': '2026-12-10', 'start_time': '10:00', 'duration': '60', 'chaired_by': 'chair',
        'agenda': 'Review previous actions\nResource resilience', **values}
    response = post(client, '/planning/meetings/new', data)
    assert response.status_code == 303, response.text
    return db.meetings.find_one({'_id': response.location.rsplit('/', 1)[-1]}), data


def change(client, db, row, **values):
    response = post(client, '/planning/meetings/' + row['_id'], {'revision': row['revision'], **values})
    return response, db.meetings.find_one({'_id': row['_id']})


def minutes(client, db, row, **values):
    return change(client, db, row, operation='minutes', summary='Resources and deliverables reviewed.',
        key_topics='Resource resilience\nRecovery', decisions='Review the contingency plan before next week.',
        attendees='Reviewer\nFixture delegate', apologies='Deputy fixture', quorum='Quorate', actions_reviewed='yes', **values)


def checkbox_attendance(people, attended=(), apologies=(), fid=None):
    return {'attendance_submitted': 'yes', 'attendance_person': [json.dumps(p) for p in people],
        'attendee': list(attended), 'apology': list(apologies), **({'attendance_forum': fid} if fid else {})}


def roster_person(name, email=''):
    return {'id': uuid.uuid4().hex, 'name': name, 'email': email}


def add_action(client, db, row, **values):
    path = '/planning/meetings/' + row['_id'] + '/create-action'
    token = hidden(get(client, path), 'meeting_creation_token')
    data = {'meeting_creation_token': token, 'title': 'Review resource contingency', 'description': 'Agreed deliverable',
        'due_date': '2026-12-20', 'owner_contact': ADMIN, 'forum_id': row['forum_id'], 'status': 'Open', **MEMBERSHIP, **values}
    response = post(client, path, data)
    return response, db.planning_records.find_one({'source_meeting_id': row['_id']}), data


def test_unassigned_administrators_can_view_but_cannot_manage_meetings(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    assert '>Meetings</a>' in get(admin, '/workspace').text
    member, user = request_member(app, db)
    activate(member, issue(admin, user['_id']))
    db.users.update_one({'_id': user['_id']}, {'$set': {'role': 'admin'}})
    assert '>Meetings</a>' in get(member, '/workspace').text
    for path in ('/planning/meetings', '/planning/meetings/new', '/planning/meetings/report', '/planning/meetings/diary',
            '/planning/meetings/report.xlsx', '/planning/meetings/' + row['_id'],
            '/planning/meetings/' + row['_id'] + '/create-action'):
        assert get(member, path).status_code == (403 if path.endswith('/new') or path.endswith('/create-action') else 200), path
        assert get(app.test_client(), path).status_code == 302
    assert post(member, '/planning/meetings/' + row['_id'], {'operation': 'status', 'status': 'Cancelled',
        'revision': 1, 'reason': 'Forged'}, '/account').status_code == 403
    assert db.meetings.find_one({'_id': row['_id']})['status'] == 'Scheduled'


def test_forum_chair_deputy_validation_revision_and_older_forms_preserve_leadership(env):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    assert selected['chair_email'] == ADMIN and selected['deputy_email'] == 'deputy@example.com'
    page = get(client, '/planning/settings/forum')
    assert '<th>Chair</th>' in page.text and '<th>Deputy</th>' in page.text and 'Reviewer' in page.text
    data = {'id': selected['_id'], 'revision': 1, 'name': 'Renamed fixture', 'active': 'yes'}
    assert post(client, '/planning/settings/forum', data).status_code == 303
    saved = db.planning_lookups.find_one({'_id': selected['_id']})
    assert saved['chair_email'] == ADMIN and saved['deputy_email'] == 'deputy@example.com'
    assert post(client, '/planning/settings/forum', data).status_code == 409
    data.update(revision=2, chair_contact=ADMIN, deputy_contact=ADMIN.upper())
    assert post(client, '/planning/settings/forum', data).status_code == 400
    assert db.planning_lookups.find_one({'_id': selected['_id']})['revision'] == 2


def test_scheduling_is_idempotent_snapshots_leadership_and_assigns_the_rail_period(env):
    app, db = env
    client = owner(app)
    row, data = schedule(client, db)
    assert row['reference'].startswith('MT') and row['chair_name'] == 'Reviewer'
    assert row['period_id'] == db.planning_periods.find_one({'start': {'$lte': row['meeting_date']}, 'end': {'$gte': row['meeting_date']}})['_id']
    assert len(row['agenda']) == 2 and row['starts_at'].hour == 10
    assert post(client, '/planning/meetings/new', data).status_code == 303
    assert db.meetings.count_documents({}) == 1
    assert post(client, '/planning/meetings/new', {**data, 'title': 'Different replay'}).status_code == 409
    db.planning_lookups.update_one({'_id': row['forum_id']}, {'$set': {'chair_email': 'replacement@example.com'}})
    assert db.meetings.find_one({'_id': row['_id']})['chair_email'] == ADMIN
    assert post(client, '/planning/meetings/new', {**data, 'creation_token': 'tampered'}).status_code == 400


@pytest.mark.parametrize('day,clock', [('2026-03-29', '01:30'), ('2026-10-25', '01:30'), ('2026-2-01', '10:00'), ('2026-02-30', '10:00')])
def test_uk_schedule_rejects_nonexistent_ambiguous_and_noncanonical_times(day, clock):
    with pytest.raises(ValueError):
        local_start(day, clock)


def test_uk_schedule_respects_british_summer_time():
    assert local_start('2026-07-01', '10:00') == datetime(2026, 7, 1, 9, tzinfo=timezone.utc)


def test_agenda_minutes_validation_stale_edits_and_confirmed_history(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    response, row = change(client, db, row, operation='agenda', item_id=row['agenda'][1]['id'], title='Resource resilience',
        discussion='Review repeat shortages', outcome='Test the contingency', key_topic='yes')
    assert response.status_code == 303 and row['agenda'][1]['key_topic']
    stale = row['revision']
    response, row = minutes(client, db, row)
    assert response.status_code == 303
    assert post(client, '/planning/meetings/' + row['_id'], {'operation': 'minutes', 'revision': stale,
        'summary': 'Stale overwrite'}).status_code == 409
    assert db.meetings.find_one({'_id': row['_id']})['summary'] == 'Resources and deliverables reviewed.'
    response, row = change(client, db, row, operation='minutes', attendees='Same person', apologies='same person')
    assert response.status_code == 400
    response, row = change(client, db, row, operation='status', status='Confirmed')
    assert response.status_code == 400
    response, row = change(client, db, row, operation='status', status='Held')
    assert response.status_code == 303
    response, row = change(client, db, row, operation='status', status='Confirmed')
    assert response.status_code == 303 and len(row['confirmed_versions']) == 1
    confirmed = get(client, '/planning/meetings/' + row['_id'])
    assert re.search(r'<details class="meeting-attendance-panel"\s*>', confirmed.text)
    assert '2 attended · 1 apology' in confirmed.text
    assert 'data-meeting-attendance' not in confirmed.text
    old_summary = row['confirmed_versions'][0]['summary']
    response, row = change(client, db, row, operation='agenda', title='Forbidden change')
    assert response.status_code == 400
    response, row = change(client, db, row, operation='status', status='Held')
    assert response.status_code == 400
    response, row = change(client, db, row, operation='status', status='Held', reason='Correct an agreed detail')
    assert response.status_code == 303
    response, row = change(client, db, row, operation='minutes', summary='Corrected summary')
    assert response.status_code == 303 and row['confirmed_versions'][0]['summary'] == old_summary
    assert 'Reopen' in row['history'][-2]['detail'] or row['history'][-2]['detail'] == 'Correct an agreed detail'


def test_future_meetings_and_incomplete_minutes_cannot_be_confirmed(env):
    app, db = env
    client = owner(app)
    future, _ = schedule(client, db, meeting_date='2027-01-05')
    response, future = change(client, db, future, operation='status', status='Held')
    assert response.status_code == 400
    past, _ = schedule(client, db, selected=db.planning_lookups.find_one({'_id': future['forum_id']}))
    response, past = change(client, db, past, operation='status', status='Held')
    assert response.status_code == 303
    response, past = change(client, db, past, operation='status', status='Confirmed')
    assert response.status_code == 400 and 'Complete the record' in response.text


def test_meeting_actions_use_shared_tracker_without_exposing_minutes_and_retry_safely(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    response, row = minutes(client, db, row)
    response, action, data = add_action(client, db, row)
    assert response.status_code == 303, response.text
    assert action['source_meeting_reference'] == row['reference'] and action['forum_id'] == row['forum_id']
    assert action['reference'].startswith('A') and action['owner_email'] == ADMIN
    assert not db.meetings.find_one({'_id': row['_id']})['actions_reviewed']
    assert row['summary'] not in action['description']
    path = '/planning/meetings/' + row['_id'] + '/create-action'
    assert post(client, path, data).status_code == 303
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 1
    assert row['reference'] in get(client, '/planning/record/' + action['_id']).text
    member, user = request_member(app, db)
    activate(member, issue(client, user['_id']))
    page = get(member, '/planning/record/' + action['_id'])
    assert page.status_code == 200 and action['title'] in page.text
    assert 'Source meeting' in page.text and row['summary'] not in page.text
    assert db.assignment_mail.find_one({'record_id': action['_id']})['status'] == 'pending'
    row = db.meetings.find_one({'_id': row['_id']})
    response, row = change(client, db, row, operation='schedule', forum_id=row['forum_id'], meeting_date=row['meeting_date'],
        start_time='11:00', duration=60, reason='Rescheduled')
    assert response.status_code == 303
    assert post(client, path, data).status_code == 303


def test_interrupted_action_creation_recovers_without_duplicate_actions_or_emails(env, monkeypatch):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    queue = app.extensions['assignments'].queue_record
    monkeypatch.setattr(app.extensions['assignments'], 'queue_record', lambda *a, **k: (_ for _ in ()).throw(RuntimeError('fixture interruption')))
    with pytest.raises(RuntimeError):
        add_action(client, db, row)
    assert len(db.meetings.find_one({'_id': row['_id']})['pending_actions']) == 1
    monkeypatch.setattr(app.extensions['assignments'], 'queue_record', queue)
    assert get(client, '/planning/meetings/' + row['_id']).status_code == 200
    assert not db.meetings.find_one({'_id': row['_id']})['pending_actions']
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 1


def test_action_requires_owner_and_the_meeting_forum(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    response, _, _ = add_action(client, db, row, owner_contact='')
    assert response.status_code == 400
    other = forum(client, db, name='Another forum')
    response, _, _ = add_action(client, db, row, forum_id=other['_id'])
    assert response.status_code == 400
    assert db.planning_records.count_documents({'source_meeting_id': row['_id']}) == 0


def test_period_report_uses_meeting_date_keeps_carried_actions_and_exports_safe_workbook(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db, title='=Untrusted title')
    selected = db.planning_lookups.find_one({'_id': row['forum_id']})
    period = db.planning_periods.find_one({'_id': row['period_id']})
    prior, _ = schedule(client, db, selected, meeting_date='2026-10-01', title='Earlier meeting')
    _, previous_action, _ = add_action(client, db, prior, title='Carry-forward deliverable', due_date='2026-11-01')
    _, current_action, _ = add_action(client, db, row)
    path = '/planning/meetings/report?period_id=' + period['_id']
    page = get(client, path)
    assert page.status_code == 200 and '=Untrusted title' in page.text
    assert 'Earlier meeting' not in page.text and 'Carry-forward deliverable' in page.text
    assert 'Deliverable status is current' in page.text and 'Late' in page.text
    response = get(client, '/planning/meetings/report.xlsx?period_id=' + period['_id'])
    assert response.status_code == 200
    book = load_workbook(io.BytesIO(response.data))
    assert book.sheetnames == ['Meeting outcomes', 'Actions', 'Governance summary', 'Agenda discussions']
    assert book['Meeting outcomes']['D2'].value == '=Untrusted title'
    assert book['Meeting outcomes']['D2'].data_type == 's'
    assert {book['Actions'].cell(i, 2).value for i in range(2, book['Actions'].max_row+1)} == {previous_action['reference'], current_action['reference']}
    assert get(client, path + '&forum_id=unknown').status_code == 404
    assert '=Untrusted title' not in get(client, path + '&forum_id=unknown').text
    assert get(client, '/planning/meetings/report?period_id=unknown').status_code == 400


def test_cancellation_requires_reason_preserves_actions_and_is_audited(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    _, action, _ = add_action(client, db, row)
    row = db.meetings.find_one({'_id': row['_id']})
    response, row = change(client, db, row, operation='status', status='Cancelled')
    assert response.status_code == 400
    response, row = change(client, db, row, operation='status', status='Cancelled', reason='No quorum available')
    assert response.status_code == 303 and row['status'] == 'Cancelled'
    assert db.planning_records.find_one({'_id': action['_id']})['status'] == 'Open'
    assert row['history'][-1]['detail'] == 'No quorum available'


def test_meeting_mutations_require_csrf_and_store_safe_text_and_full_agenda_exports(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db, title='<script>unsafe()</script>')
    path = '/planning/meetings/' + row['_id']
    response = client.post(path, base_url=BASE, data={'revision': 1, 'operation': 'status', 'status': 'Held'}, headers={'Referer': BASE + path})
    assert response.status_code == 400 and db.meetings.find_one({'_id': row['_id']})['status'] == 'Scheduled'
    assert '<script>unsafe()</script>' not in get(client, path).text
    assert '&lt;script&gt;unsafe()&lt;/script&gt;' in get(client, path).text
    agenda = [{**row['agenda'][0], 'id': str(i), 'discussion': ('Long discussion ' + str(i) + ' ') * 200} for i in range(12)]
    db.meetings.update_one({'_id': row['_id']}, {'$set': {'agenda': agenda}})
    response = get(client, '/planning/meetings/report.xlsx?period_id=' + row['period_id'])
    book = load_workbook(io.BytesIO(response.data))
    assert book['Agenda discussions'].max_row == 13
    assert 'Long discussion 11' in book['Agenda discussions'].cell(13, 9).value
    assert len(book['Agenda discussions'].cell(13, 9).value) == len(agenda[-1]['discussion'])


def test_agenda_removal_preserves_sources_for_linked_actions(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    item_id = row['agenda'][0]['id']
    path = '/planning/meetings/' + row['_id'] + '/create-action?item_id=' + item_id
    token = hidden(get(client, path), 'meeting_creation_token')
    response = post(client, path, {'meeting_creation_token': token, 'title': 'Agenda follow-up', 'owner_contact': ADMIN,
        'status': 'Open', 'due_date': '2026-12-20', 'forum_id': row['forum_id'], **MEMBERSHIP})
    assert response.status_code == 303
    row = db.meetings.find_one({'_id': row['_id']})
    response, row = change(client, db, row, operation='remove_agenda', item_id=item_id)
    assert response.status_code == 400
    second = row['agenda'][1]['id']
    response, row = change(client, db, row, operation='remove_agenda', item_id=second)
    assert response.status_code == 303 and len(row['agenda']) == 1
    assert row['history'][-1]['before']['agenda'][0]['id'] == second


def test_completed_deliverables_from_earlier_meetings_are_reported_in_completion_period(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db, meeting_date='2026-10-01')
    _, action, _ = add_action(client, db, row)
    completed = datetime(2026, 12, 10, 12, tzinfo=timezone.utc)
    db.planning_records.update_one({'_id': action['_id']}, {'$set': {'status': 'Closed', 'closed_at': completed}})
    period = db.planning_periods.find_one({'start': {'$lte': '2026-12-10'}, 'end': {'$gte': '2026-12-10'}})
    response = get(client, '/planning/meetings/report?period_id=' + period['_id'])
    assert response.status_code == 200
    assert 'Deliverables completed in period' in response.text and action['title'] in response.text


def test_schedule_form_contains_preparation_only_and_keeps_forums_in_settings(env):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    page = get(client, '/planning/meetings')
    nav = re.search(r'<nav class="meeting-tabs".*?</nav>', page.text, re.S)[0]
    assert '>Scheduled</a>' in nav and '>Past</a>' in nav
    assert '>Forums</a>' not in nav and '>Period report</a>' not in nav
    assert '>Period report</a>' in page.text
    create = get(client, '/planning/meetings/new?forum_id=' + selected['_id'])
    for label in ('Review period', 'Meeting date', 'Chair', 'Expected attendees', 'Agenda'):
        assert label in create.text
    for field in ('quorum', 'start_time', 'duration', 'location', 'deputy_contact', 'chaired_by', 'summary', 'decisions', 'apology', 'attendee'):
        assert 'name="' + field + '"' not in create.text
    assert '<textarea name="attendees"' not in create.text and '<textarea name="apologies"' not in create.text
    assert 'type="checkbox" name="expected_attendee"' in create.text
    assert 'meeting-attendance-panel' not in create.text
    assert 'Quoracy' not in create.text
    assert '<th>Chair</th>' in get(client, '/planning/settings/forum').text


def test_checkbox_attendance_reloads_remembers_people_per_forum_and_clears_new_ticks(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    people = [roster_person('Wrong directory name', ADMIN), roster_person('Fixture guest'), roster_person('Another guest')]
    response, row = change(client, db, row, operation='minutes', summary='Reviewed coverage', decisions='Continue',
        actions_reviewed='yes', **checkbox_attendance(people, [people[0]['id'], people[1]['id']], [people[2]['id']]))
    assert response.status_code == 303, response.text
    assert row['attendees'] == ['Reviewer', 'Fixture guest'] and row['apologies'] == ['Another guest']
    assert row['attendance_roster'][0]['name'] == 'Reviewer'
    page = get(client, '/planning/meetings/' + row['_id'])
    assert re.search(r'<details class="meeting-attendance-panel"\s*>', page.text)
    assert '2 attended · 1 apology' in page.text
    assert re.search(r'name="attendee" value="' + people[1]['id'] + '" checked', page.text)
    assert re.search(r'name="apology" value="' + people[2]['id'] + '" checked', page.text)
    create = get(client, '/planning/meetings/new?forum_id=' + row['forum_id'])
    assert 'Fixture guest' in create.text and 'Another guest' in create.text
    assert not re.search(r'name="(?:attendee|apology)"[^>]* checked', create.text)
    # Unrelated forums never supply the remembered roster.
    other = {**row, '_id': uuid.uuid4().hex, 'reference': 'OTHER', 'created_by': 'someone-else', 'forum_id': 'private-other-forum',
        'created': datetime(2099, 1, 1, tzinfo=timezone.utc), 'attendance_roster': [roster_person('Private other owner')]}
    db.meetings.insert_one(other)
    assert 'Private other owner' not in get(client, '/planning/meetings/new?forum_id=' + row['forum_id']).text
    next_row, data = schedule(client, db, db.planning_lookups.find_one({'_id': row['forum_id']}),
        **checkbox_attendance(row['attendance_roster'], fid=row['forum_id']))
    assert next_row['attendees'] == [] and next_row['apologies'] == []
    assert next_row['attendance_roster'] == row['attendance_roster']
    assert post(client, '/planning/meetings/new', data).status_code == 303
    another = forum(client, db, name='Separate forum')
    other_page = get(client, '/planning/meetings/new?forum_id=' + another['_id'])
    displayed_people = [json.loads(html.unescape(value))['name'] for value in
        re.findall(r'name="attendance_person" value="([^"]+)"', other_page.text)]
    assert 'Fixture guest' not in displayed_people


def test_checkbox_attendance_rejects_overlap_unknown_ticks_duplicates_and_invalid_people(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    person = roster_person('Fixture attendee')
    invalid = [checkbox_attendance([person], [person['id']], [person['id']]),
        checkbox_attendance([person], [uuid.uuid4().hex]),
        checkbox_attendance([person, {**person, 'id': uuid.uuid4().hex}]),
        checkbox_attendance([person, person]), checkbox_attendance([roster_person('A\nB')]),
        checkbox_attendance([roster_person('X' * 201)]),
        checkbox_attendance([roster_person('Person ' + str(n)) for n in range(81)]),
        {'attendance_submitted': 'yes', 'attendance_person': ['not json']},
        {'attendance_submitted': 'yes', 'attendance_person': ['[]']},
        {'attendance_submitted': 'yes', 'attendance_person': [json.dumps({**person, 'email': 'invalid address'})]}]
    for data in invalid:
        response, unchanged = change(client, db, row, operation='minutes', **data)
        assert response.status_code == 400, response.text
        assert '<details class="meeting-attendance-panel" open>' in response.text
        assert unchanged['revision'] == row['revision']
    # Removing someone is explicit and persists, including a deliberately empty list.
    response, saved = change(client, db, row, operation='minutes', **checkbox_attendance([]))
    assert response.status_code == 303 and saved['attendance_roster'] == []


def test_legacy_attendance_and_quoracy_records_remain_readable_without_quoracy_controls(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    db.meetings.update_one({'_id': row['_id']}, {'$set': {'attendees': ['Legacy guest'], 'apologies': ['Absent guest'],
        'quorum': 'Not quorate', 'summary': 'Reviewed', 'decisions': 'Continue', 'actions_reviewed': True},
        '$unset': {'attendance_roster': '', 'attendee_ids': '', 'apology_ids': ''}})
    page = get(client, '/planning/meetings/' + row['_id'])
    assert 'Attended · Legacy guest' in page.text and 'Apology · Absent guest' in page.text
    assert 'Quoracy' not in page.text and 'Not quorate' not in page.text
    row = db.meetings.find_one({'_id': row['_id']})
    response, row = change(client, db, row, operation='status', status='Held')
    assert response.status_code == 303
    response, row = change(client, db, row, operation='status', status='Confirmed')
    assert response.status_code == 303 and row['attendees'] == ['Legacy guest']
    assert 'quorum' not in row['confirmed_versions'][0]
    book = load_workbook(io.BytesIO(get(client, '/planning/meetings/report.xlsx?period_id=' + row['period_id']).data))
    assert 'Quoracy' not in [cell.value for cell in book['Meeting outcomes'][1]]
    assert 'Legacy guest' in [cell.value for cell in book['Meeting outcomes'][2]]


def test_explicit_review_period_controls_filter_and_report_independently_of_meeting_date(env):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    period = db.planning_periods.find_one({'start': {'$lte': '2026-10-01'}, 'end': {'$gte': '2026-10-01'}})
    row, _ = schedule(client, db, selected, meeting_date='2026-12-10', period_id=period['_id'],
        summary='Reviewing an earlier period', decisions='Proceed')
    assert row['period_id'] == period['_id'] and row['start_time'] == '10:00'
    assert row['summary'] == '' and row['decisions'] == ''
    report = get(client, '/planning/meetings/report?period_id=' + period['_id'])
    assert row['title'] in report.text
    listing = get(client, '/planning/meetings?view=past&period_id=' + period['_id'] + '&q=' + row['reference'])
    assert row['title'] in listing.text
    actual_period = db.planning_periods.find_one({'start': {'$lte': row['meeting_date']}, 'end': {'$gte': row['meeting_date']}})
    assert row['title'] not in get(client, '/planning/meetings/report?period_id=' + actual_period['_id']).text
    response, unchanged = change(client, db, row, operation='schedule', forum_id=selected['_id'],
        meeting_date='2026-12-10', period_id='unknown', reason='Attempted change')
    assert response.status_code == 400 and unchanged['period_id'] == period['_id']
    # A deputy can be the actual chair without changing the forum's leadership settings.
    response, row = change(client, db, row, operation='schedule', forum_id=selected['_id'],
        meeting_date='2026-12-11', chair_contact=selected['deputy_email'], reason='Deputy chairs this meeting')
    assert response.status_code == 303 and row['chair_email'] == selected['deputy_email']
    assert row['period_id'] == period['_id']
    assert db.planning_lookups.find_one({'_id': selected['_id']})['chair_email'] == ADMIN


def test_scheduled_and_past_partition_all_meetings_by_uk_day_and_preserve_filters(env, monkeypatch):
    app, db = env
    monkeypatch.setattr('meetings.now', lambda: datetime(2026, 12, 15, 12, tzinfo=timezone.utc))
    client = owner(app)
    selected = forum(client, db)
    past, _ = schedule(client, db, selected, meeting_date='2026-12-14', title='Past unminuted meeting')
    today, _ = schedule(client, db, selected, meeting_date='2026-12-15', title='Today meeting')
    future, _ = schedule(client, db, selected, meeting_date='2026-12-20', title='Future meeting')
    cancelled, _ = schedule(client, db, selected, meeting_date='2026-12-21', title='Cancelled future meeting')
    change(client, db, cancelled, operation='status', status='Cancelled', reason='No longer needed')
    scheduled = get(client, '/planning/meetings')
    assert today['title'] in scheduled.text and future['title'] in scheduled.text
    assert past['title'] not in scheduled.text and cancelled['title'] not in scheduled.text
    history = get(client, '/planning/meetings?view=past')
    assert past['title'] in history.text and cancelled['title'] in history.text
    assert today['title'] not in history.text and future['title'] not in history.text
    assert 'name="view" value="past"' in history.text
    assert 'view=past' in history.text
    assert get(client, '/planning/meetings?view=unknown').status_code == 400


def test_date_only_scheduling_retains_checkbox_people_and_rejects_wrong_forum_roster(env):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    person = roster_person('Fixture guest')
    page = get(client, '/planning/meetings/new')
    period = db.planning_periods.find_one({'start': {'$lte': '2026-12-10'}, 'end': {'$gte': '2026-12-10'}})
    data = {'creation_token': hidden(page, 'creation_token'), 'forum_id': selected['_id'],
        'period_id': period['_id'], 'meeting_date': '2026-12-10', 'chair_contact': ADMIN,
        'agenda': 'Review actions', **checkbox_attendance([person], [person['id']], fid=selected['_id'])}
    response = post(client, '/planning/meetings/new', {**data, 'attendance_forum': 'wrong-forum'})
    assert response.status_code == 400 and db.meetings.count_documents({}) == 0
    response = post(client, '/planning/meetings/new', data)
    assert response.status_code == 303, response.text
    row = db.meetings.find_one({})
    assert row['attendees'] == [] and row['attendance_roster'] == [person] and row['period_id'] == period['_id']


def batch_form(client, selected, **values):
    return {'creation_token': hidden(get(client, '/planning/meetings/new'), 'creation_token'),
        'forum_id': selected['_id'], 'meeting_date': '2026-12-16', 'chair_contact': ADMIN,
        'agenda': 'Review previous actions\nResource cover', 'additional_date': ['2027-01-16', '2027-04-02'],
        'additional_period_id': ['', ''], **values}


def test_multiple_dates_make_independent_records_with_their_own_review_periods_and_safe_retries(env):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    person = roster_person('Fixture delegate')
    review = db.planning_periods.find_one({'start': {'$lte': '2026-12-01'}, 'end': {'$gte': '2026-12-01'}})
    data = batch_form(client, selected, period_id=review['_id'], summary='First meeting only', decisions='First decision',
        **checkbox_attendance([person], [person['id']], fid=selected['_id']))
    response = post(client, '/planning/meetings/new', data)
    assert response.status_code == 303, response.text
    assert 'view=scheduled' in response.location
    rows = list(db.meetings.find().sort('meeting_date', 1))
    assert [r['meeting_date'] for r in rows] == ['2026-12-16', '2027-01-16', '2027-04-02']
    assert len({r['_id'] for r in rows}) == 3 and len({r['reference'] for r in rows}) == 3
    assert rows[0]['period_id'] == review['_id']
    for row in rows[1:]:
        assert row['period_id'] == db.planning_periods.find_one({'start': {'$lte': row['meeting_date']}, 'end': {'$gte': row['meeting_date']}})['_id']
        assert row['attendance_roster'] == rows[0]['attendance_roster']
        assert row['attendees'] == [] and row['apologies'] == []
        assert row['summary'] == '' and row['decisions'] == ''
    assert rows[0]['attendees'] == [] and rows[0]['summary'] == '' and rows[0]['decisions'] == ''
    assert all(r['chair_email'] == ADMIN and r['status'] == 'Scheduled' for r in rows)
    assert len({item['id'] for row in rows for item in row['agenda']}) == 6
    assert post(client, '/planning/meetings/new', data).status_code == 303
    assert db.meetings.count_documents({}) == 3
    assert post(client, '/planning/meetings/new', {**data, 'additional_date': ['2027-01-17', '2027-04-02']}).status_code == 409
    assert db.meetings.count_documents({}) == 3
    assert db.planning_records.count_documents({'source_meeting_id': {'$exists': True}}) == 0
    first = rows[0]
    response, _ = change(client, db, first, operation='agenda', item_id=first['agenda'][0]['id'], title='Changed only here')
    assert response.status_code == 303
    assert db.meetings.find_one({'_id': rows[1]['_id']})['agenda'][0]['title'] == 'Review previous actions'


@pytest.mark.parametrize('updates', [
    {'additional_date': ['2026-12-16'], 'additional_period_id': ['']},
    {'additional_date': ['2027-02-30'], 'additional_period_id': ['']},
    {'additional_date': [''], 'additional_period_id': ['']},
    {'additional_period_id': ['unknown', '']},
    {'additional_period_id': ['']},
    {'additional_date': ['2027-01-01'] * 24, 'additional_period_id': [''] * 24},
])
def test_multiple_dates_validate_every_date_before_creating_any_meeting(env, updates):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    response = post(client, '/planning/meetings/new', batch_form(client, selected, **updates))
    assert response.status_code == 400
    assert db.meetings.count_documents({}) == 0


def test_interrupted_multiple_date_save_recovers_without_duplicates_or_overwrites(env, monkeypatch):
    app, db = env
    client = owner(app)
    selected = forum(client, db)
    data = batch_form(client, selected)
    service = app.extensions['meetings']
    original = service.persist_creation
    calls = 0
    def interrupted(mid, values):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError('fixture interruption')
        return original(mid, values)
    monkeypatch.setattr(service, 'persist_creation', interrupted)
    with pytest.raises(RuntimeError):
        post(client, '/planning/meetings/new', data)
    assert db.meetings.count_documents({}) == 1
    first = db.meetings.find_one({})
    db.meetings.update_one({'_id': first['_id']}, {'$set': {'summary': 'Already edited after interruption'}})
    monkeypatch.setattr(service, 'persist_creation', original)
    assert post(client, '/planning/meetings/new', data).status_code == 303
    assert db.meetings.count_documents({}) == 3
    assert db.meetings.find_one({'_id': first['_id']})['summary'] == 'Already edited after interruption'


def test_diary_mine_matches_roles_and_attendance_within_authorized_forums(env, monkeypatch):
    app, db = env
    monkeypatch.setattr('meetings.now', lambda: datetime(2026, 12, 15, 12, tzinfo=timezone.utc))
    client = owner(app)
    selected = forum(client, db)
    chair, _ = schedule(client, db, selected, title='Chair diary fixture', meeting_date='2026-12-16')
    other, _ = schedule(client, db, selected, title='Other diary fixture', meeting_date='2026-12-16', chair_contact='other@example.com',
        **checkbox_attendance([roster_person('Other', 'other@example.com')], fid=selected['_id']))
    invited, _ = schedule(client, db, selected, title='Invited diary fixture', meeting_date='2026-12-16', chair_contact='other@example.com',
        **checkbox_attendance([roster_person('Reviewer', ADMIN)], fid=selected['_id']))
    legacy, _ = schedule(client, db, selected, title='Legacy diary fixture', meeting_date='2026-12-16', chair_contact='other@example.com',
        **checkbox_attendance([], fid=selected['_id']))
    db.meetings.update_one({'_id': legacy['_id']}, {'$set': {'attendees': ['Reviewer']}, '$unset': {'attendance_roster': ''}})
    boundary, _ = schedule(client, db, selected, title='January in same rail period', meeting_date='2027-01-02')
    following, _ = schedule(client, db, selected, title='Following period diary fixture', meeting_date='2027-01-16')
    db.meetings.insert_one({**chair, '_id': uuid.uuid4().hex, 'reference': 'FOREIGN',
        'title': 'Private other owner meeting', 'created_by': 'another-owner', 'forum_id': 'unauthorized-forum'})
    period = db.planning_periods.find_one({'start': {'$lte': '2026-12-16'}, 'end': {'$gte': '2026-12-16'}})
    path = f"/planning/meetings/diary?year={period['year']}&period={period['number']}"
    # Meeting dates follow the rail calendar even when a meeting reviews an earlier period.
    db.meetings.update_one({'_id': invited['_id']}, {'$set': {'period_id': '2027-P09'}})
    mine = get(client, path)
    assert mine.status_code == 200
    assert 'aria-current="page">Performance calendar</a>' in mine.text
    assert '<title>Performance calendar · Performance Planning Portal</title>' in mine.text
    assert '<h1 id="page-title">Performance calendar</h1>' in mine.text
    assert 'aria-label="Performance calendar scope"' in mine.text
    assert f'aria-label="Performance calendar · {period["name"]}"' in mine.text
    assert 'Meeting diary' not in mine.text
    detail_url = re.search(r'href="([^"]*/planning/meetings/' + chair['_id'] + r'\?[^"]+)"', mine.text)[1]
    detail = get(client, html.unescape(detail_url))
    assert 'href="' + html.escape(path) + '" data-return-link>Performance calendar</a>' in detail.text
    for row in (chair, invited, legacy, boundary):
        assert row['title'] in mine.text
    assert other['title'] not in mine.text
    assert following['title'] not in mine.text and 'Private other owner meeting' not in mine.text
    assert 'Rail year' in mine.text and 'Rail period' in mine.text
    assert 'name="month"' not in mine.text and 'Previous month' not in mine.text
    all_meetings = get(client, path + '&view=all')
    assert other['title'] in all_meetings.text and 'Private other owner meeting' not in all_meetings.text
    next_period = db.planning_periods.find_one({'start': {'$lte': following['meeting_date']}, 'end': {'$gte': following['meeting_date']}})
    assert f"period={next_period['number']}" in all_meetings.text and 'view=all' in all_meetings.text
    next_page = get(client, f"/planning/meetings/diary?year={next_period['year']}&period={next_period['number']}&view=all")
    assert following['title'] in next_page.text and chair['title'] not in next_page.text
    deputy_forum = forum(client, db, name='Deputy fixture forum', chair_contact='other@example.com', deputy_contact=ADMIN)
    deputy, _ = schedule(client, db, deputy_forum, title='Deputy diary fixture', meeting_date='2026-12-16')
    assert deputy['title'] in get(client, path).text
    rollover = get(client, '/planning/meetings/diary?year=2027&period=13&view=all')
    assert rollover.status_code == 200 and 'year=2028' in rollover.text and 'period=1' in rollover.text
    from navigation import local_path
    with app.test_request_context(base_url=BASE):
        assert local_path(path + '&view=all') == path + '&view=all'


@pytest.mark.parametrize('query', ['year=unknown', 'year=2050', 'period=0', 'period=14', 'period=invalid', 'view=unknown'])
def test_diary_rejects_invalid_rail_years_periods_and_scopes(env, query):
    app, db = env
    client = owner(app)
    forum(client, db)
    assert get(client, '/planning/meetings/diary?' + query).status_code == 400
