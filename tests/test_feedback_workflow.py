import json
import re
from datetime import datetime, timezone
from unittest.mock import Mock

import pytest
from bson import ObjectId
from pymongo.errors import PyMongoError

from test_accounts import env, get, post, BASE
from test_account_mail import ProviderResponse
from test_feedback import owner, submit, public_get, public_post, PUBLIC
from test_headcode_services import rows, PAIRS
from test_planning import MEMBERSHIP
from feedback import response_due


def configured(app, db, monkeypatch, outcome='accepted'):
    admin=owner(app)
    db.users.update_one({'owner':True},{'$set':MEMBERSHIP})
    app.config.update(MAIL_FEEDBACK_ENABLED=True, RESEND_API_KEY='fixture-mail-key',
                      MAIL_FROM='Performance feedback <portal@example.com>')
    requests=[]
    def provider(request, timeout):
        assert timeout==5
        requests.append(request)
        if outcome=='unconfirmed': raise TimeoutError('private provider diagnostics')
        return ProviderResponse()
    monkeypatch.setattr('feedback_mail.urlopen',provider)
    monkeypatch.setattr(app.extensions['assignments'],'send',Mock(side_effect=AssertionError('No unrelated assignment emails')))
    return admin, db.users.find_one({'owner':True}), requests


def allocate(admin, case, person, **extra):
    return post(admin,'/planning/feedback/'+case['_id'],
        {'revision':case['revision'],'action':'status','status':case['status'],
         'assigned_to':str(person['_id']) if person else '', **extra})


def test_acknowledgement_is_opt_in_has_original_seven_day_target_and_is_idempotent(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    fixed=datetime(2026,12,10,9,tzinfo=timezone.utc)
    monkeypatch.setattr('feedback.now',lambda:fixed)
    client,case=submit(app,db)
    assert case['response_due_date']=='2026-12-17'
    assert len(sent)==1
    body=json.loads(sent[0].data)
    assert body['to']==['submitter@example.com']
    assert 'seven calendar days' in body['text'] and '17 December 2026' in body['text']
    assert case['reference'] in body['subject']
    assert sent[0].get_header('Idempotency-key')=='ec-feedback/'+case['_id']+'-acknowledgement'
    assert case['body'] not in body['text']
    assert db.feedback_mail.find_one({})['status']=='accepted'
    # No second email on form retries or staff page refreshes.
    assert public_post(client,'/feedback',{'submission':case['_id'],'title':'Repeat','body':'Repeat',
        'name':'Changed','email':'attacker@example.com','response_requested':'yes'}).status_code==303
    get(admin,'/planning/feedback/'+case['_id'])
    assert len(sent)==1
    assert 'Private conversation link' not in get(admin,'/planning/feedback/'+case['_id']).text
    assert 'Your private link' not in public_get(client,'/feedback/track').text
    assert 'private_link' not in str(db.feedback_mail.find_one({}))
    assert app.config['RESEND_API_KEY'] not in str(db.feedback_cases.find_one({}))
    # The email link still supports secure follow-up, without a raw-link panel.
    token=re.search(r'/feedback/track#([a-f0-9]+\.[a-f0-9]+)',body['text'])[1]
    outsider=app.test_client()
    assert public_post(outsider,'/feedback/unlock',{'token':token},form='/feedback/track').status_code==303
    assert case['body'] in public_get(outsider,'/feedback/track').text


def test_seven_days_uses_london_submission_date():
    assert response_due({'created':datetime(2026,7,1,23,30,tzinfo=timezone.utc)})=='2026-07-09'


@pytest.mark.parametrize('email',['','provided@example.com'])
def test_no_opt_in_means_no_emails_but_still_creates_review_action(env,monkeypatch,email):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,name='',email=email,response_requested='')
    assert allocate(admin,case,person).status_code==303
    assert len(sent)==0 and db.feedback_mail.count_documents({})==0
    action=db.planning_records.find_one({'feedback_review':True})
    assert action['status']=='Open' and action['owner_id']==str(person['_id'])


def test_allocation_creates_one_linked_action_email_and_explicit_completion(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,body='CONFIDENTIAL ORIGINAL DETAILS',location_mode='catalogue',location_id='YORK',**rows(*PAIRS))
    response=allocate(admin,case,person,ldg_area='Scotland',email='attacker@example.com')
    assert response.status_code==303,response.text
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    action=db.planning_records.find_one({'feedback_review':True})
    assert action['source_feedback_id']==case['_id'] and action['reference'].startswith('A')
    assert action['due_date']==case['response_due_date'] and action['status']=='Open'
    forum=db.planning_lookups.find_one({'_id':action['forum_id']})
    assert forum['name']=='Feedback' and forum['kind']=='forum' and forum['active']
    assert action['owner_id']==str(person['_id']) and action['owner_email']==person['email']
    assert action['ldg_area']=='Scotland' and action['location_id']=='YORK'
    assert action['headcode_services']==case['headcode_services']
    assert case['body'] not in action['description'] and case['email'] not in str(action)
    assert saved['status']=='Investigating' and action['_id'] in saved['linked_ids']
    assert 'pending_review_assignment' not in saved
    assert len(sent)==2 and all(json.loads(r.data)['to']==['submitter@example.com'] for r in sent)
    assert person['name'] in json.loads(sent[-1].data)['text']
    assert allocate(admin,case,person).status_code==409
    assert allocate(admin,saved,person).status_code==303
    assert db.planning_records.count_documents({'feedback_review':True})==1 and len(sent)==2
    assert action['reference'] in get(admin,'/planning/action').text
    filtered=get(admin,'/planning/action?forum_id='+forum['_id']).text
    assert action['reference'] in filtered and 'Feedback' in filtered
    assert get(admin,'/planning/record/'+action['_id']).status_code==200
    assert 'Complete review action' in get(admin,'/planning/feedback/'+case['_id']).text
    path='/planning/record/'+action['_id']+'/close'
    assert post(admin,path,{'revision':action['revision'],'comment':''}).status_code==400
    assert post(admin,path,{'revision':action['revision'],'comment':'Review completed and response recorded.'}).status_code==303
    assert db.planning_records.find_one({'_id':action['_id']})['status']=='Closed'
    assert 'Complete review action' not in get(admin,'/planning/feedback/'+case['_id']).text
    assert len(sent)==2


def test_reassignment_transfers_open_action_without_resetting_deadline_or_reopening_closed_work(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    assert allocate(admin,case,person).status_code==303
    action=db.planning_records.find_one({'feedback_review':True})
    second={'_id':ObjectId(),'name':'Second reviewer','email':'second@example.com','status':'active','role':'member',
            'performance_feedback_approval':True,**MEMBERSHIP}
    db.users.insert_one(second)
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert allocate(admin,case,second).status_code==303
    changed=db.planning_records.find_one({'_id':action['_id']})
    assert changed['owner_id']==str(second['_id']) and changed['due_date']==action['due_date']
    assert changed['revision']==2 and db.planning_records.count_documents({'feedback_review':True})==1
    assert changed['history'][-1]['before']['owner_id']==str(person['_id'])
    assert len(sent)==3
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert allocate(admin,case,None).status_code==303
    unassigned=db.planning_records.find_one({'_id':action['_id']})
    assert unassigned['owner_id']==unassigned['owner_email']=='' and unassigned['status']=='Open'
    assert len(sent)==3
    path='/planning/record/'+action['_id']+'/close'
    assert post(admin,path,{'revision':unassigned['revision'],'comment':'Review complete.'}).status_code==303
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert allocate(admin,case,person).status_code==303
    assert db.planning_records.find_one({'_id':action['_id']})['status']=='Closed'
    assert db.planning_records.count_documents({'feedback_review':True})==1


def test_interrupted_allocation_repairs_from_saved_intent_without_duplicate_actions_or_email(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    service=app.extensions['feedback'];original=service.sync_review_action
    with monkeypatch.context() as interrupted:
        interrupted.setattr(service,'sync_review_action',Mock(side_effect=PyMongoError('Local injected interruption')))
        assert allocate(admin,case,person).status_code==503
    pending=db.feedback_cases.find_one({'_id':case['_id']})
    assert pending['assigned_to']==str(person['_id']) and pending['pending_review_assignment']
    assert db.planning_records.count_documents({'feedback_review':True})==0 and len(sent)==1
    assert get(admin,'/planning/feedback/'+case['_id']).status_code==200
    assert db.planning_records.count_documents({'feedback_review':True})==1 and len(sent)==2
    assert 'pending_review_assignment' not in db.feedback_cases.find_one({'_id':case['_id']})
    assert get(admin,'/planning/feedback/'+case['_id']).status_code==200
    assert len(sent)==2


def test_unconfirmed_acknowledgement_is_visible_and_not_retried(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch,outcome='unconfirmed')
    client,case=submit(app,db)
    assert db.feedback_cases.count_documents({})==1 and db.feedback_mail.find_one({})['status']=='unconfirmed'
    assert 'could not be confirmed' in public_get(client,'/feedback/track').text
    assert 'Outcome not confirmed' in get(admin,'/planning/feedback/'+case['_id']).text
    get(admin,'/planning/feedback/'+case['_id'])
    assert len(sent)==1
    assert 'private provider diagnostics' not in str(db.feedback_mail.find_one({}))


def test_enabling_mail_does_not_send_historical_acknowledgements(env,monkeypatch):
    app,db=env;admin=owner(app)
    _,case=submit(app,db)
    assert db.feedback_mail.find_one({})['status']=='disabled'
    app.config.update(MAIL_FEEDBACK_ENABLED=True,RESEND_API_KEY='fixture',MAIL_FROM='portal@example.com')
    sender=Mock(side_effect=AssertionError('No historical mail'))
    monkeypatch.setattr('feedback_mail.urlopen',sender)
    assert get(admin,'/planning/feedback/'+case['_id']).status_code==200
    # Feedback received before notifications existed also receives no batch email.
    db.feedback_cases.update_one({'_id':case['_id']},{'$unset':{'notifications':''}})
    assert get(admin,'/planning/feedback/'+case['_id']).status_code==200
    assert sender.call_count==0


def test_invalid_or_incomplete_owner_cannot_commit_allocation_or_send_email(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    outsider={'_id':ObjectId(),'name':'No feedback access','email':'no-access@example.com','status':'active','role':'member',**MEMBERSHIP}
    db.users.insert_one(outsider)
    assert allocate(admin,case,outsider).status_code==400
    db.users.update_one({'_id':person['_id']},{'$unset':{'function_id':'','subfunction_id':''}})
    assert allocate(admin,case,person).status_code==400
    assert db.feedback_cases.find_one({'_id':case['_id']})['assigned_to']==''
    assert db.planning_records.count_documents({'feedback_review':True})==0 and len(sent)==1


def test_response_email_contains_response_and_escapes_html(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    path='/planning/feedback/'+case['_id']
    page=get(admin,path);mid=re.search(rb'name="draft_id" value="([^"]+)"',page.data)[1].decode()
    draft=post(admin,path+'/reply',{'draft_id':mid,'body':'Reviewed <script>example</script> & resolved.'},form=path).location
    assert len(sent)==1
    assert post(admin,draft,{'mode':'email','confirm':'yes'}).status_code==303
    body=json.loads(sent[-1].data)
    assert 'Reviewed <script>example</script> & resolved.' in body['text']
    assert '<script>' not in body['html'] and '&lt;script&gt;' in body['html']
    assert post(admin,draft,{'mode':'email','confirm':'yes'}).status_code==303
    assert len(sent)==2


def test_delete_requires_confirmation_and_permission_preserves_linked_work_and_revokes_access(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    client,case=submit(app,db,body='Private feedback which should no longer be displayed')
    service=app.extensions['feedback'];private_token=service.token(case)
    assert allocate(admin,case,person).status_code==303
    action=db.planning_records.find_one({'feedback_review':True})
    path='/planning/feedback/'+case['_id'];delete_path=path+'/delete'
    case=db.feedback_cases.find_one({'_id':case['_id']})
    page=get(admin,delete_path)
    assert page.status_code==200 and b'Linked work will be kept' in page.data
    assert not db.feedback_cases.find_one({'_id':case['_id']}).get('deleted')
    assert post(admin,delete_path,{'revision':case['revision']}).status_code==400
    assert post(admin,delete_path,{'revision':case['revision']-1,'confirm':'yes'}).status_code==409
    assert admin.post(delete_path,data={'revision':case['revision'],'confirm':'yes'},base_url=BASE,
        headers={'Referer':BASE+delete_path}).status_code==400
    csrf=re.search(rb'name="csrf_token" value="([^"]+)"',page.data)[1].decode()
    db.users.update_one({'_id':person['_id']},{'$set':{'performance_feedback_approval':False}})
    assert get(admin,delete_path).status_code==403
    assert admin.post(delete_path,data={'csrf_token':csrf,'revision':case['revision'],'confirm':'yes'},
        base_url=BASE,headers={'Referer':BASE+delete_path}).status_code==403
    db.users.update_one({'_id':person['_id']},{'$set':{'performance_feedback_approval':True}})
    assert post(admin,delete_path,{'revision':case['revision'],'confirm':'yes'}).status_code==303
    deleted=db.feedback_cases.find_one({'_id':case['_id']})
    assert deleted['deleted'] and deleted['deleted_by']==str(person['_id'])
    assert deleted['history'][-1]['action']=='Feedback deleted'
    assert db.planning_records.find_one({'_id':action['_id']})==action
    assert len(sent)==2
    inbox=get(admin,'/planning/feedback')
    assert case['reference'] not in inbox.text and 'No feedback matches' in inbox.text
    tombstone=get(admin,path)
    assert 'This feedback was deleted' in tombstone.text and case['body'] not in tombstone.text
    assert action['reference'] in tombstone.text and 'Review response' not in tombstone.text
    assert get(admin,delete_path).status_code==404
    assert public_post(app.test_client(),'/feedback/unlock',{'token':private_token},form='/feedback/track').status_code==400
    assert case['body'] not in public_get(client,'/feedback/track').text
    assert public_post(client,'/feedback/track',{'body':'Old session','message_id':'a'*32},form='/feedback/track').status_code==200
    assert db.feedback_messages.count_documents({'kind':'submitter'})==0
    # Even a valid portal session cannot reply or convert a removed case.
    assert post(admin,path+'/reply',{'draft_id':'a'*32,'body':'Must not send'},form='/planning/feedback').status_code==404
    assert get(admin,path+'/create/action').status_code==404


def test_delete_cancels_interrupted_allocation_without_sending_or_creating_work(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    service=app.extensions['feedback']
    with monkeypatch.context() as interrupted:
        interrupted.setattr(service,'sync_review_action',Mock(side_effect=PyMongoError('Injected failure')))
        assert allocate(admin,case,person).status_code==503
    latest=db.feedback_cases.find_one({'_id':case['_id']})
    path='/planning/feedback/'+case['_id']
    assert post(admin,path+'/delete',{'revision':latest['revision'],'confirm':'yes'}).status_code==303
    assert 'pending_review_assignment' not in db.feedback_cases.find_one({'_id':case['_id']})
    get(admin,path)
    assert len(sent)==1 and db.planning_records.count_documents({'feedback_review':True})==0


@pytest.mark.parametrize('legacy',[False,True])
def test_acknowledgement_retry_is_confirmed_idempotent_and_uses_working_mail_headers(env,monkeypatch,legacy):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch,outcome='unconfirmed')
    _,case=submit(app,db)
    assert sent[0].get_header('User-agent')=='East-Coast-Planning/1.0'
    if legacy: db.feedback_mail.update_one({}, {'$unset':{'attempt_count':''}})
    delivery=db.feedback_mail.find_one({})
    assert delivery['failure_reason']=='timeout'
    path='/planning/feedback/'+case['_id'];retry=path+'/retry-acknowledgement'
    assert 'Retry acknowledgement' in get(admin,path).text
    assert case['email'] in get(admin,retry).text
    assert len(sent)==1  # Visiting the retry confirmation sends nothing.
    assert post(admin,retry,{'attempt_count':delivery.get('attempt_count',1)}).status_code==400
    assert post(admin,retry,{'attempt_count':999,'confirm':'yes'}).status_code==409
    def provider(request,timeout):
        sent.append(request);return ProviderResponse()
    monkeypatch.setattr('feedback_mail.urlopen',provider)
    assert post(admin,retry,{'attempt_count':delivery.get('attempt_count',1),'confirm':'yes','email':'attacker@example.com'}).status_code==303
    assert len(sent)==2 and json.loads(sent[-1].data)==json.loads(sent[0].data)
    assert sent[-1].get_header('Idempotency-key')==sent[0].get_header('Idempotency-key')
    saved=db.feedback_mail.find_one({})
    assert saved['status']=='accepted' and saved['attempt_count']==2 and not saved['failure_reason']
    assert db.feedback_cases.find_one({'_id':case['_id']})['history'][-1]['action']=='Acknowledgement retry requested'
    assert post(admin,retry,{'attempt_count':1,'confirm':'yes'},form=path).status_code==303 and len(sent)==2
    # Revoked approval and a removed case cannot be used to retry.
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':False}})
    assert get(admin,retry).status_code==403
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':True}})
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'deleted':True}})
    assert get(admin,retry).status_code==404


def test_acknowledgement_records_safe_http_diagnostics_without_provider_body(env,monkeypatch):
    import io
    from urllib.error import HTTPError
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    def rejected(request,timeout):
        raise HTTPError(request.full_url,403,'private diagnostic',None,io.BytesIO(b'private provider response'))
    monkeypatch.setattr('feedback_mail.urlopen',rejected)
    _,case=submit(app,db)
    record=db.feedback_mail.find_one({})
    assert record['http_status']==403 and record['status']=='unconfirmed' and record['failure_reason']=='http_error'
    assert 'private diagnostic' not in str(record) and 'private provider response' not in str(record)
    assert 'HTTP 403' in get(admin,'/planning/feedback/'+case['_id']).text
