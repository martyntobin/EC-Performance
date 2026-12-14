import io
import re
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


def add_action(client, db, row, **values):
    path = '/planning/meetings/' + row['_id'] + '/create-action'
    token = hidden(get(client, path), 'meeting_creation_token')
    data = {'meeting_creation_token': token, 'title': 'Review resource contingency', 'description': 'Agreed deliverable',
        'due_date': '2026-12-20', 'owner_contact': ADMIN, 'forum_id': row['forum_id'], 'status': 'Open', **MEMBERSHIP, **values}
    response = post(client, path, data)
    return response, db.planning_records.find_one({'source_meeting_id': row['_id']}), data


def test_meetings_are_owner_only_even_for_chairs_other_administrators_and_direct_links(env):
    app, db = env
    admin = owner(app)
    row, _ = schedule(admin, db)
    assert '>Meetings</a>' in get(admin, '/workspace').text
    member, user = request_member(app, db)
    activate(member, issue(admin, user['_id']))
    db.users.update_one({'_id': user['_id']}, {'$set': {'role': 'admin'}})
    db.planning_lookups.update_one({'_id': row['forum_id']}, {'$set': {'chair_id': str(user['_id']), 'chair_email': user['email']}})
    assert '>Meetings</a>' not in get(member, '/workspace').text
    for path in ('/planning/meetings', '/planning/meetings/new', '/planning/meetings/report',
            '/planning/meetings/report.xlsx', '/planning/meetings/' + row['_id'],
            '/planning/meetings/' + row['_id'] + '/create-action'):
        assert get(member, path).status_code == 403, path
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
    assert 'Source meeting' not in page.text and row['summary'] not in page.text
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
    assert get(client, path + '&forum_id=unknown').status_code == 200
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
