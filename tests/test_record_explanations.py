import re
from datetime import date,datetime,timezone
from delivery import milestone_delivery,plan_delivery,risk_explanation,action_explanation,overdue_reason,rollup_explanation
from scoring import DEFAULT_RULES,OVERDUE
from test_delivery import CAL,DAY,milestone,plan
from test_accounts import env,owner,get,post,ADMIN
from test_planning import create
from reporting import reporting_data


def test_explanations_follow_grace_baseline_and_movement():
    m=milestone(period_id='old',status='Started On-Track')
    before=milestone_delivery(m,CAL,date(2026,10,31),3)
    after=milestone_delivery(m,CAL,date(2026,11,1),3)
    assert before['rag']=='Green' and after['rag']=='Red'
    assert '28 Oct 2026' in after['rag_explanation'] and '31 Oct 2026' in after['rag_explanation'] and '01 Nov 2026' in after['rag_explanation']
    moved=milestone(period_id='future',original_period_id='old',status='Started On-Track')
    assessed=milestone_delivery(moved,CAL,DAY)
    assert assessed['rag']=='Red' and 'Original commitment Old' in assessed['rag_explanation']
    assert '2 rail periods later' in assessed['rag_explanation']
    complete=milestone_delivery({**moved,'status':'Complete'},CAL,DAY)
    assert complete['rag']=='Green' and 'Historical date movements do not' in complete['rag_explanation']
    missing=milestone_delivery(milestone(period_id='missing',status='Started On-Track'),CAL,DAY)
    assert missing['rag'] is None and 'missing from the calendar' in missing['rag_explanation']
    repeated=milestone(period_id='future',status='Not Started',history=[
        {'before':{'period_id':'future'},'after':{'period_id':'now'}},
        {'before':{'period_id':'now'},'after':{'period_id':'future'}}])
    assert 'changed 2 times' in milestone_delivery(repeated,CAL,DAY)['rag_explanation']


def test_rescheduled_overdue_explains_historical_decision():
    system={'at':datetime(2026,11,1,tzinfo=timezone.utc),'by':'system','after':{'status':OVERDUE},'message':overdue_reason(CAL[0],3)}
    moved=milestone(period_id='future',status=OVERDUE,history=[system,{'before':{'period_id':'old'},'after':{'period_id':'future'}}])
    result=milestone_delivery(moved,CAL,DAY)
    reason=result['status_explanation']
    assert 'Completion period Old' in reason and 'current forecast is Future' in reason
    assert 'recorded overdue status remains until it is updated' in reason
    assert result['rag']=='Red'


def test_plan_risk_and_action_explanations_identify_the_driver():
    moved=milestone(title='Critical delivery',period_id='future',original_period_id='old',status='Started On-Track')
    assessed=plan_delivery(plan(delivery_confidence='Off track'),[moved],CAL,DAY,DEFAULT_RULES)
    assert 'Critical delivery' in assessed['rag_explanation'] and 'Original commitment' in assessed['rag_explanation']
    assert not any(f['code']=='confidence' for f in assessed['attention_flags'])
    blocked=plan_delivery(plan(blocker='Access unavailable'),[],CAL,DAY,DEFAULT_RULES)
    assert blocked['rag']=='Amber' and 'Access unavailable' in blocked['rag_explanation']
    assert 'all 1 active milestones are Complete' in plan_delivery(plan(),[milestone(status='Complete')],CAL,DAY,DEFAULT_RULES)['rag_explanation']
    assert 'no active milestones' in plan_delivery(plan(),[],CAL,DAY,DEFAULT_RULES)['rag_explanation']
    assert 'all unfinished milestones are Not Started' in plan_delivery(plan(),[milestone(period_id='future',status='Not Started')],CAL,DAY,DEFAULT_RULES)['rag_explanation']
    risk=risk_explanation({'residual_impact':4,'residual_likelihood':5,'status':'Open'},DEFAULT_RULES)
    assert '4 × likelihood 5 = 20' in risk and 'Red starts at 18' in risk
    assert 'Red because' in action_explanation({'status':'Open','due_date':'2026-11-09'},DAY)
    assert 'not passed' in action_explanation({'status':'Open','due_date':'2026-11-10'},DAY)
    assert 'Complete' in action_explanation({'status':'Closed','due_date':'2026-11-09'},DAY)


def test_grouped_work_empty_states_and_retired_confidence(env):
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    p=create(c,db,'plan',responsible_id=uid)
    path='/planning/record/'+p['_id']
    html=get(c,path).data.decode()
    assert html.count('<p class="muted">None.</p>')==3
    m=create(c,db,'milestone',title='Only milestone',plan_id=p['_id'],period_id='2025-P01',status='Not Started')
    risk=create(c,db,'risk',title='Only risk',plan_id=p['_id'],from_date='2026-01-01',to_date='2028-12-31',inherent_impact=5,inherent_likelihood=5,residual_impact=4,residual_likelihood=5,status='Open')
    a=create(c,db,'action',title='Only action',plan_id=p['_id'],due_date='2026-01-01',status='Open')
    db.planning_records.update_one({'_id':p['_id']},{'$set':{'delivery_confidence':'Off track'}})
    html=get(c,path).data.decode()
    for kind,label in [('milestone','Only milestone'),('risk','Only risk'),('action','Only action')]:
        group=re.search(r'id="linked-'+kind+r'".*?</details>',html,re.S)[0]
        assert label in group
        for other in ('Only milestone','Only risk','Only action'):
            if other!=label: assert other not in group
    assert 'Owner confidence' not in html and 'Off track' not in html
    assert 'data-explanation="Completion period' in html and '3-day grace period' in html
    assert 'Delivery confidence' not in get(c,'/planning/updates').data.decode()
    assert 'delivery_confidence' not in get(c,'/planning/plan/export?view=all').data.decode()
    assert 'delivery_confidence' not in reporting_data(db)['record_columns']
    review=post(c,'/planning/plan/'+p['_id']+'/review',{'revision':1,'review_mode':'updated','progress_summary':'Done','next_step':'Next','blocker':'','delivery_confidence':'forged'},form='/planning/updates')
    assert review.status_code==303
    saved=db.planning_records.find_one({'_id':p['_id']})
    assert saved['delivery_confidence']=='Off track' # Preserve history, ignore retired input.
    assert 'delivery_confidence' not in saved['history'][-1]['after']
