from datetime import datetime, timezone
from scoring import OVERDUE
import pytest
from legacy_import import ImportBuilder, contact_name, period_id, unique_index
from milestone_schedule import schedule_report
from test_accounts import env, owner, get, post, activate, issue, PW


def builder(db):
    return ImportBuilder(users=[{'fpp_userlistid':'person','fpp_title':'Imported Person','fpp_email':'person@example.com'}],
        businesses=[{'fpp_businessesid':'business','fpp_name':'Network Rail'}],
        functions=[{'fpp_businessareamanagementid':'function','fpp_businessarea':'Operations'}],
        subfunctions=[{'fpp_subbusinessareamanagementid':'sub','fpp_businessarea':'function','fpp_subbusinessarea':'Delivery'}],
        forums=[],units=list(db.org_units.find()),lookups=[],live_users=[],periods=list(db.planning_periods.find()),
        batch_id='test-import',at=datetime(2026,12,8,tzinfo=timezone.utc))


def test_import_preserves_baseline_ownership_source_and_missing_links(env):
    app,db=env
    b=builder(db)
    plan={'fpp_planid':'source-plan','fpp_planreference':'P1','fpp_plantitle':'Legacy plan',
          'fpp_business':'business','fpp_businessarea':'function','fpp_subbusinessarea':'sub',
          'fpp_responsibleuser':'person','fpp_planclosed':'True','fpp_endyear':'2524','fpp_endperiod':'13',
          'fpp_description':'Full original description'}
    milestone={'fpp_milestoneid':'source-ms','fpp_milestonereference':'M1','fpp_plan':'source-plan',
               'fpp_milestone':'Output','fpp_year':'2026','fpp_period':'12','fpp_originalyear':'2025',
               'fpp_originalperiod':'11','fpp_milestonestatus':'5','fpp_milestoneowner':'person'}
    output=b.build([plan],[milestone,{**milestone,'fpp_milestoneid':'missing','fpp_plan':''}])
    p,m=output['records']
    assert p['archived'] and m['archived'] and m['status']=='Complete'
    assert m['plan_id']==p['_id'] and m['period_id']=='2027-P12' and m['original_period_id']=='2026-P11'
    assert schedule_report(m,list(db.planning_periods.find()))['periods_moved']==14
    assert schedule_report(m,list(db.planning_periods.find()))['period_change_count']==0
    assert contact_name(p,'responsible')=='Imported Person'
    assert contact_name({**p,'responsible_email':'new@example.com'},'responsible')=='new@example.com'
    assert p['responsible_id']=='' and p['responsible_email']=='person@example.com'
    assert p['legacy_source']['raw']==plan and m['legacy_source']['raw']==milestone
    assert not p['assignment_events'] and not m['assignment_events']
    assert len(output['staged'])==1 and output['staged'][0]['raw']['fpp_plan']==''
    assert any(i['field']=='end_period' for i in output['issues'])
    db.planning_records.insert_many(output['records'])
    c=owner(app)
    page=get(c,'/planning/record/'+p['_id'])
    assert page.status_code==200 and b'Output' in page.data and '2026/27'.encode() in page.data
    with pytest.raises(ValueError): unique_index([plan,plan],'fpp_planid')
    with pytest.raises(ValueError): period_id('2524','13',b.calendar)


def test_imported_pending_user_requests_and_activation_link_records_without_mail(env):
    app,db=env;c=owner(app)
    from app import PASSWORDS, now
    uid=db.users.insert_one({'name':'Imported Person','email':'person@example.com',
        'org_id':'org-network-rail','function_id':'test-fn','subfunction_id':'test-sub',
        'status':'pending','role':'member','version':1,'created':now(),'updated':now(),
        'legacy_imported':True,'password_hash':PASSWORDS.hash('unique pending password')}).inserted_id
    db.planning_records.insert_one({'_id':'imported','kind':'plan','title':'Assigned plan','archived':False,
        'responsible_id':'','responsible_email':'person@example.com','revision':1,'history':[]})
    requester=app.test_client()
    assert post(requester,'/login',{'email':'person@example.com','password':'unique pending password'}).status_code==401
    assert post(requester,'/register',{'email':'PERSON@example.com','name':'Unverified replacement',
        'org_id':'org-network-rail','function_id':'test-fn','subfunction_id':'test-sub','role':'admin'}).status_code==303
    pending=db.users.find_one({'_id':uid})
    assert pending['name']=='Imported Person' and pending['status']=='pending' and pending['role']=='member'
    assert pending['access_requested_at'] and db.users.count_documents({'email':'person@example.com'})==1
    assert db.assignment_mail.count_documents({})==0
    token=issue(c,uid)
    assert activate(requester,token).status_code==303
    linked=db.planning_records.find_one({'_id':'imported'})
    assert linked['responsible_id']==str(uid)
    assert db.assignment_mail.count_documents({})==0


def test_settings_home_and_all_sections_are_reachable(env):
    import re
    app,db=env;c=owner(app)
    home=get(c,'/settings').data.decode()
    tiles=re.findall(r'<a href="([^"]+)"[^>]*class="settings-tile"',home)
    assert len(tiles)==17
    assert '/planning/feedback-access' not in tiles
    assert '/planning/settings/people' in tiles
    assert 'Users and access' in home
    assert '/planning/settings/regions' in tiles
    assert "/security-history" in tiles
    for href in tiles:
        response=get(c,href)
        assert response.status_code==200,href
        assert b'aria-label="Settings sections"' in response.data
    assert b'Add new organisation' in get(c,'/settings?section=organisation').data
    assert b'Add new function' in get(c,'/settings?section=function').data
    assert b'Add new sub-function' in get(c,'/settings?section=subfunction').data


def test_imported_comments_do_not_invent_authors_dates_or_overdue_history(env):
    from audit_display import format_history
    from delivery import milestone_delivery
    from legacy_import import supporting_url
    from datetime import date
    app,db=env;c=owner(app)
    from test_planning import create
    p=create(c,db,'plan')
    m=create(c,db,'milestone',plan_id=p['_id'],title='Historical output',period_id='2027-P12',status='Not Started')
    at=datetime(2026,12,8,tzinfo=timezone.utc)
    note={'at':at,'by':'legacy-unknown','name':'Previous portal — author not supplied',
          'body':'Historical explanation','source_id':'original-comment','legacy_undated':True}
    event={**note,'action':'Historical comment imported','message':note['body'],
           'before':{},'after':{},'legacy_comment':True}
    db.planning_records.update_one({'_id':m['_id']},{'$push':{'comments':note,'history':event}})
    page=get(c,'/planning/record/'+m['_id']).data
    assert b'Original date not supplied' in page and b'Historical explanation' in page
    history=format_history(p,db)
    imported=next(e for e in history if e['message']=='Historical explanation')
    assert imported['at']=='Original date not supplied' and imported['actor_type']=='Imported'
    m.update(status=OVERDUE,history=[{'by':'system','at':at,'action':'Imported from previous planning system',
                                   'after':{'status':OVERDUE}}])
    explanation=milestone_delivery(m,list(db.planning_periods.find()),date(2026,12,8))['status_explanation']
    assert 'Automatic status recorded on' not in explanation
    assert supporting_url('www.example.com')=='https://www.example.com'
    assert supporting_url('javascript:alert(1)')==''
    assert supporting_url('https://example.com/file')=='https://example.com/file'
