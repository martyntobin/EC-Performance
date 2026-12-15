"""Cross-forum controls and reporting for live requests."""
import io

from openpyxl import load_workbook

from test_accounts import env, get, post, owner
from test_meeting_access import colleague, configure
from test_meeting_documents import resource_post
from test_meetings import forum, schedule, change, minutes, add_action


def raise_item(client, row, target, **kwargs):
    return resource_post(client, row, '/escalations', {'operation': 'raise', 'target_forum_id': target['_id'],
        'due_date': '2026-12-11', 'request_text': 'Approve extra cover?', 'impact': 'Turnround delays', **kwargs})


def respond(client, meeting, source, **kwargs):
    item = source['escalations'][0]
    return resource_post(client, meeting, '/escalations', {'operation': 'progress', 'source_id': source['_id'],
        'escalation_ref': item['reference'], 'event_count': str(len(item['events'])), 'outcome': 'Agreed on trial',
        'next_status': 'Resolved', **kwargs})


def test_forum_only_request_shared_once_with_receiving_forum_and_in_both_reports(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    target = forum(client, db, name='Decision board')
    receiver, _ = schedule(client, db, target, meeting_date='2026-12-11')
    older, _ = schedule(client, db, target, meeting_date='2026-12-09')
    _, action, _ = add_action(client, db, row)
    row = db.meetings.find_one({'_id': row['_id']})
    previous_count = db.planning_records.count_documents({})
    queued_before = list(db.assignment_mail.find())
    response = raise_item(client, row, target, references=action['reference'].lower(), owner_id='ignored')
    assert response.status_code == 200, response.text[:250]
    assert 'Approve extra cover?' in response.json['html']
    assert response.json['revision'] == row['revision'] + 1 and action['reference'] in response.json['html']
    assert raise_item(client, row, target).status_code == 409
    assert db.planning_records.count_documents({}) == previous_count
    row = db.meetings.find_one({'_id': row['_id']})
    item, = row['escalations']
    ref = item['reference']
    assert 'owner_id' not in item and item['target_forum_id'] == target['_id']
    assert item['links'][0]['id'] == action['_id']
    assert ref not in get(client, '/planning/meetings/' + older['_id']).text
    received = get(client, '/planning/meetings/' + receiver['_id']).text
    assert ref in received and 'For this forum' in received and 'Update escalation' in received
    assert ref in get(client, '/planning/meetings/escalations?q=' + action['reference']).text
    for fid in (row['forum_id'], target['_id']):
        query = '?period_id=' + row['period_id'] + '&forum_id=' + fid
        assert ref in get(client, '/planning/meetings/report' + query).text
        workbook = load_workbook(io.BytesIO(get(client, '/planning/meetings/report.xlsx' + query).data))
        assert workbook['Escalations']['B2'].value == ref
        assert workbook['Escalations']['M2'].value == action['reference']
    assert respond(client, receiver, row, outcome=' ').status_code == 400
    result = respond(client, receiver, row, next_status='In review')
    assert result.status_code == 200 and 'In review' in result.json['html']
    assert respond(client, receiver, row).status_code == 409
    row = db.meetings.find_one({'_id': row['_id']})
    assert respond(client, receiver, row).status_code == 200
    assert ref in get(client, '/planning/meetings/' + receiver['_id']).text
    later, _ = schedule(client, db, target, meeting_date='2026-12-15')
    assert ref not in get(client, '/planning/meetings/' + later['_id']).text
    assert ref not in get(client, '/planning/meetings/escalations').text
    assert ref in get(client, '/planning/meetings/escalations?status=Resolved').text
    assert 'Agreed on trial' in get(client, '/planning/meetings/' + row['_id']).text
    assert db.planning_records.find_one({'_id': action['_id']})['status'] == 'Open'
    assert list(db.assignment_mail.find()) == queued_before


def test_receiving_forum_can_answer_after_confirmation_but_cannot_change_source_minutes(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    target = forum(client, db, name='Senior board')
    recipient, person = colleague(app, db)
    assert configure(client, db, target, chair_contact=person['email'], deputy_contact='').status_code == 303
    assert raise_item(recipient, row, target).status_code == 403
    assert raise_item(client, row, target).status_code == 200
    row = db.meetings.find_one({'_id': row['_id']})
    _, row = minutes(client, db, row)
    _, row = change(client, db, row, operation='status', status='Held')
    _, row = change(client, db, row, operation='status', status='Confirmed')
    assert row['confirmed_versions'][-1]['escalations'][0]['status'] == 'Raised'
    assert raise_item(client, row, target).status_code == 400
    assert respond(client, row, row).status_code == 403
    assert respond(recipient, row, row, next_status='Withdrawn').status_code == 403
    assert respond(recipient, row, row).status_code == 200
    after = db.meetings.find_one({'_id': row['_id']})
    assert after['confirmed_versions'] == row['confirmed_versions']
    assert after['summary'] == row['summary'] and after['escalations'][0]['status'] == 'Resolved'
    assert after['history'][-1]['by'] == str(person['_id'])


def test_escalation_validation_viewers_and_withdrawal(env):
    app, db = env
    client = owner(app)
    row, _ = schedule(client, db)
    target = forum(client, db, name='Board')
    viewer, _ = colleague(app, db, role='viewer')
    assert 'Raise escalation' not in get(viewer, '/planning/meetings/' + row['_id']).text
    assert raise_item(viewer, row, target).status_code == 403
    for args in [{'target_forum_id': row['forum_id']}, {'request_text': ' '}, {'target_forum_id': 'other'},
                 {'references': 'R9999999'}, {'due_date': '2026-12-09'}, {'due_date': 'invalid'}]:
        assert raise_item(client, row, target, **args).status_code == 400
    assert raise_item(client, row, target, request_text='<b>Decision</b>').status_code == 200
    row = db.meetings.find_one({'_id': row['_id']})
    assert '&lt;b&gt;Decision&lt;/b&gt;' in get(viewer, '/planning/meetings/escalations').text
    assert respond(client, row, row, next_status='Withdrawn', outcome='').status_code == 400
    assert respond(client, row, row, next_status='Withdrawn', outcome='Issue removed').status_code == 200
    assert 'Issue removed' in get(viewer, '/planning/meetings/escalations?status=Withdrawn').text
    assert 'Issue removed' not in get(viewer, '/planning/meetings/escalations').text


def test_carry_forward_and_close_in_next_rail_period(env, monkeypatch):
    from datetime import date, timedelta
    from test_meeting_followups import at
    app, db = env
    client = owner(app)
    at(monkeypatch, '2026-12-10T12:00:00')
    row, _ = schedule(client, db)
    target = forum(client, db, name='Senior board')
    assert raise_item(client, row, target).status_code == 200
    row = db.meetings.find_one({'_id': row['_id']})
    ref = row['escalations'][0]['reference']
    period = db.planning_periods.find_one({'_id': row['period_id']})
    next_period = db.planning_periods.find_one({'start': (date.fromisoformat(period['end']) + timedelta(days=1)).isoformat()})
    report = '/planning/meetings/report?period_id=' + next_period['_id'] + '&forum_id=' + target['_id']
    at(monkeypatch, '2026-12-11T23:59:59')
    assert ref not in get(client, '/planning/meetings/escalations?status=Overdue').text
    at(monkeypatch, next_period['start'] + 'T12:00:00')
    assert ref in get(client, '/planning/meetings/escalations?status=Overdue').text
    assert ref in get(client, report).text
    assert respond(client, row, row).status_code == 200
    assert 'Agreed on trial' in get(client, report).text
    following = db.planning_periods.find_one({'start': (date.fromisoformat(next_period['end']) + timedelta(days=1)).isoformat()})
    assert ref not in get(client, '/planning/meetings/report?period_id=' + following['_id']).text
