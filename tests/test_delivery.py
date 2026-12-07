from datetime import date, datetime, timedelta, timezone
from delivery import milestone_delivery, plan_delivery, review_state
from scoring import DEFAULT_RULES, individual_plan
from test_accounts import env, owner, get, post, ADMIN, request_member, issue, activate
from test_planning import create
from reporting import reporting_data

CAL=[{'_id':'old','start':'2026-10-01','end':'2026-10-28','name':'Old','year':2027,'number':8},
     {'_id':'now','start':'2026-10-29','end':'2026-11-25','name':'Now','year':2027,'number':9},
     {'_id':'future','start':'2026-11-26','end':'2026-12-23','name':'Future','year':2027,'number':10}]
DAY=date(2026,11,10)

def milestone(**kwargs):
    return {'_id':'m','kind':'milestone','title':'Delivery','period_id':'old','status':'Delayed','owner_id':'owner',**kwargs}

def plan(**kwargs):
    return {'_id':'p','kind':'plan','title':'Plan','created':datetime(2026,10,1,tzinfo=timezone.utc),'responsible_id':'owner','accountable_id':'owner',**kwargs}

def test_older_unfinished_work_and_original_commitment_stay_red():
    moved=milestone(period_id='future',original_period_id='old',status='Started On-Track')
    future=milestone(_id='m2',period_id='future',status='Started On-Track')
    result=plan_delivery(plan(),[moved,future],CAL,DAY,DEFAULT_RULES)
    assert result['rag']=='Red' and result['missed_original_milestones']==1
    assert result['slipped_milestones']==1
    assert individual_plan([milestone(status='Started - Major Issue'),future],{'future'})=='Red'
    assert milestone_delivery(milestone(),CAL,DAY)['rag']=='Red'
    complete=plan_delivery(plan(),[milestone(status='Complete')],CAL,DAY,DEFAULT_RULES)
    assert complete['rag']=='Complete' and complete['overdue_milestones']==0

def test_slippage_repeated_changes_and_unstarted_work():
    m=milestone(period_id='future',original_period_id='now',status='Not Started')
    assert plan_delivery(plan(),[m],CAL,DAY,DEFAULT_RULES)['rag']=='Amber'
    repeated=milestone(period_id='future',history=[
        {'before':{'period_id':'future'},'after':{'period_id':'now'}},
        {'before':{'period_id':'now'},'after':{'period_id':'future'}}],status='Not Started')
    out=plan_delivery(plan(),[repeated],CAL,DAY,DEFAULT_RULES)
    assert out['repeated_movement_milestones']==1 and out['rag']=='Amber'
    future=milestone(period_id='future',status='Not Started')
    assert plan_delivery(plan(),[future],CAL,DAY,DEFAULT_RULES)['rag'] is None

def test_freshness_uses_explicit_review_and_period_duration():
    p=plan(updated=datetime(2026,11,10,tzinfo=timezone.utc))
    assert review_state(p,CAL,DAY)['review_due']
    p['last_reviewed_at']=datetime(2026,11,1,tzinfo=timezone.utc)
    assert not review_state(p,CAL,DAY)['review_due']
    assert review_state(p,CAL,DAY)['review_due_date']=='2026-11-29'

def test_attention_and_review_workflow(env):
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    p=create(c,db,'plan',title='My delivery plan',responsible_id=uid,accountable_id=uid)
    unassigned=create(c,db,'plan',title='Unassigned plan')
    m=create(c,db,'milestone',title='Historic commitment',plan_id=p['_id'],period_id='2025-P01',status='Delayed')
    updates='/planning/updates'
    page=get(c,updates).data
    assert b'My delivery plan' in page and b'Unassigned plan' not in page
    assert b'Historic commitment' in page
    assert b'Historic commitment' in get(c,'/planning/attention?reason=baseline').data
    review='/planning/plan/'+p['_id']+'/review'
    form={'revision':1,'review_mode':'updated','progress_summary':'Reviewed evidence','next_step':'Complete testing','blocker':'Awaiting access','delivery_confidence':'At risk'}
    assert post(c,review,{**form,'next_step':''},form=updates).status_code==400
    assert 'last_reviewed_at' not in db.planning_records.find_one({'_id':p['_id']})
    assert post(c,review,form,form=updates).status_code==303
    saved=db.planning_records.find_one({'_id':p['_id']})
    assert saved['next_step']=='Complete testing' and saved['blocker']=='Awaiting access'
    assert saved['history'][-1]['action']=='Periodic update'
    assert post(c,review,form,form=updates).status_code==409
    assert post(c,review,{'revision':2,'review_mode':'no_change','blocker':'forged'},form=updates).status_code==303
    saved=db.planning_records.find_one({'_id':p['_id']})
    assert saved['blocker']=='Awaiting access' and saved['history'][-1]['action']=='Reviewed — no change'
    assert b'Awaiting access' in get(c,'/planning/attention?reason=blocked').data
    assert post(c,'/planning/plan/'+unassigned['_id']+'/review',{'revision':1,'review_mode':'no_change'},form=updates).status_code==403
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert get(member,updates).status_code==403
    assert get(member,'/planning/attention').status_code==200
    data=next(r for r in reporting_data(db)['records'] if r['_id']==p['_id'])
    assert data['rag']=='Red' and data['delivery_confidence']=='At risk'
    assert not data['review_due'] and data['missed_original_milestones']==1
    assert b'Periodic update' in get(c,'/planning/record/'+p['_id']).data

def test_reconcile_marks_delayed_overdue_once(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan')
    m=create(c,db,'milestone',plan_id=p['_id'],period_id='2025-P01',status='Started - Minor Issue')
    get(c,'/planning/attention')
    first=db.planning_records.find_one({'_id':m['_id']})
    get(c,'/planning/attention')
    second=db.planning_records.find_one({'_id':m['_id']})
    assert first['status']=='System Change - Overdue'
    assert first['revision']==second['revision']

def test_review_ajax_validation_conflict_and_freshness_response(env):
    import re
    from test_accounts import BASE
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    p=create(c,db,'plan',responsible_id=uid,accountable_id=uid)
    url='/planning/plan/'+p['_id']+'/review'
    def submit(values):
        page=get(c,'/planning/updates')
        token=re.search(rb'name="csrf_token" value="([^"]+)"',page.data)[1].decode()
        return c.post(url,base_url=BASE,headers={'X-Requested-With':'XMLHttpRequest','Referer':BASE+'/planning/updates'},
                      data={**values,'csrf_token':token})
    invalid=submit({'revision':1,'review_mode':'updated'})
    assert invalid.status_code==400 and 'error' in invalid.json
    saved=submit({'revision':1,'review_mode':'no_change'})
    assert saved.status_code==200 and saved.json['revision']==2
    assert saved.json['review_state']=='Reviewed' and isinstance(saved.json['attention'],list)
    stale=submit({'revision':1,'review_mode':'no_change'})
    assert stale.status_code==409 and 'retained' in stale.json['error']
    assert len(db.planning_records.find_one({'_id':p['_id']})['history'])==2

def test_periodic_reviews_responsible_only_and_reassignment(env,monkeypatch):
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    accountable=create(c,db,'plan',title='Accountable only',accountable_id=uid)
    lead=create(c,db,'plan',title='Lead only',lead_id=uid)
    assigned=create(c,db,'plan',title='Responsible by account',responsible_id=uid)
    email=create(c,db,'plan',title='Responsible by email')
    db.planning_records.update_one({'_id':email['_id']},{'$set':{'responsible_email':ADMIN}})
    conflicting=create(c,db,'plan',title='Conflicting email')
    db.planning_records.update_one({'_id':conflicting['_id']},{'$set':{'responsible_email':ADMIN,'responsible_id':'different-user'}})
    page=get(c,'/planning/updates').data
    assert b'Responsible by account' in page and b'Responsible by email' in page
    assert b'Accountable only' not in page and b'Lead only' not in page and b'Conflicting email' not in page
    # Other linked roles remain visible in the broader My plans list.
    general=get(c,'/planning/plan').data
    assert b'Accountable only' in general and b'Lead only' in general
    def review(p):
        return post(c,'/planning/plan/'+p['_id']+'/review',{'revision':db.planning_records.find_one({'_id':p['_id']})['revision'],'review_mode':'no_change'},form='/planning/updates')
    for p in (accountable,lead,conflicting):
        assert review(p).status_code==403
    assert review(email).status_code==303
    # Assignment is checked again at the atomic write, including an in-flight change.
    original=db.planning_records.update_one
    def reassigned(query,update,*args,**kwargs):
        if query.get('_id')==assigned['_id'] and 'last_reviewed_at' in update.get('$set',{}):
            original({'_id':assigned['_id']},{'$set':{'responsible_id':'different-user','responsible_email':''}})
        return original(query,update,*args,**kwargs)
    with monkeypatch.context() as patch:
        patch.setattr(db.planning_records,'update_one',reassigned)
        assert review(assigned).status_code==409
    assert 'last_reviewed_at' not in db.planning_records.find_one({'_id':assigned['_id']})
