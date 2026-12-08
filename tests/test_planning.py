from datetime import date, timedelta
import json
import pytest
from test_accounts import env, owner, request_member, issue, activate, get, post, ADMIN, EMAIL, PW
from scoring import *

MEMBERSHIP = {'org_id':'org-network-rail','function_id':'test-fn','subfunction_id':'test-sub'}

def create(c, db, kind, **values):
    response = post(c, '/planning/'+kind+'/new', {'title':'Test '+kind, **MEMBERSHIP, **values}, form='/planning/plan' if kind=='milestone' else None)
    assert response.status_code == 303, response.data.decode()
    return db.planning_records.find_one({'_id':response.location.rsplit('/',1)[-1]})

def test_all_views_and_linked_records(env):
    app, db = env
    c = owner(app)
    for path in ['/workspace','/planning','/settings','/profile','/planning/reports'] + ['/planning/'+k for k in ['plan','risk','action','opportunity']] + ['/planning/'+k+'/new' for k in ['plan','risk','action','opportunity']] + ['/planning/settings/'+k for k in ['rag','periods','forum','flag','link','people','email','overview']]:
        r = get(c,path)
        assert r.status_code == 200, (path,r.data.decode())
    p = create(c,db,'plan',description='A plan')
    m = create(c,db,'milestone',plan_id=p['_id'],period_id='2027-P13',status='Started - Major Issue')
    risk = create(c,db,'risk',plan_id=p['_id'],from_date='2026-04-01',to_date='2027-03-31',inherent_impact=5,inherent_likelihood=5,residual_impact=4,residual_likelihood=5,status='Open')
    a = create(c,db,'action',plan_id=p['_id'],due_date='2026-01-01',status='Open')
    o = create(c,db,'opportunity',problem='Problem',wsm_area='Recovery',ldg_area='Whole Route',source_organisation='Network Rail',raised_by='Reviewer',date_raised='2026-12-04',right_time_impact='High',t3_impact='High',cancellations_impact='Medium',customer_impact='High',reputation_impact='Low',effort_score='4')
    for r in [p,m,risk,a,o]:
        assert get(c,'/planning/record/'+r['_id']).status_code==200
        assert get(c,'/planning/record/'+r['_id']+'/edit').status_code==200
        assert get(c,'/planning/'+r['kind']+'/export').status_code==200
    assert b'Late' in get(c,'/planning/record/'+a['_id']).data
    assert get(c,'/planning?period_id=2027-P13').status_code==200


def test_scoring_boundaries_and_worst():
    rules=DEFAULT_RULES
    green={'status':'Not Started','period_id':'p'}
    red={'status':'Started - Major Issue','period_id':'p'}
    amber={'status':'Delayed','period_id':'p'}
    assert individual_plan([green,red],{'p'})=='Red'
    assert MILESTONE_RAG[OVERDUE]=='Red'
    assert individual_plan([{'status':'Complete','period_id':'p'}],{'p'})=='Complete'
    assert plan_rollup([red]+[green]*4,rules)['rag']=='Green' # exactly20%
    assert plan_rollup([red]*2+[green]*3,rules)['rag']=='Red'
    assert plan_rollup([amber]*4+[green],rules)['rag']=='Green' # exactly80%
    assert plan_rollup([amber]*5,rules)['rag']=='Amber'
    low={'residual_impact':1,'residual_likelihood':1}
    high={'residual_impact':5,'residual_likelihood':5}
    mid={'residual_impact':3,'residual_likelihood':4}
    assert risk_rollup([high,low],rules)['rag']=='Green' # exactly50%
    assert risk_rollup([high,high,low],rules)['rag']=='Red'
    assert risk_rollup([mid]+[low]*4,rules)['rag']=='Green'
    assert risk_rollup([mid]*2+[low]*3,rules)['rag']=='Amber'
    assert overall_rag('Red','Green','Green',rules)['rag']=='Amber'
    assert overall_rag('Red','Green','Green',rules)['raw']==2.2
    assert overall_rag('Green','Green','Green',rules)['weights']['Plans']==.6
    assert overall_rag(None,'Green','Green',rules)['rag'] is None
    half={**rules,'plan_weight':1,'risk_weight':2,'action_weight':1}
    assert overall_rag('Red','Green','Green',half)['score']==2
    period={'end':'2026-12-01'}
    assert not overdue_milestone(green,period,date(2026,12,4))
    assert overdue_milestone(green,period,date(2026,12,5))
    assert overdue_milestone(amber,period,date(2026,12,5))
    assert action_rag({'status':'Open','due_date':'2026-12-04'},date(2026,12,4))=='Green'
    assert action_rag({'status':'Closed','due_date':'2025-01-01'},date(2026,12,4))=='Green'


def test_validation_concurrency_audit_overdue(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan')
    m=create(c,db,'milestone',plan_id=p['_id'],period_id='2025-P01',status='Not Started')
    detail='/planning/record/'+m['_id']
    assert b'System Change - Overdue' in get(c,detail).data
    current=db.planning_records.find_one({'_id':m['_id']})
    assert current['revision']==2 and len(current['comments'])==1
    get(c,detail)
    assert db.planning_records.find_one({'_id':m['_id']})['revision']==2
    update={**MEMBERSHIP,'title':'Changed','plan_id':p['_id'],'period_id':'2025-P01','status':'Complete','revision':2}
    assert post(c,detail+'/edit',update).status_code==400 # explanation mandatory
    assert post(c,detail+'/edit',{**update,'comment':'Delivery completed'}).status_code==303
    assert post(c,detail+'/edit',{**update,'comment':'Stale overwrite'}).status_code==409
    assert post(c,detail+'/comment',{'body':'Update','revision':3},detail).status_code==303
    assert len(db.planning_records.find_one({'_id':m['_id']})['comments'])==3
    assert post(c,'/planning/plan/new',{'title':'Invalid','org_id':'org-lner','function_id':'test-fn','subfunction_id':'test-sub'}).status_code==400
    assert post(c,'/planning/plan/new',{'title':'Invalid URL',**MEMBERSHIP,'sketch_url':'javascript:alert(1)'}).status_code==400
    assert post(c,'/planning/record/'+p['_id']+'/archive',{'revision':1},'/planning/record/'+p['_id']).status_code==303
    assert db.planning_records.find_one({'_id':p['_id']})['archived'] is False


def test_viewer_pbr_permissions_and_snapshots(env):
    app,db=env;admin=owner(app)
    member,user=request_member(app,db);activate(member,issue(admin,user['_id']))
    p=create(admin,db,'plan',title='Original')
    create(admin,db,'milestone',plan_id=p['_id'],period_id='2027-P09',status='Started - Major Issue')
    risk=create(admin,db,'risk',from_date='2026-04-01',to_date='2027-03-31',inherent_impact=5,inherent_likelihood=5,residual_impact=2,residual_likelihood=2,status='Open')
    create(admin,db,'action',due_date='2027-01-01',status='Open')
    data={**MEMBERSHIP,'period_id':'2027-P09','summary':'Period assessment','risks':[risk['_id']]}
    assert post(member,'/planning/reports',data).status_code==403
    db.users.update_one({'_id':user['_id']},{'$set':{'pbr_access':True}})
    for n in [1,2]:
        response=post(member,'/planning/reports',data)
        assert response.status_code==303,response.data
        report=db.pbr_reports.find_one({'_id':response.location.rsplit('/',1)[-1]})
        assert report['version']==n
        assert get(member,response.location).status_code==200
        assert get(member,response.location+'?format=csv').status_code==200
        assert json.loads(get(member,response.location+'?format=json').data)['summary']=='Period assessment'
    db.planning_records.update_one({'_id':p['_id']},{'$set':{'title':'New title'}})
    assert b'Original' in get(member,response.location).data
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert get(member,'/planning/plan').status_code==200
    assert get(member,'/planning/plan/new').status_code==403
    assert post(member,'/planning/record/'+p['_id']+'/comment',{'body':'No','revision':1},'/account').status_code==403
    assert post(member,'/planning/reports',data).status_code==403
    assert get(member,'/planning/settings/rag').status_code==403
    assert get(app.test_client(),'/planning/plan/export').status_code==302


def test_hierarchy_archive_and_settings(env):
    app,db=env;c=owner(app)
    from hierarchy import Hierarchy, HierarchyError
    h=Hierarchy(db)
    assert h.path(**{'org_id':'org-network-rail','function_id':'test-fn','subfunction_id':'test-sub'})['function']=='Operations'
    assert post(c,'/settings',{'action':'rename','id':'test-fn','kind':'function','revision':1,'name':'Ops'}).status_code==303
    assert h.profile(MEMBERSHIP)['function']=='Ops'
    assert post(c,'/settings',{'action':'archive','id':'test-fn','kind':'function','revision':2}).status_code==303
    assert not any(u['_id']=='test-sub' for u in h.choices())
    with pytest.raises(HierarchyError): h.path(**MEMBERSHIP)
    assert post(c,'/settings',{'action':'restore','id':'test-fn','kind':'function','revision':3}).status_code==303
    assert post(c,'/planning/settings/forum',{'name':'Test forum','active':'yes'}).status_code==303
    assert post(c,'/planning/settings/link',{'name':'Bad','url':'http://example.com','active':'yes'}).status_code==400
    assert post(c,'/planning/settings/rag',{**DEFAULT_RULES,'revision':1,'risk_amber_min':20,'risk_red_min':18}).status_code==400
    assert post(c,'/planning/settings/rag',{**DEFAULT_RULES,'revision':1,'plan_red_pct':25}).status_code==303
    assert post(c,'/planning/settings/rag',{**DEFAULT_RULES,'revision':1}).status_code==409
    assert get(c,'/planning/settings/periods?id=2027-P01').status_code==200
    assert get(c,'/planning/reminders/overdue').status_code==200
    ownerid=str(db.users.find_one({'email':ADMIN})['_id'])
    assert get(c,'/planning/settings/people?id='+ownerid).status_code==200
    assert post(c,'/planning/settings/people',{'id':ownerid,'revision':1,'role':'viewer',**MEMBERSHIP}).status_code==403


def test_period_rollover_snapshot_and_csv_safety(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan',title='=formula')
    create(c,db,'milestone',plan_id=p['_id'],period_id='2026-P13',status='Started - Major Issue')
    create(c,db,'milestone',plan_id=p['_id'],period_id='2027-P01',status='Complete')
    response=get(c,'/planning?period_id=2027-P01')
    assert b'My plans' in response.data and b'scope-filters' not in response.data
    csv=get(c,'/planning/plan/export?view=all').data.decode('utf-8-sig')
    assert "'=formula" in csv
    response=post(c,'/planning/reports',{**MEMBERSHIP,'period_id':'2027-P01','summary':'Rollover'})
    assert response.status_code==303
    report=db.pbr_reports.find_one()
    assert next(r for r in report['snapshot'] if r['kind']=='plan')['rag']=='Red'
    assert report['card']['plan']['total']==2


def test_action_owner_classification_and_xss(env):
    app,db=env;c=owner(app)
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    a=create(c,db,'action',title='<script>alert(1)</script>',owner_id=str(user['_id']),due_date='2027-01-01',status='Open',org_id='forged',function_id='forged',subfunction_id='forged')
    assert a['org_id']=='org-network-rail'
    page=get(c,'/planning/record/'+a['_id']).data
    assert b'<script>alert(1)</script>' not in page
    assert b'&lt;script&gt;' in page


def test_plan_quick_views_are_scoped_and_permission_checked(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan',title='Selected plan')
    other=create(c,db,'plan',title='Other plan')
    m=create(c,db,'milestone',title='Visible milestone',plan_id=p['_id'],period_id='2027-P09',status='Delayed')
    create(c,db,'milestone',title='Hidden other milestone',plan_id=other['_id'],period_id='2027-P09',status='Delayed')
    root='/planning/record/'+p['_id']+'/quick/'
    response=get(c,root+'milestone?fragment=1')
    assert response.status_code==200 and b'Visible milestone' in response.data
    assert b'Hidden other milestone' not in response.data and b'<html' not in response.data
    assert b'Visible milestone' not in get(c,root+'milestone?fragment=1&period=8').data
    assert b'Visible milestone' in get(c,root+'milestone?fragment=1&period=9&year=2027').data
    assert get(c,root+'milestone?period=14').status_code==400
    for section in ['milestone','risk','action','notes','audit','details']:
        assert get(c,root+section).status_code==200
        assert get(c,root+section+'?fragment=1').status_code==200
    assert get(app.test_client(),root+'milestone?fragment=1').status_code==302
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    html=get(member,root+'milestone?fragment=1').data
    assert b'Visible milestone' in html and b'>Update</a>' not in html and b'Add milestone' not in html
    assert get(member,'/planning/record/'+m['_id']+'/quick/details?fragment=1').status_code==200
    assert get(member,'/planning/record/'+m['_id']+'/quick/milestone').status_code==404


def test_popup_milestone_creation_validation_and_parent(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan')
    path='/planning/record/'+plan['_id']+'/quick-add-milestone?fragment=1&period=9&year=2027'
    assert get(c,path).status_code==200
    bad=post(c,path,{'title':'Keep my title','period_id':'bad','status':'Not Started'})
    assert bad.status_code==400 and b'Keep my title' in bad.data and b'data-quick-save' in bad.data
    result=post(c,path,{'title':'Popup milestone','period_id':'2027-P09','status':'Not Started','plan_id':'forged'})
    assert result.status_code==200 and result.json['saved']
    milestone=db.planning_records.find_one({'title':'Popup milestone'})
    assert milestone['plan_id']==plan['_id'] and milestone['function_id']=='test-fn'
    assert 'period=9' in result.json['return_url'] and 'year=2027' in result.json['return_url']
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert get(member,path).status_code==403
    db.planning_records.update_one({'_id':plan['_id']},{'$set':{'archived':True}})
    assert get(c,path).status_code==409


def test_simplified_milestone_edit_keeps_details_and_audit(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan')
    m=create(c,db,'milestone',plan_id=p['_id'],description='Retain historical detail',period_id='2027-P13',status='Not Started')
    path='/planning/record/'+m['_id']+'/quick-edit-milestone?fragment=1'
    form=get(c,path)
    assert form.status_code==200 and b'name="description"' not in form.data and b'name="org_id"' not in form.data
    data={'title':'Updated milestone','period_id':'2027-P13','status':'Complete','revision':1}
    assert post(c,path,data).status_code==400
    response=post(c,path,{**data,'comment':'Delivered'})
    assert response.status_code==200 and response.json['saved']
    saved=db.planning_records.find_one({'_id':m['_id']})
    assert saved['description']=='Retain historical detail' and saved['comments'][-1]['body']=='Delivered'
    assert post(c,path,{**data,'comment':'Stale write'}).status_code==400
    html=get(c,'/planning/record/'+m['_id']+'/edit').data
    assert b'name="org_id"' not in html and b'name="external_owner"' not in html


def test_system_model_classification_and_exports(env):
    app, db = env
    c = owner(app)
    assert post(c, '/planning/settings/system_model', {'name':'Test category', 'active':'yes'}).status_code == 303
    category = db.planning_lookups.find_one({'kind':'system_model'})
    p = create(c, db, 'plan', title='Classified plan', system_model_id=category['_id'])
    create(c, db, 'plan', title='Unclassified plan')
    action = create(c, db, 'action', plan_id=p['_id'], due_date='2027-03-01', status='Open')
    filtered = get(c, '/planning/plan?view=all&system_model_id='+category['_id']).data
    assert b'Classified plan' in filtered and b'Unclassified plan' not in filtered
    export = get(c, '/planning/plan/export?view=all&system_model_id='+category['_id']).data
    assert b'Test category' in export and b'Unclassified plan' not in export
    assert b'Test category' in get(c, '/planning/action/export?view=all').data
    assert post(c, '/planning/plan/new', {'title':'Invalid', **MEMBERSHIP, 'system_model_id':'missing'}).status_code == 400
    db.planning_lookups.update_one({'_id':category['_id']}, {'$set':{'active':False}})
    assert post(c, '/planning/plan/new', {'title':'Inactive', **MEMBERSHIP, 'system_model_id':category['_id']}).status_code == 400
    url = '/planning/record/'+p['_id']+'/edit'
    assert post(c, url, {'title':'Retained category', **MEMBERSHIP, 'revision':p['revision'], 'system_model_id':category['_id']}).status_code == 303
    assert b'Test category' in get(c, '/planning/record/'+p['_id']).data
