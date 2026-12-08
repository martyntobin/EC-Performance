from test_accounts import env, owner, get, post
from test_planning import create, MEMBERSHIP
from milestone_schedule import baseline, schedule_report
from audit_display import format_history
from reporting import reporting_data


def test_baseline_cross_year_and_missing_history():
    periods=[{'_id':'a','start':'2026-03-01','name':'2025/26 P13','year':2026,'number':13},
             {'_id':'b','start':'2026-04-01','name':'2026/27 P01','year':2027,'number':1}]
    r={'period_id':'b','history':[{'after':{'period_id':'a'}},
        {'before':{'period_id':'a'},'after':{'period_id':'b'},'message':'Supplier delay'}]}
    assert baseline(r)==('a','audit_history')
    result=schedule_report(r,periods)
    assert result['periods_moved']==1 and result['original_year']==2026
    assert result['period_change_count']==1 and result['latest_period_change_reason']=='Supplier delay'
    assert baseline({'period_id':'b'})==('b','current_period_fallback')


def test_milestone_period_reason_and_plan_audit(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan')
    milestone=create(c,db,'milestone',title='Delivery commitment',plan_id=plan['_id'],period_id='2027-P12',status='Not Started')
    edit='/planning/record/'+milestone['_id']+'/edit'
    form={'title':'Delivery commitment','plan_id':plan['_id'],'period_id':'2027-P13','status':'Not Started','revision':1}
    assert post(c,edit,form).status_code==400
    assert post(c,edit,{**form,'comment':'Supplier delay'}).status_code==303
    updated=db.planning_records.find_one({'_id':milestone['_id']})
    assert updated['original_period_id']=='2027-P12'
    quick='/planning/record/'+milestone['_id']+'/quick-edit-milestone'
    assert post(c,quick,{**form,'period_id':'2028-P01','revision':2}).status_code==400
    assert post(c,quick,{**form,'period_id':'2028-P01','revision':2,'comment':'Testing not complete'}).status_code==303
    updated=db.planning_records.find_one({'_id':milestone['_id']})
    assert updated['original_period_id']=='2027-P12'
    info=schedule_report(updated,list(db.planning_periods.find()))
    assert info['periods_moved']==2 and info['period_change_count']==2
    report=next(r for r in reporting_data(db)['records'] if r['_id']==milestone['_id'])
    assert report['original_period_id']=='2027-P12' and report['periods_moved']==2
    assert report['latest_period_change_reason']=='Testing not complete'
    db.planning_records.update_one({'_id':milestone['_id']},{'$set':{'archived':True}})
    events=format_history(plan,db)
    assert any(e['message']=='Supplier delay' and e['record_id']==milestone['_id'] for e in events)
    page=get(c,'/planning/record/'+plan['_id']).data
    assert b'Testing not complete' in page and b'EAST COAST PERFORMANCE' not in page
    assert b'original_period_id' in get(c,'/planning/milestone/export').data


def test_plan_completion_tracks_latest_nonarchived_milestone(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan')
    assert b'Not scheduled' in get(c,'/planning/plan?view=all').data
    first=create(c,db,'milestone',plan_id=plan['_id'],period_id='2027-P12',status='Complete')
    last=create(c,db,'milestone',plan_id=plan['_id'],period_id='2028-P01',status='Not Started')
    end=db.planning_periods.find_one({'_id':'2028-P01'})['end']
    row=next(r for r in reporting_data(db)['records'] if r['_id']==plan['_id'])
    assert row['expected_completion_date']==end and row['due_date']==end
    page=get(c,'/planning/plan?view=all').data
    assert b'Expected completion year and period' in page
    assert db.planning_periods.find_one({'_id':'2028-P01'})['name'].encode() in page
    assert b'(end of period)' not in page
    detail=get(c,'/planning/record/'+plan['_id']).data
    assert b'Expected completion year and period' in detail and b'(end of period)' not in detail
    db.planning_records.update_one({'_id':last['_id']},{'$set':{'archived':True}})
    row=next(r for r in reporting_data(db)['records'] if r['_id']==plan['_id'])
    assert row['expected_completion_date']==db.planning_periods.find_one({'_id':'2027-P12'})['end']
    db.planning_records.update_one({'_id':first['_id']},{'$set':{'period_id':'2027-P13'}})
    row=next(r for r in reporting_data(db)['records'] if r['_id']==plan['_id'])
    assert row['expected_completion_date']==db.planning_periods.find_one({'_id':'2027-P13'})['end']
