import csv
import io
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit
from datetime import date

from test_accounts import env, owner, get, ADMIN
from test_planning import create


def risk(client, db, title, **values):
    return create(client, db, 'risk', title=title, from_date='2026-01-01', to_date='2027-12-31',
                  inherent_impact=2, inherent_likelihood=2, residual_impact=2, residual_likelihood=2,
                  status='Open', **values)


def action(client, db, title, **values):
    return create(client, db, 'action', title=title, due_date='2027-12-01', status='Open', **values)


def test_risks_default_to_primary_or_additional_owner_and_preserve_scope(env):
    app,db=env;client=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    risk(client,db,'My owned risk',owner_id=uid)
    mail=risk(client,db,'My email risk')
    extra=risk(client,db,'My shared risk')
    risk(client,db,'Another persons risk')
    db.planning_records.update_one({'_id':mail['_id']},{'$set':{'owner_email':ADMIN}})
    db.planning_records.update_one({'_id':extra['_id']},{'$set':{'additional_owners':[{'email':ADMIN,'name':'Reviewer'}]}})
    html=get(client,'/planning/risk').text
    for title in ('My owned risk','My email risk','My shared risk'): assert title in html
    assert 'Another persons risk' not in html and 'Show all' in html and 'My risks' in html
    html=get(client,'/planning/risk?view=all&q=Another').text
    assert 'Another persons risk' in html and 'Show mine' in html
    assert 'name="view" value="all"' in html
    assert 'name="mine"' not in html
    assert 'Another persons risk' not in get(client,'/planning/risk/export').text
    assert 'Another persons risk' in get(client,'/planning/risk/export?view=all&q=Another').text


def test_actions_use_owner_only_and_filter_forum_owner_and_export(env):
    app,db=env;client=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    pending=db.users.insert_one({'name':'Pending Owner','email':'pending@example.com','status':'pending'}).inserted_id
    db.planning_lookups.insert_many([{'_id':'forum-a','kind':'forum','name':'Forum Alpha','active':True},
                                   {'_id':'forum-b','kind':'forum','name':'Forum Beta','active':True}])
    action(client,db,'My alpha action',owner_id=uid,forum_id='forum-a')
    action(client,db,'My beta action',owner_id=uid,forum_id='forum-b')
    other=action(client,db,'Pending alpha action',owner_contact='pending@example.com',forum_id='forum-a')
    responsible=action(client,db,'Responsible only action')
    db.planning_records.update_one({'_id':responsible['_id']},{'$set':{'responsible_id':uid,'responsible_email':ADMIN}})
    html=get(client,'/planning/action').text
    assert 'My alpha action' in html and 'My beta action' in html
    assert 'Pending alpha action' not in html and 'Responsible only action' not in html
    assert '<th scope="col">Owner</th>' in html and '<th scope="col">Forum</th>' in html
    assert 'Owner / responsible' not in html
    filters=re.search(r'<form class="scope-filters action-filters".*?</form>',html,re.S)[0]
    assert set(re.findall(r'<select name="([^"]+)"',filters))=={'owner','forum_id','status'}
    assert 'Pending Owner' in filters and 'Organisation' not in filters and 'My records' not in filters
    assert 'name="view" value="mine"' in filters
    uri='/planning/action?view=all&forum_id=forum-a&owner=user:'+str(pending)
    html=get(client,uri).text
    assert 'Pending alpha action' in html and 'My alpha action' not in html and 'My beta action' not in html
    export=unescape(re.search(r'href="([^"]+)">Export active actions',html)[1])
    rows=list(csv.DictReader(io.StringIO(get(client,export).text.lstrip('\ufeff'))))
    assert len(rows)==1 and rows[0]['_id']==other['_id']
    assert rows[0]['forum_name']=='Forum Alpha' and rows[0]['owner_email']=='pending@example.com'
    toggle=unescape(re.search(r'href="([^"]+)">Show mine',html)[1])
    args=parse_qs(urlsplit(toggle).query)
    assert args['view']==['mine'] and args['forum_id']==['forum-a'] and args['owner']==['user:'+str(pending)]
    assert 'Pending alpha action' not in get(client,toggle).text
    # An old responsible assignment does not become the action owner in any view.
    detail=get(client,'/planning/record/'+responsible['_id']).text
    assert '<dt>Responsible</dt>' not in detail
    assert '<dt>Owner</dt><dd>Unassigned</dd>' in detail
    assert 'Responsible only action' not in get(client,'/planning/action/export').text


def test_unassigned_external_and_unknown_owner_filters_do_not_broaden_scope(env):
    app,db=env;client=owner(app)
    action(client,db,'Unassigned action')
    action(client,db,'External action',external_owner='Route partner')
    html=get(client,'/planning/action?view=all&forum_id=__none__&owner=none').text
    assert 'Unassigned action' in html and 'External action' not in html
    html=get(client,'/planning/action?view=all&owner=external:Route+partner').text
    assert 'External action' in html and 'Unassigned action' not in html
    html=get(client,'/planning/action?view=all&owner=invalid').text
    assert 'No records in this view.' in html


def test_late_action_filter_matches_due_date_and_preserves_other_filters(env, monkeypatch):
    import planning
    monkeypatch.setattr(planning, 'today', lambda:date(2026,12,9))
    app,db=env;client=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    db.planning_lookups.insert_many([{'_id':'forum-a','kind':'forum','name':'Forum Alpha','active':True},
                                   {'_id':'forum-b','kind':'forum','name':'Forum Beta','active':True}])
    expected=[]
    for title, due, status, owned, forum in [
        ('Late alpha','2026-12-08','Open',True,'forum-a'),
        ('Late beta','2026-12-08','Open',True,'forum-b'),
        ('Due today','2026-12-09','Open',True,'forum-a'),
        ('Future action','2026-12-10','Open',True,'forum-a'),
        ('Closed action','2026-12-08','Closed',True,'forum-a'),
        ('Finished action record','2026-12-08','Complete',True,'forum-a'),
        ('Completed action','2026-12-08','Completed',True,'forum-a'),
        ('Other late action','2026-12-08','Open',False,'forum-a'),
    ]:
        record=action(client,db,title,owner_id=uid if owned else '',forum_id=forum)
        db.planning_records.update_one({'_id':record['_id']},{'$set':{'due_date':due,'status':status}})
        if title=='Late alpha': expected.append(record['_id'])
    html=get(client,'/planning/action?status=late').text
    assert 'value="late" selected>Late</option>' in html
    assert 'Late alpha' in html and 'Late beta' in html
    for title in ('Due today','Future action','Closed action','Finished action record','Completed action','Other late action'):
        assert title not in html
    toggle=unescape(re.search(r'href="([^"]+)">Show all',html)[1])
    assert parse_qs(urlsplit(toggle).query)['status']==['late']
    assert 'Other late action' in get(client,toggle).text
    uri='/planning/action?view=all&status=late&forum_id=forum-a&owner=user:'+uid
    html=get(client,uri).text
    assert 'Late alpha' in html and 'Late beta' not in html and 'Other late action' not in html
    export=unescape(re.search(r'href="([^"]+)">Export active actions',html)[1])
    rows=list(csv.DictReader(io.StringIO(get(client,export).text.lstrip('\ufeff'))))
    assert [r['_id'] for r in rows]==expected
    assert 'value="late"' not in get(client,'/planning/risk').text
    assert get(client,'/planning/risk?status=late').status_code==400
