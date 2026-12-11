from test_accounts import env, get, post
from test_feedback import owner, submit


def test_status_buttons_preserve_ownership_and_do_not_send_or_repeat_changes(env):
    app,db=env;admin=owner(app);_,case=submit(app,db)
    uid=str(db.users.find_one({'owner':True})['_id'])
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'assigned_to':uid,'ldg_area':'Scotland','new_details':True}})
    path='/planning/feedback/'+case['_id']
    notifications=db.feedback_mail.count_documents({})
    for status in ('Investigating','Awaiting further information','Received'):
        current=db.feedback_cases.find_one({'_id':case['_id']})
        response=post(admin,path,{'action':'stage','status':status,'revision':current['revision']})
        assert response.status_code==303,response.text
        saved=db.feedback_cases.find_one({'_id':case['_id']})
        assert saved['status']==status and saved['assigned_to']==uid and saved['ldg_area']=='Scotland' and saved['new_details']
        assert saved['history'][-1]['action']=='Status changed'
        assert db.feedback_mail.count_documents({})==notifications
        assert post(admin,path,{'action':'stage','status':status,'revision':saved['revision']}).status_code==303
        assert db.feedback_cases.find_one({'_id':case['_id']})['revision']==saved['revision']
    html=get(admin,path).text
    assert html.count('data-feedback-stage-form')==5 and '<select name="status">' not in html
    assert 'value="Received" aria-pressed="true"' in html


def test_reviewed_and_closed_buttons_open_review_without_bypassing_it(env):
    app,db=env;admin=owner(app);_,case=submit(app,db)
    path='/planning/feedback/'+case['_id']
    for status,disposition in [('Reviewed','open'),('Closed','close')]:
        response=post(admin,path,{'action':'stage','status':status,'revision':case['revision']})
        assert response.status_code==303 and '/investigate?' in response.location and 'disposition='+disposition in response.location
        assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'
        assert get(admin,response.location).status_code==200
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'status':'Reviewed'}})
    assert 'Review feedback again' in get(admin,path).text
    response=post(admin,path,{'action':'stage','status':'Reviewed','revision':case['revision']})
    assert '/investigate?' in response.location
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'status':'Closed'}})
    assert post(admin,path,{'action':'stage','status':'Closed','revision':case['revision']}).status_code==303
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Closed'


def test_stage_buttons_check_revision_status_permissions_and_csrf(env):
    app,db=env;admin=owner(app);_,case=submit(app,db)
    path='/planning/feedback/'+case['_id']
    assert post(admin,path,{'action':'stage','status':'Forged','revision':case['revision']}).status_code==400
    assert post(admin,path,{'action':'stage','status':'Investigating','revision':999}).status_code==409
    assert admin.post(path,data={'action':'stage','status':'Investigating','revision':case['revision']},base_url='https://planning.test').status_code==400
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':False}})
    assert post(admin,path,{'action':'stage','status':'Investigating','revision':case['revision']},form='/workspace').status_code==403
    assert db.feedback_cases.find_one({'_id':case['_id']})['status']=='Received'
