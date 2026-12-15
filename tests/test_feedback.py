import re
from datetime import timedelta
from unittest.mock import Mock

import pytest
from bson import ObjectId
from test_accounts import env, owner as setup_owner, request_member, issue, activate, get, post, BASE, ADMIN
from test_planning import MEMBERSHIP
from feedback import now
from rail_locations import catalogue, LOCATION_FIELDS
from test_headcode_services import rows, PAIRS

PUBLIC = 'https://feedback.test'
LOCATION_FORMS = [
    {'location_mode':'catalogue', 'location_id':'YORK', 'location_detail':'Forged name',
     'location_latitude':'0', 'location_longitude':'0'},
    {'location_mode':'manual', 'location_detail':'Junction north of York',
     'location_latitude':'54.02', 'location_longitude':'-1.1'},
]

def owner(app):
    client = setup_owner(app)
    app.extensions['feedback'].db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':True}})
    return client



def public_get(c, path='/feedback'):
    return c.get(path, base_url=PUBLIC)


def public_post(c, path, data, form='/feedback'):
    page = public_get(c, form)
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)[1].decode()
    return c.post(path, data={**data, 'csrf_token':csrf}, base_url=PUBLIC,
                  headers={'Referer': PUBLIC+form})


def submit(app, db, **data):
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True, FEEDBACK_BASE_URL=PUBLIC)
    c = app.test_client()
    page = public_get(c)
    token = re.search(rb'name="submission" value="([^"]+)"', page.data)[1].decode()
    response = public_post(c, '/feedback', {'submission':token,'name':'Test Submitter',
        'email':'submitter@example.com','response_requested':'yes',
        'title':'Recurring late departure','body':'Fixture evidence', **data})
    assert response.status_code == 303, response.data.decode()
    return c, db.feedback_cases.find_one({'_id': token})


def assign_region(admin, db, case, area):
    response=post(admin,'/planning/feedback/'+case['_id'],
        {'revision':case['revision'],'action':'status','status':case['status'],'ldg_area':area})
    assert response.status_code==303, response.text
    return db.feedback_cases.find_one({'_id':case['_id']})


@pytest.mark.parametrize('failure',['missing-referrer','cross-origin','expired-token','lost-cookie','replaced-form'])
def test_rejected_https_submission_preserves_entries_for_explicit_retry(env,monkeypatch,failure):
    from itsdangerous import URLSafeTimedSerializer
    from itsdangerous.timed import TimestampSigner
    import time
    app,db=env
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True,FEEDBACK_BASE_URL=PUBLIC)
    client=app.test_client();page=public_get(client)
    assert page.headers['Referrer-Policy']=='same-origin'
    assert '<meta name="referrer" content="same-origin">' in page.text
    csrf=re.search(rb'name="csrf_token" value="([^"]+)"',page.data)[1].decode()
    token=re.search(rb'name="submission" value="([^"]+)"',page.data)[1].decode()
    headers={'Referer':PUBLIC+'/feedback'}
    if failure=='missing-referrer':
        headers={}
    elif failure=='cross-origin':
        headers={'Referer':'https://untrusted.example/feedback'}
    elif failure=='expired-token':
        serializer=URLSafeTimedSerializer(app.secret_key,salt='wtf-csrf-token')
        raw=serializer.loads(csrf)
        with monkeypatch.context() as clock:
            clock.setattr(TimestampSigner,'get_timestamp',lambda self:int(time.time())-15000)
            csrf=serializer.dumps(raw)
    elif failure=='lost-cookie':
        client.delete_cookie('ec_planning',domain='feedback.test')
    else:
        token='old-form-token'
    data={'csrf_token':csrf,'submission':token,'name':'Fixture user','email':'fixture@example.com',
          'response_requested':'yes','title':'Keep my title','body':'Keep my detailed feedback <script>unsafe()</script>',
          'location_mode':'manual','location_detail':'Retain this pin','location_latitude':'54.02',
          'location_longitude':'-1.1',**rows(*PAIRS)}
    failed=client.post('/feedback',data=data,base_url=PUBLIC,headers=headers)
    assert failed.status_code==400
    assert db.feedback_cases.count_documents({})==0
    assert 'Your feedback has not been submitted' in failed.text
    assert 'Keep my title' in failed.text and 'Keep my detailed feedback' in failed.text
    assert '<script>unsafe()</script>' not in failed.text
    assert 'Retain this pin' in failed.text and 'value="54.02"' in failed.text
    assert failed.text.count('value="1S11"')==2
    assert failed.text.count('value="org-crosscountry" data-toc-code="XC" selected')==2
    assert 'href="/login"' not in failed.text
    # Recovery only refreshes the form; a further, valid user submission is required.
    data.update(csrf_token=re.search(rb'name="csrf_token" value="([^"]+)"',failed.data)[1].decode(),
                submission=re.search(rb'name="submission" value="([^"]+)"',failed.data)[1].decode())
    saved=client.post('/feedback',data=data,base_url=PUBLIC,headers={'Referer':PUBLIC+'/feedback'})
    assert saved.status_code==303 and db.feedback_cases.count_documents({})==1
    assert db.feedback_cases.find_one({})['body']==data['body']
    assert client.post('/feedback',data=data,base_url=PUBLIC,headers={'Referer':PUBLIC+'/feedback'}).status_code==303
    assert db.feedback_cases.count_documents({})==1


def test_public_form_is_simplified_and_cannot_assign_internal_region(env):
    app,db=env; admin=owner(app)
    client,case=submit(app,db,organisation='Forged organisation',ldg_area='Scotland')
    page=public_get(client).text
    assert 'name="organisation"' not in page and 'name="ldg_area"' not in page
    assert 'Performance Region' not in page
    assert page.index('name="name"') < page.index('name="response_requested"') < page.index('name="email"')
    assert 'name="title"' in page and 'data-headcode-editor' in page
    assert case['ldg_area']=='' and case['organisation']==''
    case=assign_region(admin,db,case,'Scotland')
    assert case['ldg_area']=='Scotland'
    assert 'Performance Region' not in public_get(client,'/feedback/track').text
    assert 'Scotland (' in get(admin,'/planning/feedback/'+case['_id']).text


def test_feedback_region_assignment_is_validated_audited_and_revision_checked(env):
    from performance_regions import DEFAULT_REGIONS
    app,db=env; admin=owner(app)
    _,case=submit(app,db)
    regions=[{**r} for r in DEFAULT_REGIONS]
    regions[0].update(name='Southern Region',boundaries='London to boundary marker')
    db.planning_settings.update_one({'_id':'performance-regions'}, {'$set':{'values':regions}},upsert=True)
    path='/planning/feedback/'+case['_id']
    assert 'Southern Region (London to boundary marker)' in get(admin,path).text
    original_revision=case['revision']
    case=assign_region(admin,db,case,regions[0]['key'])
    event=case['history'][-1]
    assert event['before']=={'ldg_area':''} and event['after']=={'ldg_area':regions[0]['key']}
    assert 'Unassigned → Southern Region (London to boundary marker)' in event['detail']
    assert event['by']!='submitter' and case['status']=='Received'
    form={'revision':case['revision'],'action':'status','status':case['status'],'ldg_area':'Scotland'}
    assert post(admin,path,{**form,'revision':original_revision}).status_code==409
    invalid=post(admin,path,{**form,'ldg_area':'invalid-region'})
    assert invalid.status_code==400 and 'Choose a valid Performance Region' in invalid.text
    assert db.feedback_cases.find_one({'_id':case['_id']})['ldg_area']==regions[0]['key']
    case=assign_region(admin,db,case,'Scotland')
    assert case['history'][-1]['before']=={'ldg_area':regions[0]['key']}
    # Existing forms without this new field retain the region.
    assert post(admin,path,{'revision':case['revision'],'action':'status','status':'Investigating'}).status_code==303
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert case['ldg_area']=='Scotland'
    case=assign_region(admin,db,case,'')
    assert case['ldg_area']=='' and case['history'][-1]['after']=={'ldg_area':''}
    assert 'Scotland (Berwick upon Tweed and north) → Unassigned' in case['history'][-1]['detail']
    # General portal access is not enough to manage feedback regions.
    member,user=request_member(app,db);activate(member,issue(admin,user['_id']))
    assert post(member,path,{'revision':case['revision'],'action':'status','status':'Received','ldg_area':'Scotland'},form='/workspace').status_code==403
    assert db.feedback_cases.find_one({'_id':case['_id']})['ldg_area']==''


def test_public_submission_private_conversation_and_host_isolation(env, monkeypatch):
    app, db = env
    send = Mock(side_effect=AssertionError('No automatic emails'))
    monkeypatch.setattr('feedback_mail.send_reply', send)
    c, case = submit(app, db)
    assert case['status']=='Received' and case['reference']=='F0001'
    page = public_get(c,'/feedback/track')
    assert b'Fixture evidence' in page.data and page.headers['Referrer-Policy']=='same-origin'
    assert b'/planning/plan' not in page.data
    assert public_get(c,'/').location == '/feedback'
    for path in ['/login','/register','/setup','/planning/feedback','/workspace','/planning/plan']:
        assert public_get(c,path).status_code == 404
    outsider=app.test_client()
    assert b'Fixture evidence' not in public_get(outsider,'/feedback/track').data
    assert public_post(outsider,'/feedback/unlock',{'token':case['_id']+'.'+'0'*64},form='/feedback/track').status_code==400
    token=app.extensions['feedback'].token(case)
    assert public_post(outsider,'/feedback/unlock',{'token':token},form='/feedback/track').status_code==303
    assert b'Fixture evidence' in public_get(outsider,'/feedback/track').data
    assert send.call_count==0


def test_anonymous_submission_private_link_and_follow_up_work(env,monkeypatch):
    app,db=env; admin=owner(app)
    send=Mock(side_effect=AssertionError('No emails'))
    monkeypatch.setattr('feedback_mail.send_reply',send)
    client,case=submit(app,db,name='',email='',response_requested='')
    assert case['name']==case['email']=='' and case['response_requested'] is False
    assert public_get(client,'/feedback/track').status_code==200
    path='/planning/feedback/'+case['_id']
    assert 'Anonymous submitter' in get(admin,path).text
    assert 'Response not requested' in get(admin,path).text
    assert 'Anonymous submitter' in get(admin,'/planning/feedback').text
    assert 'value="Anonymous submitter"' in get(admin,path+'/create/opportunity').text
    page=get(admin,path);mid=re.search(rb'name="draft_id" value="([^"]+)"',page.data)[1].decode()
    draft=post(admin,path+'/reply',{'draft_id':mid,'body':'Reviewed in the portal.'},form=path).location
    app.config.update(MAIL_FEEDBACK_ENABLED=True,RESEND_API_KEY='fixture',MAIL_FROM='portal@example.com')
    assert 'value="email"' not in get(admin,draft).text
    assert post(admin,draft,{'mode':'email','confirm':'yes'}).status_code==409
    assert post(admin,draft,{'mode':'portal','confirm':'yes'}).status_code==303
    assert 'Reviewed in the portal.' in public_get(client,'/feedback/track').text
    assert send.call_count==0


@pytest.mark.parametrize('name,email,requested,valid',[
    ('','','',True), ('Named submitter','','',True), ('','optional@example.com','',True),
    ('','','yes',False), ('Named submitter','','yes',False), ('','reply@example.com','yes',False),
    ('Named submitter','reply@example.com','yes',True), ('','invalid-email','',False),
    ('N'*121,'','',False),
])
def test_contact_details_are_required_only_when_response_requested(env,name,email,requested,valid):
    app,db=env
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True,FEEDBACK_BASE_URL=PUBLIC)
    client=app.test_client();page=public_get(client)
    assert re.search(rb'name="name"[^>]+required',page.data) is None
    assert re.search(rb'name="email"[^>]+required',page.data) is None
    token=re.search(rb'name="submission" value="([^"]+)"',page.data)[1].decode()
    response=public_post(client,'/feedback',{'submission':token,'name':name,'email':email,
        'response_requested':requested,'title':'Optional contact details','body':'Fixture submission'})
    assert response.status_code==(303 if valid else 400)
    assert db.feedback_cases.count_documents({})==(1 if valid else 0)
    if valid:
        saved=db.feedback_cases.find_one({})
        assert saved['response_requested']==(requested=='yes')
    elif requested=='yes':
        assert 'data-response-requested aria-describedby="response-help" checked' in response.text
        assert re.search(rb'name="name"[^>]+required',response.data)
        assert re.search(rb'name="email"[^>]+required',response.data)


def test_duplicate_submission_validation_and_rate_limits(env):
    app, db=env
    c,case=submit(app,db)
    response=public_post(c,'/feedback',{'submission':case['_id'],'name':'Repeat','email':'submitter@example.com','title':'Same','body':'Retry'})
    assert response.status_code==303 and db.feedback_cases.count_documents({})==1
    assert public_post(c,'/feedback',{'submission':case['_id'],'website':'spam'}).status_code==400
    assert public_post(c,'/feedback',{'submission':'forged'}).status_code==400
    assert c.post('/feedback',base_url=PUBLIC,data={}).status_code==400
    for i in range(5):
        if i<4: submit(app,db)
    # Same address has reached five submissions in this hour (a retry did not count).
    another=app.test_client(); page=public_get(another)
    token=re.search(rb'name="submission" value="([^"]+)"',page.data)[1].decode()
    result=public_post(another,'/feedback',{'submission':token,'name':'Spam','email':'submitter@example.com','title':'Spam','body':'Spam'})
    assert result.status_code==429


def test_public_rail_catalogue_matches_portal_without_exposing_records(env):
    app,db=env; admin=owner(app)
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True, FEEDBACK_BASE_URL=PUBLIC)
    client=app.test_client()
    db.planning_records.insert_one({'_id':'private-plan','title':'York confidential investigation'})
    response=public_get(client,'/feedback/rail-locations?q=York')
    assert response.status_code==200
    assert response.json==get(admin,'/planning/rail-locations?q=York').json
    assert b'confidential' not in response.data
    assert response.headers['Referrer-Policy']=='same-origin'
    assert public_get(client,'/planning/rail-locations?q=York').status_code==404
    page=public_get(client).text
    assert 'data-search-url="/feedback/rail-locations"' in page
    assert 'London North Eastern Railway (LNER)' in page
    assert 'data-headcode-editor' in page and 'rail_maps.js' in page
    app.config['FEEDBACK_PUBLIC_ENABLED']=False
    assert public_get(client,'/feedback/rail-locations?q=York').status_code==404


@pytest.mark.parametrize('location', LOCATION_FORMS, ids=['catalogue', 'manual-pin'])
def test_feedback_uses_trusted_location_and_mixed_operator_pairs(env,location):
    app,db=env; admin=owner(app)
    client,case=submit(app,db,**location,ldg_area='Scotland',
                       **rows(('1s11','org-lner'),*PAIRS))
    case=assign_region(admin,db,case,'Scotland')
    assert [(r['headcode'],r['operator_id']) for r in case['headcode_services']]==PAIRS
    assert case['headcode_operator_id']==''
    assert case['headcodes']==['1S11','1V50']
    if location['location_mode']=='catalogue':
        assert case['location_detail']=='York'
        assert case['location_latitude']==catalogue()['YORK']['lat']
        assert case['location_longitude']==catalogue()['YORK']['lon']
    else:
        assert case['location_latitude']==54.02 and case['location_longitude']==-1.1
    for response in [public_get(client,'/feedback/track'),get(admin,'/planning/feedback/'+case['_id'])]:
        assert case['location_detail'] in response.text
        assert '1S11 · ' in response.text and '1V50 · ' in response.text
        assert 'title="London North Eastern Railway (LNER)"' in response.text
        assert 'title="CrossCountry"' in response.text
    assert 'Scotland (' in get(admin,'/planning/feedback/'+case['_id']).text
    assert 'Scotland (' not in public_get(client,'/feedback/track').text


@pytest.mark.parametrize('invalid',[
    {'location_mode':'catalogue','location_id':'nonexistent'},
    {'location_mode':'manual','location_detail':'York','location_latitude':'NaN','location_longitude':'-1'},
    {'location_mode':'manual','location_detail':'York','location_latitude':'48','location_longitude':'-1'},
    rows(('BAD','org-lner')),
    rows(('1S11','unknown-operator')),
    rows(*[('1S11','org-lner')]*31),
])
def test_invalid_feedback_geography_rejects_without_losing_other_fields(env,invalid):
    app,db=env
    app.config.update(FEEDBACK_PUBLIC_ENABLED=True,FEEDBACK_BASE_URL=PUBLIC)
    client=app.test_client(); page=public_get(client)
    token=re.search(rb'name="submission" value="([^"]+)"',page.data)[1].decode()
    response=public_post(client,'/feedback',{'submission':token,'name':'Test Submitter',
        'email':'submitter@example.com','title':'Keep this title','body':'Keep this feedback',
        **rows(*PAIRS), **invalid})
    assert response.status_code==400
    assert db.feedback_cases.count_documents({})==0
    assert 'Keep this title' in response.text and 'Keep this feedback' in response.text
    if 'service_headcode' not in invalid:
        assert response.text.count('value="1S11"')==2
        assert response.text.count('value="org-crosscountry" data-toc-code="XC" selected')==2


def test_earlier_feedback_locations_remain_visible_and_convertible(env):
    app,db=env; admin=owner(app)
    client,case=submit(app,db,location='Earlier free-text location')
    assert case['location_detail']=='Earlier free-text location'
    assert case['location_mode']=='manual' and case['location_latitude'] is None
    # Cases saved before structured locations existed need no destructive migration.
    db.feedback_cases.update_one({'_id':case['_id']}, {'$set':{'location':'Earlier free-text location'},
        '$unset':{key:'' for key in LOCATION_FIELDS}})
    assert 'Earlier free-text location' in public_get(client,'/feedback/track').text
    path='/planning/feedback/'+case['_id']+'/create/action'
    page=get(admin,path)
    assert 'Earlier free-text location' in page.text
    assert 'name="location_mode"' not in page.text
    assert post(admin,path,{'source_revision':case['revision'], 'title':case['title'], 'description':case['body'],
        'status':'Open','due_date':'2027-01-10','owner_contact':ADMIN,**MEMBERSHIP}).status_code==303
    record=db.planning_records.find_one({'source_feedback_id':case['_id']})
    assert record['location_detail']=='Earlier free-text location' and record['location_mode']=='manual'
    assert 'Map pin recorded' not in get(admin,'/planning/feedback/'+case['_id']).text


def test_permission_grants_immediate_revocation_and_direct_routes(env):
    app,db=env; admin=owner(app)
    _,case=submit(app,db)
    member,user=request_member(app,db); activate(member,issue(admin,user['_id']))
    paths=['/planning/feedback','/planning/feedback/'+case['_id'], '/planning/feedback/'+case['_id']+'/create/action']
    for path in paths: assert get(member,path).status_code==403
    assert b'href="/planning/feedback"' not in get(member,'/workspace').data
    assert post(admin,'/planning/feedback-access',{'id':str(user['_id']),'enabled':'yes'}).status_code==303
    for path in paths: assert get(member,path).status_code==200
    assert b'href="/planning/feedback"' in get(member,'/workspace').data
    assert get(member,'/planning/feedback-access').status_code==403
    assert post(admin,'/planning/feedback-access',{'id':str(user['_id']),'enabled':'no'}).status_code==303
    assert get(member,paths[1]).status_code==403
    # Being an administrator alone does not grant feedback access.
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'admin'}})
    assert get(member,paths[0]).status_code==403
    assert db.security_events.count_documents({'action':'Performance feedback approval changed'})==2


def test_owner_needs_explicit_performance_feedback_approval(env):
    app, db = env
    admin = setup_owner(app)
    assert get(admin, '/planning/feedback').status_code == 403
    uid = str(db.users.find_one({'owner': True})['_id'])
    assert get(admin, '/planning/feedback-access').status_code == 200
    assert post(admin, '/planning/feedback-access', {'id':uid, 'enabled':'yes'}).status_code == 303
    assert get(admin, '/planning/feedback').status_code == 200
    assert post(admin, '/planning/feedback-access', {'id':uid, 'enabled':'no'}).status_code == 303
    assert get(admin, '/planning/feedback').status_code == 403


def test_status_notes_private_link_revocation_and_new_details(env):
    app,db=env; admin=owner(app); submitter,case=submit(app,db)
    path='/planning/feedback/'+case['_id']
    data={'revision':case['revision'],'action':'status','status':'Reviewed','note':''}
    started=post(admin,path,data)
    assert started.status_code==303 and '/investigate' in started.location
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert case['status']=='Received'
    data['revision']=case['revision']
    assert post(admin,path,{**data,'note':'Private review outcome','assigned_to':'invalid'}).status_code==400
    assert post(admin,path,{**data,'note':'Private review outcome'}).status_code==303
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert post(admin,path,{'revision':case['revision'],'action':'note','body':'CONFIDENTIAL STAFF NOTE'}).status_code==303
    page=public_get(submitter,'/feedback/track')
    assert b'CONFIDENTIAL' not in page.data and b'Private review outcome' not in page.data
    mid=re.search(rb'name="message_id" value="([^"]+)"',page.data)[1].decode()
    for _ in range(2):
        assert public_post(submitter,'/feedback/track',{'message_id':mid,'body':'New evidence'},form='/feedback/track').status_code==303
    assert db.feedback_messages.count_documents({'kind':'submitter'})==1
    latest=db.feedback_cases.find_one({'_id':case['_id']})
    assert latest['new_details'] and latest['revision']==case['revision']+2
    assert post(admin,path,{'revision':case['revision'],'action':'status','status':'Investigating'}).status_code==409
    oldtoken=app.extensions['feedback'].token(latest)
    assert post(admin,path,{'revision':latest['revision'],'action':'rotate'}).status_code==303
    assert b'Fixture evidence' not in public_get(submitter,'/feedback/track').data
    assert public_post(submitter,'/feedback/unlock',{'token':oldtoken},form='/feedback/track').status_code==400


@pytest.mark.parametrize('kind',['action','risk','opportunity'])
@pytest.mark.parametrize('location', LOCATION_FORMS, ids=['catalogue', 'manual-pin'])
def test_conversions_validate_preserve_links_and_do_not_duplicate_or_email(env,kind,location,monkeypatch):
    app,db=env; admin=owner(app)
    _,case=submit(app,db,**location,ldg_area='Scotland',**rows(*PAIRS))
    case=assign_region(admin,db,case,'Scotland')
    monkeypatch.setattr(app.extensions['assignments'],'send',Mock(side_effect=AssertionError('No assignment emails')))
    path='/planning/feedback/'+case['_id']+'/create/'+kind
    form=get(admin,path).text
    if kind=='action':
        assert 'name="location_mode"' not in form and 'name="service_headcode"' not in form
    else:
        assert f'name="location_mode" value="{case["location_mode"]}"' in form
        assert f'value="{case["location_detail"]}"' in form
        assert form.count('value="1S11"')==2
        assert form.count('value="org-crosscountry" data-toc-code="XC" selected')==2
    data={**MEMBERSHIP,'source_revision':case['revision'],'title':case['title'],'description':case['body'],'status':'Open',
          **{key:case[key] for key in LOCATION_FIELDS}, **rows(*PAIRS), 'ldg_area':case['ldg_area']}
    if kind=='action':
        # The simplified action form carries source geography on the server, without visible inputs.
        for key in (*LOCATION_FIELDS, 'headcode_rows_present', 'service_headcode', 'service_operator_id', 'ldg_area'):
            data.pop(key, None)
        data.update(due_date='2027-01-10')
        assert post(admin,path,data).status_code==400
        data['owner_contact']='reviewer@example.com'
    elif kind=='risk':
        data.update(from_date='2026-12-10',to_date='2027-03-31',inherent_impact=4,inherent_likelihood=4,residual_impact=2,residual_likelihood=2)
    else:
        data.update(problem=case['body'],raised_by=case['name'],date_raised='2026-12-10',wsm_area='Recovery',source_organisation='Network Rail',effort_score=3,
                    right_time_impact='High',t3_impact='High',cancellations_impact='Medium',customer_impact='Low',reputation_impact='Low')
    response=post(admin,path,data)
    assert response.status_code==303,response.data.decode()
    record=db.planning_records.find_one({'source_feedback_id':case['_id']})
    assert record['source_feedback_reference']==case['reference']
    assert record['history'][0]['action']=='Created from feedback'
    for key in (*LOCATION_FIELDS, 'ldg_area', 'headcode_services'):
        assert record[key]==case[key], key
        assert record['history'][0]['after'][key]==case[key], key
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert case['status']=='Investigating' and case['linked_ids']==[record['_id']]
    assert get(admin,'/planning/record/'+record['_id']).status_code==200
    # Repeated conversion submission repairs any missing backlink without a duplicate.
    result=post(admin,path,data,form='/planning/feedback/'+case['_id'])
    assert result.status_code==303 and db.planning_records.count_documents({'source_feedback_id':case['_id']})==1
    if kind=='action':
        db.planning_records.update_one({'_id':record['_id']},{'$set':{'status':'Closed'}})
        assert b'Complete' in get(admin,'/planning/feedback/'+case['_id']).data
        assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Investigating'


def test_replies_require_explicit_confirmation_use_saved_recipient_and_are_idempotent(env,monkeypatch):
    app,db=env; admin=owner(app); submitter,case=submit(app,db)
    app.config.update(MAIL_FEEDBACK_ENABLED=True,RESEND_API_KEY='fixture',MAIL_FROM='portal@example.com')
    sender=Mock(return_value={'status':'accepted','provider_id':'fixture-message'})
    monkeypatch.setattr('feedback_mail.send_reply',sender)
    path='/planning/feedback/'+case['_id']
    page=get(admin,path); mid=re.search(rb'name="draft_id" value="([^"]+)"',page.data)[1].decode()
    response=post(admin,path+'/reply',{'draft_id':mid,'body':'Please provide the departure time.'},form=path)
    assert response.status_code==303 and sender.call_count==0
    draft_path=response.location
    assert b'Please provide' not in public_get(submitter,'/feedback/track').data
    assert post(admin,draft_path,{'mode':'email'}).status_code==400
    assert post(admin,draft_path,{'mode':'email','confirm':'yes','email':'attacker@example.com'}).status_code==303
    # A repeated click cannot send the same response again.
    assert post(admin,draft_path,{'mode':'email','confirm':'yes'}).status_code==303
    assert sender.call_count==1 and sender.call_args.args[1]['email']=='submitter@example.com'
    assert b'Please provide' in public_get(submitter,'/feedback/track').data
    assert db.feedback_messages.find_one({'kind':'reply'})['delivery']=='accepted'


def test_disabled_email_and_ambiguous_provider_result(env,monkeypatch):
    app,db=env; admin=owner(app); _,case=submit(app,db)
    path='/planning/feedback/'+case['_id']
    for mode in ['portal','email']:
        page=get(admin,path); mid=re.search(rb'name="draft_id" value="([^"]+)"',page.data)[1].decode()
        draft=post(admin,path+'/reply',{'draft_id':mid,'body':'Reviewed.'},form=path).location
        if mode=='email':
            assert post(admin,draft,{'mode':mode,'confirm':'yes'}).status_code==409
            app.config.update(MAIL_FEEDBACK_ENABLED=True,RESEND_API_KEY='fixture',MAIL_FROM='portal@example.com')
            sender=Mock(return_value={'status':'unconfirmed'})
            monkeypatch.setattr('feedback_mail.send_reply',sender)
        assert post(admin,draft,{'mode':mode,'confirm':'yes'}).status_code==303
        assert post(admin,draft,{'mode':mode,'confirm':'yes'}).status_code==303
    assert sender.call_count==1
    assert db.feedback_messages.count_documents({'delivery':'unconfirmed'})==1
