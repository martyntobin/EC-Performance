from test_accounts import env, owner, request_member, issue, activate, get, post, EMAIL
from test_planning import create
from assignments import normalise_email
import pytest


def test_email_assignments_wait_for_activation(env, monkeypatch):
    app, db = env
    monkeypatch.setattr('assignments.urlopen', lambda *a, **k: pytest.fail('Sending must remain disabled'))
    app.config.update(RESEND_API_KEY='test-unused', MAIL_FROM='test@example.com', MAIL_ASSIGNMENTS_ENABLED=False)
    admin = owner(app)
    p = create(admin, db, 'plan', responsible_contact=EMAIL.upper(), accountable_contact=EMAIL, lead_contact=EMAIL)
    route='/planning/record/'+p['_id']+'/quick-add-milestone?fragment=1'
    result=post(admin,route,{'title':'Assigned milestone','period_id':'2027-P13','status':'Not Started','owner_contact':EMAIL.upper()},'/planning/plan')
    assert result.status_code==200
    m=db.planning_records.find_one({'kind':'milestone'})
    a=create(admin,db,'action',plan_id=p['_id'],due_date='2027-03-01',status='Open',owner_contact=EMAIL)
    r=create(admin,db,'risk',plan_id=p['_id'],from_date='2026-04-01',to_date='2027-03-31',inherent_impact=2,inherent_likelihood=2,residual_impact=2,residual_likelihood=2,status='Open',owner_contact=EMAIL)
    assert db.assignment_mail.count_documents({'status':'blocked'})==6
    member, person=request_member(app,db)
    for record in [m,a,r]:
        assert db.planning_records.find_one({'_id':record['_id']})['owner_id']==''
    token=issue(admin,person['_id'])
    assert db.planning_records.find_one({'_id':p['_id']})['responsible_id']==''
    activate(member,token)
    for record in [m,a,r]:
        saved=db.planning_records.find_one({'_id':record['_id']})
        assert saved['owner_id']==str(person['_id'])
        rev=saved['revision']
        get(member,'/workspace')
        assert db.planning_records.find_one({'_id':record['_id']})['revision']==rev
    saved=db.planning_records.find_one({'_id':p['_id']})
    assert all(saved[role+'_id']==str(person['_id']) for role in ['responsible','accountable','lead'])
    assert get(member,'/planning/notifications').status_code==403
    assert b'Pending sender setup' in get(admin,'/planning/notifications').data


def test_owner_validation_navigation_and_breadcrumbs(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan')
    route='/planning/record/'+p['_id']+'/quick-add-milestone?fragment=1'
    form=get(c,route).data
    assert b'list="people-owner"' in form and b'reviewer@example.com' in form and b'Reviewer' in form
    assert post(c,route,{'title':'Bad owner','period_id':'2027-P13','owner_contact':'not-an-email'},'/planning/plan').status_code==400
    for path in ['/planning/milestone','/planning/milestone/new']:
        response=get(c,path)
        assert response.status_code==302 and response.location.endswith('/planning/plan')
    page=get(c,'/settings').data
    assert b'<a href="/workspace" data-return-link>Overview</a>' in page
    assert b'Planning workspace</a>' not in page
    assert b'aria-current="page">Settings' in page
    assert b'href="/planning/milestone"' not in page
    with pytest.raises(ValueError):
        normalise_email('user@example.com\r\nBcc: other@example.com')


def test_operator_seeding_preserves_edits_and_add_new(env):
    from hierarchy import Hierarchy
    app,db=env;c=owner(app)
    for name in ['LNER','Network Rail','Lumo','TransPennine Express','GB Railfreight','Heavy Haul Rail']:
        assert db.org_units.find_one({'kind':'organisation','name':name})
    db.org_units.update_one({'_id':'org-lumo'},{'$set':{'name':'Edited Lumo','name_key':'edited lumo','active':False}})
    count=db.org_units.count_documents({})
    Hierarchy(db)
    assert db.org_units.count_documents({})==count
    assert db.org_units.find_one({'_id':'org-lumo'})['active'] is False
    assert post(c,'/settings',{'action':'create','kind':'organisation','name':'Example operator'}).status_code==303
    assert db.org_units.find_one({'name':'Example operator'})
    assert b'Add new organisation' in get(c,'/settings?section=organisation').data


def test_overview_is_personal_and_prioritises_outstanding(env):
    app,db=env;c=owner(app)
    user=db.users.find_one({'email':'reviewer@example.com'})
    uid=str(user['_id'])
    create(c,db,'plan',title='My lead plan',lead_id=uid)
    create(c,db,'plan',title='Someone else plan')
    create(c,db,'action',title='Later task',owner_id=uid,due_date='2099-01-01',status='Open')
    create(c,db,'action',title='Urgent task',owner_id=uid,due_date='2001-01-01',status='Open')
    create(c,db,'action',title='Finished task',comment='Task completed and checked',owner_id=uid,due_date='2001-01-01',status='Closed')
    create(c,db,'action',title='Someone else task',due_date='2001-01-01',status='Open')
    data=get(c,'/planning?org_id=does-not-exist&period_id=2025-P01').data
    assert b'My lead plan' in data and b'Someone else plan' not in data
    assert b'Finished task' not in data and b'Someone else task' not in data
    assert data.index(b'Urgent task') < data.index(b'Later task')
    assert b'Overdue' in data and b'My risks' in data and b'Milestones' in data
    assert b'scope-filters' not in data and b'Weighted score' not in data
