import re
from datetime import datetime, timezone

import pytest

from test_accounts import env, get, post
from test_feedback import owner, submit, public_get, public_post
from test_feedback_workflow import configured, allocate
from test_planning import MEMBERSHIP
from feedback_forum import ensure_feedback_forum, backfill_feedback_forum


def test_feedback_forum_reuses_existing_lookup_including_inactive(env):
    _, db = env
    db.planning_lookups.delete_many({'kind':'forum'})
    db.planning_lookups.insert_one({'_id':'existing-forum','kind':'forum','name':' feedback ',
                                  'active':False,'revision':3})
    assert ensure_feedback_forum(db)['_id']=='existing-forum'
    assert db.planning_lookups.count_documents({'kind':'forum'})==1
    assert db.planning_lookups.find_one({'_id':'existing-forum'})['active'] is False


def test_only_unfiled_automatic_reviews_are_backfilled_once(env):
    _, db = env
    when=datetime(2026,12,10,tzinfo=timezone.utc)
    common={'kind':'action','feedback_review':True,'revision':2,'status':'Open',
            'due_date':'2026-12-17','owner_id':'saved-owner','history':[],
            'comments':[{'body':'Keep this comment'}],'updated':when}
    db.planning_records.insert_many([
        {'_id':'blank',**common,'forum_id':''},
        {'_id':'missing',**common},
        {'_id':'null',**common,'forum_id':None,'status':'Closed'},
        {'_id':'chosen',**common,'forum_id':'manual-choice'},
        {'_id':'manual-action',**common,'feedback_review':False,'forum_id':''},
    ])
    backfill_feedback_forum(db)
    for identity in ('blank','missing','null'):
        saved=db.planning_records.find_one({'_id':identity})
        assert saved['forum_id']=='forum-feedback' and saved['revision']==3
        assert saved['due_date']==common['due_date'] and saved['owner_id']==common['owner_id']
        assert saved['comments']==common['comments'] and len(saved['history'])==1
        assert saved['history'][0]['after']=={'forum_id':'forum-feedback'}
    assert db.planning_records.find_one({'_id':'null'})['status']=='Closed'
    for identity in ('chosen','manual-action'):
        assert db.planning_records.find_one({'_id':identity})['revision']==2
    snapshot=list(db.planning_records.find())
    backfill_feedback_forum(db)
    assert list(db.planning_records.find())==snapshot
    assert db.feedback_mail.count_documents({})==0


@pytest.mark.parametrize('archived',[False,True])
def test_feedback_cannot_close_with_any_outstanding_linked_action(env,archived):
    app,db=env;admin=owner(app)
    _,case=submit(app,db)
    db.planning_records.insert_one({'_id':'outstanding','reference':'A0999','kind':'action',
        'source_feedback_id':case['_id'],'title':'Finish the review','status':'Open',
        'due_date':'2025-01-01','archived':archived})
    from test_feedback_investigation import prepare_investigation
    response=prepare_investigation(admin,db,case,disposition='close',response='Reviewed.')
    assert response.status_code==400 and 'A0999' in response.text
    assert 'Complete the outstanding linked actions' in response.text
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Received' and saved['revision']==case['revision']


@pytest.mark.parametrize('completed',['Closed','Complete','Completed',None])
def test_feedback_can_close_without_outstanding_actions_and_filter_closed(env,completed):
    app,db=env;admin=owner(app)
    _,case=submit(app,db)
    if completed:
        db.planning_records.insert_one({'_id':'completed','reference':'A0998','kind':'action',
            'source_feedback_id':case['_id'],'title':'Finished review','status':completed})
    # An open risk or an action on another case does not block this closure.
    db.planning_records.insert_many([
        {'_id':'risk','kind':'risk','source_feedback_id':case['_id'],'status':'Open','title':'Risk'},
        {'_id':'other','kind':'action','source_feedback_id':'different-case','status':'Open'},
    ])
    path='/planning/feedback/'+case['_id']
    from test_feedback_investigation import finish_investigation
    response=finish_investigation(admin,db,case,disposition='close',response='Reviewed and resolved.')
    assert response.status_code==303
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Closed' and any('Received → Closed' in event.get('detail','') for event in saved['history'])
    assert case['title'] in get(admin,'/planning/feedback?status=Closed').text
    assert case['title'] not in get(admin,'/planning/feedback?status=Received').text
    # Stale conversion forms cannot create new work after closure.
    assert get(admin,path+'/create/action').status_code==303
    assert post(admin,path+'/create/action',{'source_revision':case['revision']},form=path).status_code==303
    assert db.planning_records.count_documents({'source_feedback_id':case['_id'],'status':'Open','kind':'action'})==0
    assert post(admin,path,{'action':'status','revision':saved['revision'],'status':'Investigating'}).status_code==303


def test_allocation_and_close_cannot_skip_new_review_action(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    result=allocate(admin,case,person,status='Closed')
    assert result.status_code==303 and '/investigate' in result.location
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Investigating'
    assert db.planning_records.find_one({'feedback_review':True})['status']=='Open' and len(sent)==2


def test_complete_review_then_close_and_require_reopening_feedback_first(env,monkeypatch):
    app,db=env;admin,person,sent=configured(app,db,monkeypatch)
    _,case=submit(app,db)
    assert allocate(admin,case,person).status_code==303
    action=db.planning_records.find_one({'feedback_review':True})
    path='/planning/record/'+action['_id']
    assert post(admin,path+'/close',{'revision':action['revision'],'comment':'Review finished.'}).status_code==303
    case=db.feedback_cases.find_one({'_id':case['_id']})
    from test_feedback_investigation import finish_investigation
    finish_investigation(admin,db,case,disposition='close',response='Review complete.')
    action=db.planning_records.find_one({'_id':action['_id']})
    result=post(admin,path+'/edit',{**MEMBERSHIP,'title':action['title'],'revision':action['revision'],
        'owner_id':str(person['_id']),'due_date':action['due_date'],'forum_id':action['forum_id'],
        'status':'Open','comment':'More review work needed.'})
    assert result.status_code==400 and 'Reopen the linked feedback' in result.text
    assert len(sent)==2


def test_concurrent_linked_action_reopens_closed_feedback_without_email(env):
    app,db=env;owner(app)
    _,case=submit(app,db)
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'status':'Closed'}})
    service=app.extensions['feedback']
    action={'_id':'in-flight','kind':'action','status':'Open','reference':'A0997','title':'In flight',
            'source_feedback_id':case['_id']}
    db.planning_records.insert_one(action)
    with app.test_request_context():
        service.record_link(case,action)
    saved=db.feedback_cases.find_one({'_id':case['_id']})
    assert saved['status']=='Investigating' and saved['history'][-1]['action']=='Feedback reopened'
    assert db.feedback_mail.count_documents({'kind':'allocation'})==0


def test_public_followup_supports_no_js_and_keeps_validation_errors_open(env):
    app,db=env;owner(app)
    client,case=submit(app,db)
    page=public_get(client,'/feedback/track?received=1')
    assert '<h1>Feedback received</h1>' in page.text
    assert re.search(r'<details class="feedback-add-details"[^>]*data-keep-open="0"[^>]* open>',page.text)
    message_id=re.search(r'name="message_id" value="([^"]+)"',page.text)[1]
    result=public_post(client,'/feedback/track',{'body':'','message_id':message_id},form='/feedback/track')
    assert result.status_code==400
    assert re.search(r'<details class="feedback-add-details"[^>]*data-keep-open="1"[^>]* open>',result.text)
    assert case['body'] in result.text
