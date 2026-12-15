from datetime import datetime, timezone

import meetings
from test_accounts import env, get, post, owner, ADMIN
from test_meetings import schedule, change, minutes
from test_meeting_access import colleague


def at(monkeypatch, moment):
    monkeypatch.setattr(meetings, 'now', lambda: datetime.fromisoformat(moment).replace(tzinfo=timezone.utc))


def task(db, row):
    return db.planning_records.find_one({'minutes_meeting_id': row['_id']})


def test_task_appears_once_when_meeting_finishes_then_closes_on_confirmation(env, monkeypatch):
    app, db = env
    client = owner(app)
    at(monkeypatch, '2026-12-10T10:59:59')
    row, _ = schedule(client, db)
    assert task(db, row) is None
    at(monkeypatch, '2026-12-10T11:00:00')
    page = get(client, '/workspace')
    current = task(db, row)
    assert current['reference'] in page.text and 'Complete meeting notes and actions' in page.text
    assert current['status'] == 'Open' and current['owner_email'] == ADMIN and current['owner_id'] == row['chair_id']
    assert current['due_date'] == '2026-12-15' and current['forum_id'] == row['forum_id']
    assert current['title'] in get(client, '/planning/action').text
    detail = '/planning/record/' + current['_id']
    assert 'Source meeting' in get(client, detail).text
    assert 'Complete action' not in get(client, detail).text
    assert current['reference'] in get(client, '/planning/meetings/' + row['_id']).text
    assert db.planning_records.count_documents({'minutes_meeting_id': row['_id']}) == 1
    assert not db.planning_records.find_one({'source_meeting_id': row['_id']})
    assert db.assignment_mail.count_documents({}) == 0
    for route in ('edit', 'close', 'archive'):
        assert post(client, detail + '/' + route, {'revision': 1, 'comment': 'Skip'}, '/account').status_code == 409
    _, row = change(client, db, row, operation='status', status='Held')
    assert change(client, db, row, operation='status', status='Confirmed')[0].status_code == 400
    assert task(db, row)['status'] == 'Open'
    _, row = minutes(client, db, row)
    _, row = change(client, db, row, operation='status', status='Confirmed')
    closed = task(db, row)
    assert closed['status'] == 'Closed' and closed['closed_at'] and closed['closure_comment']
    assert closed['comments'][-1]['by'] == 'system'
    assert not row['confirmed_versions'][0]['actions']
    assert current['title'] not in get(client, '/planning/action').text
    _, row = change(client, db, row, operation='status', status='Held', reason='Amend the notes')
    reopened = task(db, row)
    assert reopened['reference'] == current['reference'] and reopened['status'] == 'Open'
    assert reopened['closed_at'] is None and reopened['due_date'] == '2026-12-15'


def test_rearrange_and_cancel_do_not_leave_old_tasks_or_deadlines(env, monkeypatch):
    app, db = env
    client = owner(app)
    new_chair, person = colleague(app, db)
    at(monkeypatch, '2026-12-11T12:00:00')
    row, _ = schedule(client, db)
    old = task(db, row)
    response, row = change(client, db, row, operation='schedule', forum_id=row['forum_id'], meeting_date='2026-12-29',
        chair_contact=person['email'], reason='Rearranged')
    assert response.status_code == 303
    assert task(db, row)['archived'] and old['title'] not in get(client, '/planning/action').text
    at(monkeypatch, '2026-12-29T11:00:00')
    assert old['reference'] in get(new_chair, '/planning/action').text
    moved = task(db, row)
    assert moved['owner_id'] == str(person['_id']) and moved['reference'] == old['reference']
    assert moved['due_date'] == '2027-01-03' and not moved['archived'] and moved['status'] == 'Open'
    assert old['title'] not in get(client, '/planning/action').text
    _, row = change(client, db, row, operation='status', status='Cancelled', reason='No longer required')
    assert task(db, row)['archived'] and moved['title'] not in get(new_chair, '/planning/action').text
    assert db.assignment_mail.count_documents({}) == 0


def test_cancel_before_meeting_and_date_only_handover_in_british_summer_time(env, monkeypatch):
    app, db = env
    client = owner(app)
    at(monkeypatch, '2027-06-02T20:00:00')
    row, _ = schedule(client, db, meeting_date='2027-06-02', start_time='00:00')
    forum = db.planning_lookups.find_one({'_id': row['forum_id']})
    cancelled, _ = schedule(client, db, forum, meeting_date='2027-06-03')
    _, cancelled = change(client, db, cancelled, operation='status', status='Cancelled', reason='Rescheduled')
    assert task(db, row) is None and task(db, cancelled) is None
    at(monkeypatch, '2027-06-02T23:00:00')
    get(client, '/planning/meetings')
    assert task(db, row)['due_date'] == '2027-06-07'
    at(monkeypatch, '2027-06-05T10:00:00')
    get(client, '/workspace')
    assert task(db, cancelled) is None


def test_date_only_mark_held_creates_one_immediate_action_and_recovers_the_pending_check(env, monkeypatch):
    app, db = env
    client = owner(app)
    at(monkeypatch, '2026-12-10T13:00:00')
    row, _ = schedule(client, db, start_time='00:00')
    assert task(db, row) is None
    response, row = change(client, db, row, operation='status', status='Held')
    assert response.status_code == 303
    action = task(db, row)
    assert action['due_date'] == '2026-12-15' and action['status'] == 'Open'
    # Simulate an interrupted acknowledgement and an older meeting lacking the queue field.
    db.meetings.update_one({'_id': row['_id']}, {'$unset': {'chair_check_at': 1}})
    get(client, '/workspace')
    assert task(db, row) == action
    assert db.planning_records.count_documents({'minutes_meeting_id': row['_id']}) == 1
