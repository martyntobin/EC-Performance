import csv
import io
import re
from html import unescape
from urllib.parse import parse_qs, urlsplit
import pytest
from audit_display import format_history
from reporting import reporting_data
from test_accounts import env, owner, get, post, ADMIN, BASE
from test_planning import create, MEMBERSHIP
from test_my_risks_actions import action, risk


@pytest.mark.parametrize('kind,maker', [('risk',risk),('action',action)])
def test_close_requires_comment_is_atomic_audited_and_sends_no_mail(env,kind,maker):
    app,db=env;client=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    plan=create(client,db,'plan')
    item=maker(client,db,'Finish this '+kind,plan_id=plan['_id'],owner_id=uid)
    detail='/planning/record/'+item['_id'];url=detail+'/close'
    mail=list(db.assignment_mail.find())
    assert 'name="comment"' in get(client,url).text and 'required' in get(client,url).text
    for note in ('','   ','x'*5001):
        assert post(client,url,{'revision':item['revision'],'comment':note}).status_code==400
    saved=db.planning_records.find_one({'_id':item['_id']})
    assert saved['status']=='Open' and saved['revision']==item['revision']
    assert post(client,url,{'revision':999,'comment':'Keep my comment'}).status_code==409
    assert 'Keep my comment' in post(client,url,{'revision':999,'comment':'Keep my comment'}).text
    response=post(client,url,{'revision':item['revision'],'comment':'Outcome confirmed by the team'})
    assert response.status_code==303
    saved=db.planning_records.find_one({'_id':item['_id']})
    assert saved['status']=='Closed' and saved['revision']==item['revision']+1
    assert saved['closed_by']==uid and saved['closed_at'] and saved['closure_comment']=='Outcome confirmed by the team'
    assert saved['comments'][-1]['body']==saved['closure_comment']
    events=format_history(plan,db)
    event=next(e for e in events if e['record_id']==item['_id'] and e['message']==saved['closure_comment'])
    assert event['changes']==[{'label':'Status','before':'Open','after':'Complete' if kind=='action' else 'Closed'}]
    assert event['record_reference']==saved['reference']
    # Repeated POST, forged revision and missing CSRF cannot cause another closure.
    assert client.post(url,base_url=BASE,data={'revision':saved['revision'],'comment':'Again'}).status_code==400
    assert post(client,url,{'revision':saved['revision'],'comment':'Again'},form=detail).status_code==409
    assert db.planning_records.find_one({'_id':item['_id']})['revision']==saved['revision']
    assert list(db.assignment_mail.find())==mail
    assert item['title'] not in get(client,'/planning/'+kind).text
    assert item['title'] in get(client,'/planning/'+kind+'?status=closed').text
    exported=list(csv.DictReader(io.StringIO(get(client,'/planning/'+kind+'/export?status=closed').text.lstrip('\ufeff'))))
    assert exported[0]['reference']==item['reference'] and exported[0]['closure_comment']==saved['closure_comment']
    feed=next(r for r in reporting_data(db)['records'] if r['_id']==item['_id'])
    assert feed['reference']==item['reference'] and feed['closed_at'] and feed['plan_reference']==plan['reference']
    if kind=='action':
        assert re.search(r'Action ·\s*Complete',get(client,detail).text)
    # Editing cannot bypass the rule, and reopening retains the closure event.
    form={**item,**MEMBERSHIP,'status':'Open','revision':saved['revision'],'comment':''}
    assert post(client,detail+'/edit',form).status_code==400
    assert post(client,detail+'/edit',{**form,'comment':'Further work required'}).status_code==303
    reopened=db.planning_records.find_one({'_id':item['_id']})
    assert reopened['status']=='Open' and reopened['closed_at'] is None
    assert any(e['message']=='Outcome confirmed by the team' for e in reopened['history'])
    form={**form,'revision':reopened['revision'],'status':'Closed'}
    assert post(client,detail+'/edit',form).status_code==400
    assert post(client,detail+'/edit',{**form,'comment':'Resolved again'}).status_code==303


@pytest.mark.parametrize('kind,maker', [('risk',risk),('action',action)])
def test_open_default_status_toggle_exports_and_permissions(env,kind,maker):
    app,db=env;client=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    own=maker(client,db,'My open '+kind,owner_id=uid)
    other=maker(client,db,'Other open '+kind)
    for state in ('Closed','Complete','Completed'):
        item=maker(client,db,state+' record '+kind,owner_id=uid)
        db.planning_records.update_one({'_id':item['_id']},{'$set':{'status':state}})
    for suffix in ('','?view=all','?outstanding=1'):
        html=get(client,'/planning/'+kind+suffix).text
        assert own['title'] in html
        for state in ('Closed','Complete','Completed'): assert state+' record '+kind not in html
    assert other['title'] in get(client,'/planning/'+kind+'?view=all').text
    for suffix in ('?status=all','?outstanding=1&status=all','?status=closed'):
        html=get(client,'/planning/'+kind+suffix).text
        for state in ('Closed','Complete','Completed'): assert state+' record '+kind in html
    assert own['title'] not in get(client,'/planning/'+kind+'?status=closed').text
    assert get(client,'/planning/'+kind+'?status=bogus').status_code==400
    csvtext=get(client,'/planning/'+kind+'/export?view=all').text
    assert other['title'] in csvtext and 'Completed record '+kind not in csvtext
    assert 'Completed record '+kind in get(client,'/planning/'+kind+'/export?status=all').text
    html=get(client,'/planning/'+kind+'?view=all&status=closed').text
    toggle=unescape(re.search(r'href="([^"]+)">Show mine</a>',html)[1])
    assert parse_qs(urlsplit(toggle).query)['status']==['closed']
    url='/planning/record/'+own['_id']+'/close'
    db.users.update_one({'email':ADMIN},{'$set':{'role':'viewer',**MEMBERSHIP}})
    assert get(client,url).status_code==403
    assert client.post(url,base_url=BASE,data={}).status_code in (400,403)
    db.users.update_one({'email':ADMIN},{'$set':{'role':'admin'}})
    db.planning_records.update_one({'_id':own['_id']},{'$set':{'archived':True}})
    assert get(client,url).status_code==409
