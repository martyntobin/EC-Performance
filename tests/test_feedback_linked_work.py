import re
from urllib.parse import parse_qs, urlsplit

import pytest
from pymongo.errors import AutoReconnect

from test_accounts import env, get, post, BASE
from test_feedback import owner, submit, public_get
from test_feedback_investigation import prepare_investigation, finish_investigation
from test_feedback_workflow import configured
from test_feedback_attachments import file, PDF
from test_my_risks_actions import risk, action
from test_planning import create, MEMBERSHIP
from test_problem_statements import DATA


def link(admin, case, ids, action='link'):
    path='/planning/feedback/'+case['_id']
    return post(admin,path+'/links',{'record_id':ids,'action':action},form=path+'/investigate')


def hidden(page,name):
    return re.search('name="'+name+'" value="([^"]*)"',page.text)[1]


def start_creation(admin,db,case,kind,**values):
    path='/planning/feedback/'+case['_id']+'/investigate'
    page=get(admin,path)
    result=post(admin,path,{'revision':db.feedback_cases.find_one({'_id':case['_id']})['revision'],
        'review_id':hidden(page,'review_id'),'create_kind':kind,'category':'C1','outcome':'existing',
        'note':'Keep these unfinished findings.','disposition':'open',**values})
    assert result.status_code==303,result.text
    return result.location


def save_created(admin,db,case,path,kind,**values):
    page=get(admin,path)
    data={**MEMBERSHIP,'title':'New linked '+kind,'source_revision':db.feedback_cases.find_one({'_id':case['_id']})['revision'],
        'feedback_creation_token':hidden(page,'feedback_creation_token'),**values}
    if kind=='risk':
        data.update(status='Open',from_date='2026-12-10',to_date='2027-03-31',
            inherent_impact=3,inherent_likelihood=3,residual_impact=2,residual_likelihood=2)
    response=post(admin,path,data)
    assert response.status_code==303,response.text
    return response,data


def test_multiple_existing_mixed_records_are_linked_without_copying_or_reassigning(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='')
    records=[risk(admin,db,'Fleet risk'),risk(admin,db,'Dispatch risk'),
        action(admin,db,'Review dispatch'),create(admin,db,'plan'),
        create(admin,db,'opportunity',**DATA)]
    records[2]['owner_id']=str(person['_id'])
    db.planning_records.update_one({'_id':records[2]['_id']},{'$set':{'owner_id':str(person['_id'])}})
    before={r['_id']:r for r in records}
    response=link(admin,case,[r['_id'] for r in records])
    assert response.status_code==200,response.text
    assert {r['_id'] for r in response.json['records']}==set(before)
    assert db.planning_records.count_documents({})==5
    for row in db.planning_records.find({}):
        original=before[row['_id']]
        for key in ('title','owner_id','status','due_date','plan_id'):
            assert row.get(key)==original.get(key)
        assert row['feedback_ids']==[case['_id']]
        assert row['history'][-1]['action']=='Feedback linked'
        assert case['email'] not in str(row['history'][-1])
        assert case['reference'] in get(admin,'/planning/record/'+row['_id']).text
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Investigating' and set(saved['linked_ids'])==set(before)
    assert link(admin,case,list(before)).status_code==200
    assert db.feedback_cases.find_one({'_id':case['_id']})['revision']==saved['revision']
    assert not sent


def test_shared_record_links_can_be_removed_without_deleting_work_or_other_links(env):
    app,db=env;admin=owner(app)
    _,first=submit(app,db,response_requested='');_,second=submit(app,db,response_requested='')
    record=risk(admin,db,'Shared issue')
    for case in (first,second): assert link(admin,case,[record['_id']]).status_code==200
    assert link(admin,first,[record['_id']],action='unlink').status_code==200
    saved=db.planning_records.find_one({'_id':record['_id']})
    assert saved['feedback_ids']==[second['_id']] and saved['title']==record['title']
    assert not app.extensions['feedback'].linked(first['_id'])
    assert len(app.extensions['feedback'].linked(second['_id']))==1
    assert saved['history'][-1]['action']=='Feedback unlinked'
    assert link(admin,first,[record['_id']],action='unlink').status_code==200
    assert db.planning_records.find_one({'_id':record['_id']})['revision']==saved['revision']


def test_search_is_type_specific_literal_bounded_and_excludes_archived(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    record=risk(admin,db,'Fleet [brackets]');action(admin,db,'Fleet action')
    archived=risk(admin,db,'Archived fleet')
    db.planning_records.update_one({'_id':archived['_id']},{'$set':{'archived':True}})
    path='/planning/feedback/'+case['_id']+'/record-search'
    assert [r['_id'] for r in get(admin,path+'?kind=risk&q=Fleet').json['records']]==[record['_id']]
    assert len(get(admin,path+'?kind=risk&q=%5Bbrackets%5D').json['records'])==1
    assert not get(admin,path+'?kind=risk&q=.*').json['records']
    assert get(admin,path+'?kind=milestone').status_code==400
    assert get(admin,path+'?q='+record['reference']).json['records'][0]['_id']==record['_id']
    assert 'history' not in str(get(admin,path).json)
    db.planning_records.insert_many({'_id':'search-'+str(i),'kind':'risk','title':'Search fixture','reference':f'R9{i:03d}'} for i in range(25))
    results=get(admin,path+'?q=Search').json
    assert results['more'] and len(results['records'])==20
    assert link(admin,case,[record['_id'],archived['_id']]).status_code==400
    assert not db.feedback_cases.find_one({'_id':case['_id']})['linked_ids']


def test_association_requires_permission_csrf_and_open_feedback(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='');record=risk(admin,db,'Existing risk')
    path='/planning/feedback/'+case['_id']
    assert admin.post(path+'/links',data={'record_id':record['_id']},base_url=BASE).status_code==400
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':False}})
    for route in (path+'/links',path+'/record-search','/planning/feedback/new'):
        assert get(admin,route).status_code==403
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':True}})
    assert public_get(app.test_client(),path+'/record-search').status_code==404
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'status':'Closed'}})
    assert post(admin,path+'/links',{'record_id':record['_id']},form=path).status_code==409
    assert not db.planning_records.find_one({'_id':record['_id']}).get('feedback_ids')


def test_all_existing_linked_actions_block_closure_and_reopening_is_guarded(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    records=[action(admin,db,'First follow-up'),action(admin,db,'Second follow-up')]
    link(admin,case,[r['_id'] for r in records])
    response=prepare_investigation(admin,db,case,outcome='existing',disposition='close')
    assert response.status_code==400 and all(r['reference'] in response.text for r in records)
    for record in records:
        current=db.planning_records.find_one({'_id':record['_id']})
        assert post(admin,'/planning/record/'+record['_id']+'/close',
            {'revision':current['revision'],'comment':'Work completed.'}).status_code==303
    finish_investigation(admin,db,case,outcome='existing',disposition='close')
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Closed'
    record=db.planning_records.find_one({'_id':records[0]['_id']})
    response=post(admin,'/planning/record/'+record['_id']+'/edit',{
        **MEMBERSHIP,'revision':record['revision'],'title':record['title'],'status':'Open',
        'due_date':record['due_date'],'comment':'Reopen work'})
    assert response.status_code==400 and 'feedback' in response.text.lower()
    assert db.planning_records.find_one({'_id':record['_id']})['status']=='Closed'


def test_create_plus_preserves_partial_answers_allows_two_risks_and_deduplicates_retry(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    ids=[]
    for n in range(2):
        path=start_creation(admin,db,case,'risk',category='',note='Unfinished finding '+str(n))
        response,data=save_created(admin,db,case,path,'risk')
        assert '/investigate?draft=' in response.location
        resumed=get(admin,response.location)
        assert 'Unfinished finding '+str(n) in resumed.text
        rows=list(db.planning_records.find({'source_feedback_id':case['_id'],'kind':'risk'}))
        assert len(rows)==n+1
        ids.append(rows[-1]['_id'])
        # Same token after back/refresh repairs the link and returns, without duplication.
        assert post(admin,path,data,form=response.location).status_code==303
        assert db.planning_records.count_documents({'source_feedback_id':case['_id'],'kind':'risk'})==n+1
    assert len(set(ids))==2
    for identity in ids:
        result=link(admin,case,[identity],action='unlink')
        assert result.status_code==400 and 'retain its source link' in result.text


def test_feedback_plan_can_include_milestones_and_returns_to_review(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='')
    path=start_creation(admin,db,case,'plan')
    response,_=save_created(admin,db,case,path,'plan',milestone_title='Deliver output',
        milestone_period='2027-P03',milestone_owner=person['email'],milestone_status='Not Started')
    plan=db.planning_records.find_one({'source_feedback_id':case['_id'],'kind':'plan'})
    assert plan and plan['feedback_ids']==[case['_id']]
    milestone=db.planning_records.find_one({'plan_id':plan['_id'],'kind':'milestone'})
    assert milestone['title']=='Deliver output' and milestone['original_period_id']=='2027-P03'
    assert get(admin,response.location).status_code==200 and not sent


def test_retry_repairs_interrupted_plan_and_milestone_creation(env,monkeypatch):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    path=start_creation(admin,db,case,'plan')
    data={**MEMBERSHIP,'title':'Plan with milestone','source_revision':case['revision'],
        'feedback_creation_token':hidden(get(admin,path),'feedback_creation_token'),
        'milestone_title':'Recover after interruption','milestone_period':'2027-P03'}
    original=db.planning_records.update_one
    def interrupted(query,update,**kwargs):
        if '-initial-' in query.get('_id',''): raise AutoReconnect('Injected fixture interruption')
        return original(query,update,**kwargs)
    with monkeypatch.context() as local:
        local.setattr(db.planning_records,'update_one',interrupted)
        assert post(admin,path,data).status_code==503
    assert db.planning_records.count_documents({'kind':'plan'})==1
    assert post(admin,path,data,form='/planning/feedback/'+case['_id']+'/investigate').status_code==303
    plan=db.planning_records.find_one({'kind':'plan'})
    assert '_initial_milestones' not in plan and plan['feedback_ids']==[case['_id']]
    assert db.planning_records.count_documents({'kind':'milestone','plan_id':plan['_id']})==1


def test_confirmation_rechecks_links_removed_in_another_tab(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='');record=risk(admin,db,'Existing risk')
    link(admin,case,[record['_id']])
    prepared=prepare_investigation(admin,db,case,outcome='existing')
    link(admin,case,[record['_id']],action='unlink')
    revision=db.feedback_cases.find_one({'_id':case['_id']})['revision']
    response=post(admin,prepared.location,{'revision':revision,'confirm':'yes'})
    assert response.status_code==400 and 'No work is linked now' in response.text
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Investigating'


def test_creation_token_is_bound_to_case_type_and_user(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='');_,other=submit(app,db,response_requested='')
    path='/planning/feedback/'+case['_id']+'/create/risk'
    token=hidden(get(admin,path),'feedback_creation_token')
    data={**MEMBERSHIP,'feedback_creation_token':token,'source_revision':case['revision'],'title':'Risk'}
    assert post(admin,path.replace(case['_id'],other['_id']),data).status_code==400
    assert post(admin,path.replace('/risk','/plan'),data).status_code==400
    assert post(admin,path,{**data,'feedback_creation_token':token+'bad'}).status_code==400
    assert db.planning_records.count_documents({})==0


def test_response_attachments_survive_create_navigation_and_remain_private_until_confirmation(env):
    app,db=env;admin=owner(app)
    visitor,case=submit(app,db)
    path=start_creation(admin,db,case,'risk',disposition='close',response='Review response',attachments=file(PDF,'evidence.pdf'))
    response,_=save_created(admin,db,case,path,'risk')
    resumed=get(admin,response.location)
    draft_id=parse_qs(urlsplit(response.location).query)['draft'][0]
    draft=db.feedback_reviews.find_one({'_id':draft_id});attachment=draft['attachments'][0]
    assert 'evidence.pdf' in resumed.text and 'Review response' in resumed.text
    assert public_get(visitor,'/feedback/attachments/'+attachment['id']).status_code==404
    path='/planning/feedback/'+case['_id']+'/investigate'
    result=post(admin,path,{'revision':db.feedback_cases.find_one({'_id':case['_id']})['revision'],
        'review_id':hidden(resumed,'review_id'),'resume_draft':draft_id,'category':'C1','outcome':'existing',
        'next_status':'Reviewed','disposition':'close','note':'Reviewed findings','response':'Review response'})
    assert result.status_code==303,result.text
    assert 'evidence.pdf' in get(admin,result.location).text
    revision=db.feedback_cases.find_one({'_id':case['_id']})['revision']
    assert post(admin,result.location,{'revision':revision,'confirm':'yes','mode':'portal'}).status_code==303
    assert public_get(visitor,'/feedback/attachments/'+attachment['id']).data==PDF
