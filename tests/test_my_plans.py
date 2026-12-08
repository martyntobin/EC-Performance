from test_accounts import env, owner, get, ADMIN
from test_planning import create


def test_plans_default_to_linked_user_with_toggle_and_export(env):
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    for role in ('accountable_id','responsible_id','lead_id'):
        create(c,db,'plan',title='Linked '+role,**{role:uid})
    mail=create(c,db,'plan',title='Email linked plan')
    db.planning_records.update_one({'_id':mail['_id']},{'$set':{'lead_email':ADMIN}})
    create(c,db,'plan',title='Unassigned plan')
    page=get(c,'/planning/plan').data
    assert b'My plans' in page and b'Show all' in page
    assert b'Unassigned plan' not in page
    assert b'Email linked plan' in page
    for role in ('accountable_id','responsible_id','lead_id'): assert ('Linked '+role).encode() in page
    all_page=get(c,'/planning/plan?view=all&q=Unassigned').data
    assert b'Unassigned plan' in all_page and b'Show mine' in all_page
    assert b'name="view" value="all"' in all_page
    assert b'view=mine' in all_page and b'q=Unassigned' in all_page
    assert b'Unassigned plan' not in get(c,'/planning/plan/export').data
    assert b'Unassigned plan' in get(c,'/planning/plan/export?view=all').data
    assert b'Unassigned plan' not in get(c,'/planning/plan?view=mine').data


def test_plan_roles_and_hidden_assurance_keep_reporting_data(env):
    import re
    from reporting import reporting_data
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    former=db.users.insert_one({'name':'Previous accountable','email':'former@example.com','status':'disabled'}).inserted_id
    p=create(c,db,'plan',title='Owned delivery plan',responsible_id=uid)
    db.planning_records.update_one({'_id':p['_id']},{'$set':{'accountable_id':str(former),'lead_email':'pending-lead@example.com'}})
    create(c,db,'milestone',plan_id=p['_id'],period_id='2025-P01',status='Not Started')
    before=next(r for r in reporting_data(db)['records'] if r['_id']==p['_id'])
    page=get(c,'/planning/plan').data.decode()
    headers=re.findall(r'<th scope="col">(.*?)</th>',page)
    assert headers==['Record','Accountable','Responsible','Performance lead','RAG','Expected completion year and period']
    detail=get(c,'/planning/record/'+p['_id']).data.decode()
    for label in ('Previous accountable','Reviewer','pending-lead@example.com'):
        assert label in page and label in detail
    header=re.search(r'<header class="plan-record-heading">.*?</header>',detail,re.S)[0]
    assert 'Expected completion year and period' in header
    assert '2024/25 · P01' in header
    assert '(end of period)' not in page and '(end of period)' not in detail
    assert 'Delivery assurance' not in detail and '<summary>Needs attention' not in detail
    after=next(r for r in reporting_data(db)['records'] if r['_id']==p['_id'])
    for key in ('rag','review_state','last_reviewed_date','review_due','needs_attention','overdue_milestones','missed_original_milestones','slipped_milestones','repeated_movement_milestones'):
        assert key in after and before[key]==after[key]
    assert after['overdue_milestones']==1 and after['missed_original_milestones']==1
