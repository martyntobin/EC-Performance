"""Adding an action owner starts the existing approval flow without bypassing it."""
from unittest.mock import Mock

import pytest
from pymongo.errors import DuplicateKeyError

from test_accounts import env, owner, get, post, issue, activate, BASE
from test_meeting_access import colleague
from test_planning import create, MEMBERSHIP

PATH = '/planning/people/new-owner'


def add_person(client, **values):
    return post(client, PATH, {'name': 'New action owner', 'email': 'new-owner@example.com', **values}, '/account')


def test_new_person_is_pending_audited_and_selectable_without_granting_access_or_sending(env, monkeypatch):
    app, db = env
    client = owner(app)
    sender = Mock(side_effect=AssertionError('Adding a person cannot issue an activation email'))
    monkeypatch.setattr('app.send_account_link', sender)
    response = add_person(client, email=' NEW-OWNER@EXAMPLE.COM ', role='admin', status='active', owner='yes',
        performance_feedback_approval='yes', password_hash='forged', link_hash='forged')
    assert response.status_code == 201 and response.json['created']
    assert response.json['person'] == {'name': 'New action owner', 'email': 'new-owner@example.com', 'status': 'pending'}
    assert '/planning/settings/people' in response.json['review_url']
    person = db.users.find_one({'email': 'new-owner@example.com'})
    assert person['role'] == 'member' and person['status'] == 'pending'
    assert person['requested_by'] == str(db.users.find_one({'owner': True})['_id'])
    assert person['request_source'] == 'action_owner' and person['access_requested_at']
    assert not set(person).intersection({'password_hash', 'link_hash', 'link_until', 'owner', 'performance_feedback_approval'})
    assert 'New action owner' in get(client, '/review').text
    event = db.security_events.find_one({'action': 'Person requested from action'})
    assert event['target_id'] == str(person['_id']) and event['target'] == person['email']
    assert event['outcome'] == 'Succeeded' and event['actor_id'] == person['requested_by']
    sender.assert_not_called()


@pytest.mark.parametrize('status', ['active', 'pending', 'invited', 'declined', 'revoked'])
def test_existing_email_reuses_the_person_without_overwriting_identity_permissions_or_links(env, status):
    app, db = env
    admin = owner(app)
    _, person = colleague(app, db, name='Existing canonical name', email='existing@example.com', status=status)
    db.users.update_one({'_id': person['_id']}, {'$set': {'link_hash': 'existing-private-hash', 'role': 'admin'}})
    before = db.users.find_one({'_id': person['_id']})
    response = add_person(admin, name='A different submitted name', email='EXISTING@EXAMPLE.COM')
    assert response.status_code == 200 and not response.json['created']
    assert response.json['person']['name'] == 'Existing canonical name'
    assert response.json['person']['status'] == status
    assert db.users.find_one({'_id': person['_id']}) == before
    assert db.users.count_documents({'email': 'existing@example.com'}) == 1
    assert 'existing-private-hash' not in response.text


def test_repeated_submissions_and_equal_names_use_email_identity(env):
    app, db = env
    admin = owner(app)
    assert add_person(admin).status_code == 201
    retry = add_person(admin, email='NEW-OWNER@example.com', name='Changed on retry')
    assert retry.status_code == 200 and not retry.json['created']
    assert retry.json['person']['name'] == 'New action owner'
    assert add_person(admin, email='different@example.com').status_code == 201
    assert db.users.count_documents({'name': 'New action owner'}) == 2


def test_concurrent_duplicate_is_selected_instead_of_creating_a_second_person(env, monkeypatch):
    app, db = env
    admin = owner(app)
    insert = db.users.insert_one
    def another_request_wins(person):
        insert({**person, 'name': 'Concurrent existing person'})
        raise DuplicateKeyError('fixture race')
    monkeypatch.setattr(db.users, 'insert_one', another_request_wins)
    response = add_person(admin)
    assert response.status_code == 200 and not response.json['created']
    assert response.json['person']['name'] == 'Concurrent existing person'
    assert db.users.count_documents({'email': 'new-owner@example.com'}) == 1


@pytest.mark.parametrize('values', [
    {'name': ''}, {'name': 'x' * 81}, {'name': 'Name\nInjected'}, {'email': ''},
    {'email': 'not an email'}, {'email': 'new@example.com\r\nBcc: other@example.com'},
])
def test_invalid_names_or_addresses_leave_the_directory_unchanged(env, values):
    app, db = env
    admin = owner(app)
    before = db.users.count_documents({})
    response = add_person(admin, **values)
    assert response.status_code == 400 and response.json['error']
    assert db.users.count_documents({}) == before


def test_only_active_editors_with_csrf_can_request_a_person(env):
    app, db = env
    owner(app)
    viewer, _ = colleague(app, db, role='viewer')
    assert add_person(viewer).status_code == 403
    anonymous = app.test_client()
    assert post(anonymous, PATH, {'name': 'Not allowed', 'email': 'new@example.com'}, '/login').status_code == 302
    member, _ = colleague(app, db, email='editor@example.com')
    assert member.post(PATH, data={'name': 'No CSRF', 'email': 'csrf@example.com'}, base_url=BASE,
        headers={'Referer': BASE + '/account'}).status_code == 400
    response = add_person(member)
    assert response.status_code == 201 and not response.json['review_url']
    assert not db.users.find_one({'email': 'csrf@example.com'})


def test_requests_are_rate_limited_per_editor(env):
    app, db = env
    admin = owner(app)
    for _ in range(20):
        assert add_person(admin).status_code in (200, 201)
    assert add_person(admin).status_code == 429
    assert db.users.count_documents({'email': 'new-owner@example.com'}) == 1


def test_action_owner_links_only_after_normal_approval_and_activation(env, monkeypatch):
    app, db = env
    admin = owner(app)
    sender = Mock(return_value={'status': 'accepted', 'provider_id': 'fixture-only'})
    monkeypatch.setattr('app.send_account_link', sender)
    response = add_person(admin)
    person = db.users.find_one({'email': response.json['person']['email']})
    action = create(admin, db, 'action', title='Deliver agreed follow-up', due_date='2027-01-10',
        owner_contact=person['email'], status='Open')
    assert action['owner_email'] == person['email'] and not action['owner_id']
    assert action['comments'] == [] and not action['external_owner']
    sender.assert_not_called()
    token = issue(admin, person['_id'])
    sender.assert_called_once()
    assert sender.call_args.args[1] == person['email']
    assert not db.planning_records.find_one({'_id': action['_id']})['owner_id']
    recipient = app.test_client()
    assert activate(recipient, token).status_code == 303
    assert db.planning_records.find_one({'_id': action['_id']})['owner_id'] == str(person['_id'])
    # A name/email-only invitation lets the new person complete their own team profile.
    assert post(recipient, '/profile', MEMBERSHIP).status_code == 303
    assert action['title'] in get(recipient, '/planning/action').text


def test_new_action_has_person_request_but_no_external_owner_or_update_note_and_legacy_edit_is_preserved(env):
    app, db = env
    admin = owner(app)
    form = get(admin, '/planning/action/new')
    assert 'data-action-owner-picker' in form.text and '+ New person' in form.text
    assert 'name="external_owner"' not in form.text and 'name="comment"' not in form.text
    action = create(admin, db, 'action', due_date='2027-01-10', status='Open', external_owner='Legacy named owner')
    edit = get(admin, '/planning/record/' + action['_id'] + '/edit')
    assert 'name="external_owner"' in edit.text and 'Legacy named owner' in edit.text
    assert 'name="comment"' in edit.text
