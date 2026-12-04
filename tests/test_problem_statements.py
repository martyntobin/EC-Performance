import pytest
from pymongo.errors import AutoReconnect
from test_accounts import env, owner, get, post, request_member, issue, activate
from test_planning import create, MEMBERSHIP
from problem_statements import IMPACT_FIELDS

DATA = dict(title='Improve dispatch',problem='Delays at stations',evidence='Observed dwell overruns',
    wsm_area='Ops Plan',ldg_area='Whole Route',source_organisation='Network Rail',raised_by='Reviewer',
    date_raised='2026-12-04',effort_score='6',**{k:'High' for k,_ in IMPACT_FIELDS})


def test_problem_validation_and_conversion(env):
    app,db=env;c=owner(app)
    for key in ['wsm_area','ldg_area','source_organisation','raised_by','date_raised','problem','title','effort_score'] + [k for k,_ in IMPACT_FIELDS]:
        assert post(c,'/planning/opportunity/new',{**DATA,key:''}).status_code==400
    assert post(c,'/planning/opportunity/new',{**DATA,'effort_score':'11'}).status_code==400
    assert post(c,'/planning/opportunity/new',{**DATA,'right_time_impact':'Extreme'}).status_code==400
    problem=create(c,db,'opportunity',**DATA)
    db.planning_lookups.insert_one({'_id':'model-ops','kind':'system_model','name':'Operating Plan','active':True})
    url='/planning/problem/'+problem['_id']+'/create-plan'
    page=get(c,url)
    assert page.status_code==200 and b'Observed dwell overruns' in page.data and b'value="model-ops" selected' in page.data
    assert db.planning_records.count_documents({'kind':'plan'})==0
    assert db.planning_records.find_one({'_id':problem['_id']})['status']=='Open'
    assert post(c,url,{'title':'Plan','source_revision':problem['revision']}).status_code==400
    plan_form={'title':'Dispatch plan','description':'Delays at stations\nObserved dwell overruns',**MEMBERSHIP,'system_model_id':'model-ops','source_revision':problem['revision']}
    assert post(c,url,{**plan_form,'source_revision':999}).status_code==409
    response=post(c,url,plan_form)
    assert response.status_code==303
    plan=db.planning_records.find_one({'kind':'plan'})
    source=db.planning_records.find_one({'_id':problem['_id']})
    assert source['status']=='Closed' and source['plan_id']==plan['_id']
    assert plan['source_problem_id']==problem['_id'] and plan['system_model_id']=='model-ops'
    assert plan['problem_context']['effort_score']==6
    assert b'Source problem statement' in get(c,response.location).data
    assert b'linked plan' in get(c,'/planning/record/'+problem['_id']).data
    # Retry with a valid token from a normal form; no second plan is created.
    assert post(c,url,plan_form,form='/planning/plan/new').status_code==303
    assert db.planning_records.count_documents({'kind':'plan'})==1
    assert get(c,'/planning/record/'+problem['_id']+'/edit').status_code==409
    listing=get(c,'/planning/opportunity').data
    assert b'Problem Statements' in listing and b'View linked plan' in listing and b'Reviewer' in listing
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert get(member,url).status_code==403


def test_conversion_recovers_after_insert_failure(env,monkeypatch):
    app,db=env;c=owner(app)
    problem=create(c,db,'opportunity',**DATA)
    url='/planning/problem/'+problem['_id']+'/create-plan'
    form={'title':'Prepared plan',**MEMBERSHIP,'source_revision':problem['revision']}
    original=db.planning_records.update_one
    def fail_insert(query,update,*args,**kwargs):
        if '$setOnInsert' in update: raise AutoReconnect('simulated interruption')
        return original(query,update,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(db.planning_records,'update_one',fail_insert)
        assert post(c,url,form).status_code==503
    assert db.planning_records.find_one({'_id':problem['_id']})['status']=='Open'
    assert get(c,'/planning/record/'+problem['_id']+'/edit').status_code==409
    assert post(c,url,form).status_code==303
    assert db.planning_records.count_documents({'kind':'plan'})==1
    assert db.planning_records.find_one({'_id':problem['_id']})['status']=='Closed'


def test_problem_status_and_area_filters(env):
    app,db=env;c=owner(app)
    problem=create(c,db,'opportunity',**DATA)
    create(c,db,'opportunity',**{**DATA,'title':'Fleet issue','wsm_area':'Fleet','ldg_area':'Kings Cross to Stoke (South)'})
    listing='/planning/opportunity'
    page=get(c,listing+'?wsm_area=Ops+Plan&ldg_area=Whole+Route')
    assert b'Improve dispatch' in page.data and b'Fleet issue' not in page.data
    assert b'Whole System Performance Model Category' in page.data
    url='/planning/problem/'+problem['_id']+'/status'
    def change(status,rev):
        return post(c,url,{'status':status,'revision':rev},form=listing)
    assert change('Invalid',1).status_code==400
    assert change('Hold',1).status_code==303
    filtered=get(c,listing+'?status=Hold&org_id=removed-filter').data
    assert b'Improve dispatch' in filtered and b'Fleet issue' not in filtered
    assert b'<select name="org_id"' not in filtered
    assert b'<select name="function_id"' not in filtered
    assert b'<select name="subfunction_id"' not in filtered
    assert b'<select name="status"' in filtered
    export=get(c,listing+'/export?status=Hold').data
    assert b'Improve dispatch' in export and b'Fleet issue' not in export

    assert change('Reject',1).status_code==409
    assert change('Reject',2).status_code==303
    assert get(c,'/planning/problem/'+problem['_id']+'/create-plan').status_code==409
    assert change('Open',3).status_code==303
    source=db.planning_records.find_one({'_id':problem['_id']})
    assert source['status']=='Open' and source['history'][-1]['after']['status']=='Open'
    db.planning_records.update_one({'_id':problem['_id']},{'$set':{'conversion_pending':{'_id':'pending'}}})
    assert change('Hold',4).status_code==409
    csv=get(c,listing+'/export?wsm_area=Ops+Plan').data
    assert b'Improve dispatch' in csv and b'Fleet issue' not in csv


def test_initial_milestones_validate_and_convert(env,monkeypatch):
    app,db=env;c=owner(app)
    problem=create(c,db,'opportunity',**DATA)
    url='/planning/problem/'+problem['_id']+'/create-plan'
    form={'title':'Plan with milestones',**MEMBERSHIP,'source_revision':problem['revision'],
          'milestone_title':['Review dispatch','Deliver change'],
          'milestone_period':['2027-P12','2027-P13'],
          'milestone_owner':['',''], 'milestone_status':['Not Started','Complete']}
    bad=post(c,url,{**form,'milestone_period':['invalid','2027-P13']})
    assert bad.status_code==400 and b'Review dispatch' in bad.data
    assert db.planning_records.count_documents({'kind':'plan'})==0
    assert db.planning_records.find_one({'_id':problem['_id']})['status']=='Open'
    original=db.planning_records.update_one
    def fail_second(query,update,*args,**kwargs):
        if query.get('_id','').endswith('-initial-1') and '$setOnInsert' in update:
            raise AutoReconnect('simulated child failure')
        return original(query,update,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(db.planning_records,'update_one',fail_second)
        assert post(c,url,form).status_code==503
    assert db.planning_records.count_documents({'kind':'milestone'})==1
    assert db.planning_records.find_one({'_id':problem['_id']})['status']=='Open'
    result=post(c,url,form)
    assert result.status_code==303
    plan=db.planning_records.find_one({'kind':'plan'})
    children=list(db.planning_records.find({'kind':'milestone'}))
    assert len(children)==2 and all(m['plan_id']==plan['_id'] for m in children)
    assert all(m['org_id']==plan['org_id'] for m in children)
    assert '_initial_milestones' not in plan
    assert db.planning_records.find_one({'_id':problem['_id']})['status']=='Closed'
    assert post(c,url,form,form='/planning/plan/new').status_code==303
    assert db.planning_records.count_documents({'kind':'milestone'})==2


def test_standalone_plan_initial_milestones_and_duplicate_submit(env):
    import re
    app,db=env;c=owner(app)
    page=get(c,'/planning/plan/new')
    token=re.search(rb'name="creation_token" value="([^"]+)"',page.data)[1].decode()
    form={'title':'New plan',**MEMBERSHIP,'creation_token':token,
          'milestone_title':['First output'],'milestone_period':['2027-P13'],
          'milestone_owner':[''],'milestone_status':['Not Started']}
    assert post(c,'/planning/plan/new',form).status_code==303
    assert post(c,'/planning/plan/new',form).status_code==303
    assert db.planning_records.count_documents({'kind':'plan'})==1
    assert db.planning_records.count_documents({'kind':'milestone'})==1
    assert post(c,'/planning/plan/new',{**form,'creation_token':'forged'}).status_code==400
