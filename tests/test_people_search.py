import csv
import io
from urllib.parse import urlencode

import pytest

from test_accounts import env, owner, get, ADMIN
from test_planning import create, MEMBERSHIP
from test_my_risks_actions import risk, action
from test_list_maps import map_ids


def person(db, name='Gunnar Fixture', email='gunnar-fixture@example.com', status='active'):
    return db.users.insert_one({'name': name, 'email': email, 'status': status,
        'role': 'member', 'version': 1, **MEMBERSHIP}).inserted_id


def record(client, db, kind, title, **values):
    if kind == 'risk':
        return risk(client, db, title, **values)
    if kind == 'action':
        return action(client, db, title, **values)
    return create(client, db, kind, title=title, **values)


def exported_ids(client, kind, **filters):
    response = get(client, '/planning/' + kind + '/export?' + urlencode(filters))
    assert response.status_code == 200, response.text
    return {row['_id'] for row in csv.DictReader(io.StringIO(response.text.lstrip('\ufeff')))}


@pytest.mark.parametrize('kind,role', [
    ('plan', 'accountable'), ('plan', 'responsible'), ('plan', 'lead'),
    ('risk', 'owner'), ('action', 'owner'),
])
def test_names_search_current_assignments_in_lists_and_exports(env, kind, role):
    app, db = env
    client = owner(app)
    uid = person(db)
    match = record(client, db, kind, 'Assigned route improvement', **{role + '_id': str(uid)})
    record(client, db, kind, 'Unrelated route improvement')
    page = get(client, '/planning/' + kind + '?view=all&q=GuNnAr')
    assert page.status_code == 200, page.text
    assert 'Assigned route improvement' in page.text and 'Unrelated route improvement' not in page.text
    assert 'Search title, reference or person' in page.text
    assert exported_ids(client, kind, view='all', q='fixture') == {match['_id']}
    assert exported_ids(client, kind, view='all', q=match['reference']) == {match['_id']}
    assert exported_ids(client, kind, view='all', q='Assigned route') == {match['_id']}


@pytest.mark.parametrize('kind', ['plan', 'risk', 'action'])
def test_names_find_email_assignments_before_account_activation(env, kind):
    app, db = env
    client = owner(app)
    person(db, status='invited')
    role = 'lead' if kind == 'plan' else 'owner'
    match = record(client, db, kind, 'Pending assignment', **{role + '_contact': 'gunnar-fixture@example.com'})
    assert match[role + '_id'] == ''
    assert exported_ids(client, kind, view='all', q='gunnar') == {match['_id']}


def test_imported_names_match_only_the_current_contact_and_literal_external_names(env):
    app, db = env
    client = owner(app)
    match = create(client, db, 'plan', lead_contact='imported@example.com')
    db.planning_records.update_one({'_id': match['_id']}, {'$set': {
        'legacy_source.contacts.lead': {'name': 'Imported Person', 'email': 'imported@example.com'}}})
    assert exported_ids(client, 'plan', view='all', q='Imported Person') == {match['_id']}
    db.planning_records.update_one({'_id': match['_id']}, {'$set': {'lead_email': 'replacement@example.com'}})
    assert exported_ids(client, 'plan', view='all', q='Imported Person') == set()
    external = action(client, db, 'External delivery', external_owner='Route Partner [North]')
    action(client, db, 'Unrelated delivery', external_owner='Route Partner North')
    assert exported_ids(client, 'action', view='all', q='[North]') == {external['_id']}


def test_additional_risk_owners_are_searchable_without_losing_mine_status_or_business_filters(env):
    app, db = env
    client = owner(app)
    uid = str(db.users.find_one({'email': ADMIN})['_id'])
    other = str(person(db))
    mine = risk(client, db, 'Shared current risk', owner_id=uid)
    closed = risk(client, db, 'Closed shared risk', owner_id=uid)
    elsewhere = risk(client, db, 'Other business risk', owner_id=uid)
    for item in (mine, closed, elsewhere):
        db.planning_records.update_one({'_id': item['_id']}, {'$set': {
            'additional_owners': [{'email': 'gunnar-fixture@example.com'}]}})
    db.planning_records.update_one({'_id': closed['_id']}, {'$set': {'status': 'Closed'}})
    db.planning_records.update_one({'_id': elsewhere['_id']}, {'$set': {'org_id': 'org-lner'}})
    theirs = risk(client, db, 'Other owners risk', owner_id=other)
    filters = {'q': 'Gunnar', 'org_id': MEMBERSHIP['org_id']}
    assert exported_ids(client, 'risk', **filters) == {mine['_id']}
    assert exported_ids(client, 'risk', **filters, status='closed') == {closed['_id']}
    assert exported_ids(client, 'risk', **filters, view='all') == {mine['_id'], theirs['_id']}
    assert map_ids(get(client, '/planning/risk?' + urlencode({**filters, 'map': 1}))) == {mine['_id']}
    db.planning_records.update_one({'_id': mine['_id']}, {'$set': {
        'additional_owners': [{'name': 'Additional Person', 'email': 'unknown@example.com'}]}})
    assert exported_ids(client, 'risk', q='Additional Person') == {mine['_id']}


def test_action_name_search_combines_with_owner_forum_and_default_open_scope(env):
    app, db = env
    client = owner(app)
    uid = str(person(db))
    db.planning_lookups.insert_many([{'_id': key, 'kind': 'forum', 'name': key, 'active': True}
        for key in ('forum-one', 'forum-two')])
    match = action(client, db, 'Eligible action', owner_id=uid, forum_id='forum-one')
    action(client, db, 'Wrong forum action', owner_id=uid, forum_id='forum-two')
    closed = action(client, db, 'Closed action', owner_id=uid, forum_id='forum-one')
    db.planning_records.update_one({'_id': closed['_id']}, {'$set': {'status': 'Closed'}})
    filters = {'q': 'Gunnar', 'forum_id': 'forum-one', 'owner': 'user:' + uid}
    assert exported_ids(client, 'action', **filters) == set()
    assert exported_ids(client, 'action', **filters, view='all') == {match['_id']}
    assert exported_ids(client, 'action', **filters, view='all', status='closed') == {closed['_id']}
    assert exported_ids(client, 'action', **filters, view='all', status='all') == {match['_id'], closed['_id']}
