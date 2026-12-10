import base64
import json
import re
from datetime import datetime, timezone

import pytest
from bson import ObjectId

from app import create_app
from test_accounts import env, get, post
from test_feedback import owner, submit, public_get
from test_feedback_workflow import configured, allocate
from test_feedback_attachments import file, PDF
from test_planning import MEMBERSHIP
from feedback_review import CATEGORIES


def prepare_investigation(admin,db,case,**values):
    case=db.feedback_cases.find_one({'_id':case['_id']})
    path='/planning/feedback/'+case['_id']+'/investigate'
    page=get(admin,path)
    identity=re.search(rb'name="review_id" value="([^"]+)"',page.data)[1].decode()
    data={'review_id':identity,'revision':case['revision'],'category':'Op1','outcome':'none',
          'note':'Reviewed the evidence and agreed the outcome.','next_status':'Reviewed',
          'disposition':'open','complete_review':'yes',**values}
    return post(admin,path,data)


def finish_investigation(admin,db,case,**values):
    prepared=prepare_investigation(admin,db,case,**values)
    assert prepared.status_code==303,prepared.text
    current=db.feedback_cases.find_one({'_id':case['_id']})
    result=post(admin,prepared.location,{'revision':current['revision'],'confirm':'yes','mode':'portal'})
    assert result.status_code==303,result.text
    return result


def test_investigating_and_awaiting_information_save_without_review_questions(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='')
    path='/planning/feedback/'+case['_id']
    allocation=allocate(admin,case,person)
    assert allocation.status_code==303 and allocation.location==path
    case=db.feedback_cases.find_one({'_id':case['_id']})
    assert case['status']=='Investigating'
    for status in ('Awaiting further information','Investigating'):
        current=db.feedback_cases.find_one({'_id':case['_id']})
        response=allocate(admin,current,person,status=status)
        assert response.status_code==303 and response.location==path
        saved=db.feedback_cases.find_one({'_id':case['_id']})
        assert saved['status']==status and not saved.get('feedback_category')
        assert not saved.get('review_outcome') and not saved.get('reviewed_at')
        assert 'name="category"' not in get(admin,response.location).text
    assert db.planning_records.find_one({'feedback_review':True})['status']=='Open'
    assert sent==[]
    assert db.feedback_reviews.count_documents({})==0


def test_selecting_reviewed_opens_required_questions_before_status_changes(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='')
    allocate(admin,case,person)
    current=db.feedback_cases.find_one({'_id':case['_id']})
    response=allocate(admin,current,person,status='Reviewed')
    assert response.status_code==303 and '/investigate' in response.location
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Investigating'
    form=get(admin,response.location).text
    assert 'What type of feedback is it?' in form and 'Review outcome' in form
    assert '<select name="next_status"' not in form
    invalid=prepare_investigation(admin,db,case,category='')
    assert invalid.status_code==400 and 'Choose the feedback type' in invalid.text
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Investigating'
    finish_investigation(admin,db,case,category='C1')
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Reviewed' and saved['feedback_category']=='C1'
    assert not sent


def test_mark_reviewed_completes_review_action_with_comment_and_keeps_case_open(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='')
    allocate(admin,case,person)
    finish_investigation(admin,db,case)
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Reviewed' and saved['reviewed_at']
    action=db.planning_records.find_one({'feedback_review':True})
    assert action['status']=='Closed'
    assert action['closure_comment']==saved['investigation_findings']
    assert action['comments'][-1]['body']==saved['investigation_findings']
    assert 'through feedback review' in action['history'][-1]['action']
    assert not sent


def test_closure_response_only_for_opt_in_and_requires_explicit_confirmation(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    client,case=submit(app,db)
    allocate(admin,case,person)
    result=prepare_investigation(admin,db,case,disposition='close',response='')
    assert result.status_code==400 and 'Write a response to the submitter' in result.text
    result=prepare_investigation(admin,db,case,disposition='close',response='We have reviewed the dispatch arrangements.',
                                 attachments=file(PDF,'review-outcome.pdf'))
    assert result.status_code==303 and len(sent)==2
    preview=get(admin,result.location)
    assert 'review-outcome.pdf' in preview.text and case['email'] in preview.text
    draft=db.feedback_reviews.find_one({'response':{'$ne':''}})
    attachment=draft['attachments'][0]
    # Draft response attachments remain private until publication.
    assert public_get(client,'/feedback/attachments/'+attachment['id']).status_code==404
    assert get(admin,'/planning/feedback/'+case['_id']+'/attachments/'+attachment['id']).status_code==200
    current=db.feedback_cases.find_one({'_id':case['_id']})
    assert post(admin,result.location,{'revision':current['revision'],'mode':'email'}).status_code==400
    assert len(sent)==2
    data={'revision':current['revision'],'mode':'email','confirm':'yes'}
    assert post(admin,result.location,data).status_code==303
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Closed' and saved['closed_at']
    assert db.planning_records.find_one({'feedback_review':True})['status']=='Closed'
    assert len(sent)==3
    email=json.loads(sent[-1].data)
    assert email['to']==[case['email']]
    assert email['attachments'][0]['filename']=='review-outcome.pdf'
    assert base64.b64decode(email['attachments'][0]['content'])==PDF
    assert public_get(client,'/feedback/attachments/'+attachment['id']).data==PDF
    assert post(admin,result.location,data).status_code==303 and len(sent)==3


def test_anonymous_closure_never_asks_for_or_sends_a_response(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='',name='',email='')
    page=get(admin,'/planning/feedback/'+case['_id']+'/investigate').text
    assert 'name="response"' not in page
    finish_investigation(admin,db,case,disposition='close',response='Forged response',attachments=file())
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Closed'
    assert db.feedback_messages.count_documents({})==0 and not sent


def test_other_open_actions_block_closure_even_when_review_is_completed(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    db.planning_records.insert_one({'_id':'other-open','kind':'action','source_feedback_id':case['_id'],
                                   'reference':'A0800','status':'Open','title':'Outstanding work'})
    result=prepare_investigation(admin,db,case,disposition='close')
    assert result.status_code==400 and 'A0800' in result.text
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'


def test_outcome_creates_action_then_returns_to_confirmation(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db,response_requested='')
    result=prepare_investigation(admin,db,case,outcome='action',disposition='close')
    assert result.status_code==400 and 'Keep this feedback open' in result.text
    result=prepare_investigation(admin,db,case,outcome='action')
    assert '/create/action?review_id=' in result.location
    current=db.feedback_cases.find_one({'_id':case['_id']})
    created=post(admin,result.location,{'source_revision':current['revision'],**MEMBERSHIP,
        'title':'Investigate dispatch','description':'Review evidence','owner_id':str(person['_id']),
        'due_date':'2026-12-24','status':'Open'})
    assert created.status_code==303 and '/investigate/' in created.location
    current=db.feedback_cases.find_one({'_id':case['_id']})
    assert post(admin,created.location,{'revision':current['revision'],'confirm':'yes'}).status_code==303
    action=db.planning_records.find_one({'source_feedback_id':case['_id'],'kind':'action'})
    assert action['due_date']=='2026-12-24' and action['owner_id']==str(person['_id'])
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Reviewed'


def test_response_composer_attaches_files_to_explicit_email(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    path='/planning/feedback/'+case['_id']
    page=get(admin,path)
    identity=re.search(rb'name="draft_id" value="([^"]+)"',page.data)[1].decode()
    prepared=post(admin,path+'/reply',{'draft_id':identity,'body':'Supporting evidence attached.',
        'attachments':file(PDF,'support.pdf')},form=path)
    assert prepared.status_code==303 and len(sent)==1
    preview=get(admin,prepared.location)
    assert 'support.pdf' in preview.text
    assert post(admin,prepared.location,{'confirm':'yes','mode':'email'}).status_code==303
    payload=json.loads(sent[-1].data)
    assert payload['attachments'][0]['filename']=='support.pdf'
    assert base64.b64decode(payload['attachments'][0]['content'])==PDF
    assert post(admin,prepared.location,{'confirm':'yes','mode':'email'}).status_code==303 and len(sent)==2


def test_category_list_uses_supplied_names():
    assert len(CATEGORIES)==27
    assert CATEGORIES['C1']=='Customer Assistance Booked' and CATEGORIES['C2']=='Customer Assistance Unbooked'
    assert CATEGORIES['F2']=='Fleet Potential Performance Related'
    assert CATEGORIES['I1']=='Information (Customer Facing)'
    assert CATEGORIES['S1']=='Stations Platform Allocation' and CATEGORIES['S3']=='Stations Platform Man.'
    assert CATEGORIES['TP1']=='Train Crew Diagramming/Allocation'
    assert CATEGORIES['TP2']=='Train Planning Diagramming/Timetable'


def test_old_statuses_migrate_once_without_emails(env):
    app,db=env
    for index,status in enumerate(('Acknowledged','Awaiting further details','Investigate')):
        db.feedback_cases.insert_one({'_id':'old'+str(index),'reference':'F09'+str(index),
            'status':status,'revision':1,'history':[]})
    create_app(dict(app.config),db)
    assert db.feedback_cases.find_one({'_id':'old0'})['status']=='Investigating'
    assert db.feedback_cases.find_one({'_id':'old1'})['status']=='Awaiting further information'
    assert db.feedback_cases.find_one({'_id':'old2'})['status']=='Investigating'
    create_app(dict(app.config),db)
    assert db.feedback_cases.find_one({'_id':'old0'})['revision']==2
    assert db.feedback_cases.find_one({'_id':'old2'})['revision']==2
    assert db.feedback_mail.count_documents({})==0


@pytest.mark.parametrize('status',['Investigate','Investigating','Awaiting further information'])
def test_review_form_cannot_save_non_reviewed_status(env,status):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    result=prepare_investigation(admin,db,case,next_status=status)
    assert result.status_code==400 and 'This form marks feedback Reviewed' in result.text
    assert db.feedback_reviews.count_documents({})==0
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'


def test_earlier_investigation_draft_cannot_restore_old_status(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    prepared=prepare_investigation(admin,db,case)
    db.feedback_reviews.update_one({'feedback_id':case['_id']},{'$set':{'next_status':'Investigate'}})
    path='/planning/feedback/'+case['_id']
    result=post(admin,prepared.location,{'revision':case['revision'],'confirm':'yes'},form=path)
    assert result.status_code==303 and result.location==path
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'


@pytest.mark.parametrize('kind',['risk','opportunity'])
def test_risk_and_problem_outcomes_return_to_investigation_and_preserve_links(env,kind):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    prepared=prepare_investigation(admin,db,case,outcome=kind)
    assert '/create/'+kind+'?review_id=' in prepared.location
    data={**MEMBERSHIP,'source_revision':case['revision'],'title':case['title'],
          'description':case['body'],'status':'Open'}
    if kind=='risk':
        data.update(from_date='2026-12-10',to_date='2027-03-31',inherent_impact=4,
                    inherent_likelihood=4,residual_impact=2,residual_likelihood=2)
    else:
        data.update(problem=case['body'],raised_by=case['name'],date_raised='2026-12-10',
            wsm_area='Recovery',ldg_area='Scotland',source_organisation='Network Rail',effort_score=3,
            right_time_impact='High',t3_impact='High',cancellations_impact='Medium',
            customer_impact='Low',reputation_impact='Low')
    created=post(admin,prepared.location,data)
    assert created.status_code==303 and '/investigate/' in created.location,created.text
    current=db.feedback_cases.find_one({'_id':case['_id']})
    record=db.planning_records.find_one({'source_feedback_id':case['_id'],'kind':kind})
    assert record['_id'] in current['linked_ids']
    assert post(admin,created.location,{'revision':current['revision'],'confirm':'yes'}).status_code==303
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Reviewed'
    assert db.feedback_mail.count_documents({})==0


def test_confirmation_rechecks_new_actions_and_revision_before_closing(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    prepared=prepare_investigation(admin,db,case,disposition='close')
    db.planning_records.insert_one({'_id':'new-action','kind':'action','source_feedback_id':case['_id'],
                                   'reference':'A0999','status':'Open'})
    result=post(admin,prepared.location,{'revision':case['revision'],'confirm':'yes'})
    assert result.status_code==400 and 'A0999' in result.text
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'
    db.planning_records.update_one({'_id':'new-action'},{'$set':{'status':'Closed'}})
    db.feedback_cases.update_one({'_id':case['_id']},{'$inc':{'revision':1}})
    assert post(admin,prepared.location,{'revision':case['revision'],'confirm':'yes'}).status_code==409
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'


def test_draft_cannot_be_used_for_another_feedback_or_after_approval_removed(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,response_requested='')
    _,other=submit(app,db,response_requested='')
    prepared=prepare_investigation(admin,db,case)
    assert get(admin,prepared.location.replace(case['_id'],other['_id'])).status_code==404
    draft=db.feedback_reviews.find_one({'feedback_id':case['_id']})
    db.feedback_reviews.update_one({'_id':draft['_id']},{'$set':{'by':'another-user'}})
    assert get(admin,prepared.location).status_code==404
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':False}})
    assert get(admin,prepared.location).status_code==403
