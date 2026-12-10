from datetime import datetime, timezone

import pytest

from test_accounts import env, get, post
from test_feedback import owner
from test_feedback_workflow import configured, allocate
from test_feedback_linked_work import hidden
from test_feedback_attachments import file, PDF
from test_headcode_services import rows, PAIRS


def entry(admin,**values):
    path='/planning/feedback/new'
    token=hidden(get(admin,path),'entry_token')
    return post(admin,path,{'entry_token':token,'received_via':'Email','received_date':'2026-12-01',
        'title':'Feedback received outside the form','body':'Observed dispatch issue',**values})


def test_manual_entry_captures_source_actor_location_services_attachments_and_no_ack_email(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    response=entry(admin,response_requested='yes',name='Fixture sender',email='fixture@example.com',
        ldg_area='Scotland',location_mode='catalogue',location_id='YORK',**rows(*PAIRS),attachments=file(PDF,'evidence.pdf'))
    assert response.status_code==303,response.text
    case=db.feedback_cases.find_one({})
    assert case['manual_entry'] and case['received_via']=='Email' and case['status']=='Received'
    assert case['recorded_by']==str(person['_id']) and case['recorded_by_name']==person['name']
    assert case['received_at']==datetime(2026,12,1,tzinfo=timezone.utc)
    assert case['response_due_date']=='2026-12-08'
    assert case['ldg_area']=='Scotland' and case['location_id']=='YORK'
    assert len(case['headcode_services'])==3 and len(case['attachments'])==1
    assert 'manually' in case['history'][0]['action']
    assert not sent and not case['notifications'] and db.feedback_mail.count_documents({})==0
    assert 'Email' in get(admin,response.location).text
    aid=case['attachments'][0]['id']
    assert get(admin,response.location+'/attachments/'+aid).data==PDF
    # The recorded opt-in still applies when the owner is explicitly allocated later.
    assert allocate(admin,case,person).status_code==303
    assert len(sent)==1 and db.planning_records.find_one({'feedback_review':True})


def test_manual_anonymous_entry_is_in_normal_queue_and_idempotent(env):
    app,db=env;admin=owner(app)
    path='/planning/feedback/new';token=hidden(get(admin,path),'entry_token')
    data={'entry_token':token,'received_via':'Phone','received_date':'2026-12-01','title':'Manual phone feedback','body':'Observation'}
    first=post(admin,path,data);second=post(admin,path,data)
    assert first.status_code==second.status_code==303 and first.location==second.location
    case=db.feedback_cases.find_one({})
    assert db.feedback_cases.count_documents({})==1 and not case['name'] and not case['email'] and not case['response_requested']
    assert case['title'] in get(admin,'/planning/feedback').text
    assert 'Record feedback' in get(admin,'/planning/feedback').text


@pytest.mark.parametrize('values,expected',[
    ({'response_requested':'yes'},'Name is required'),
    ({'response_requested':'yes','name':'Sender'},'Email address is required'),
    ({'email':'invalid'},'email'),
    ({'received_date':'2099-01-01'},'future'),
    ({'received_via':'Invalid source'},'Choose how'),
    ({'title':''},'Subject is required'),
    ({'ldg_area':'Invalid region'},'valid Performance Region'),
])
def test_manual_validation_keeps_entries_and_creates_nothing(env,values,expected):
    app,db=env;admin=owner(app)
    response=entry(admin,**values)
    assert response.status_code==400 and expected.lower() in response.text.lower(),response.text
    assert 'Observed dispatch issue' in response.text
    assert db.feedback_cases.count_documents({})==0


def test_manual_requires_signed_entry_token_and_deleted_entry_requires_explicit_resubmit(env):
    app,db=env;admin=owner(app)
    path='/planning/feedback/new';token=hidden(get(admin,path),'entry_token')
    data={'received_via':'Meeting','received_date':'2026-12-01','title':'Meeting feedback','body':'Evidence'}
    for identity in ('',token+'tampered'):
        assert post(admin,path,{**data,'entry_token':identity}).status_code==400
    saved=post(admin,path,{**data,'entry_token':token})
    case=db.feedback_cases.find_one({});db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'deleted':True}})
    recovered=post(admin,path,{**data,'entry_token':token})
    assert recovered.status_code==400 and 'earlier entry was deleted' in recovered.text
    assert hidden(recovered,'entry_token')!=token and db.feedback_cases.count_documents({})==1
