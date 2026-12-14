import re
from urllib.parse import urlsplit
from copy import deepcopy
from datetime import timedelta
from unittest.mock import Mock

import pytest
from bson import ObjectId

from test_accounts import env, owner, get, post, BASE, PW
from ilr import DEFAULT_QUESTIONS, now


@pytest.fixture
def setup(env, monkeypatch):
    app, db = env
    app.config.update(MAIL_ACCOUNTS_ENABLED=False, MAIL_ASSIGNMENTS_ENABLED=False, MAIL_FEEDBACK_ENABLED=False, MAIL_ILR_ENABLED=False)
    for module in ('account_mail', 'feedback_mail', 'ilr_mail', 'assignments'):
        monkeypatch.setattr(module+'.urlopen', Mock(side_effect=AssertionError('Real email is forbidden')))
    creator = owner(app)
    db.users.update_one({'owner': True}, {'$set': {'ilr_access': True}})
    original = db.users.find_one({'owner': True})
    people = []
    for name in ('Participant', 'Facilitator', 'Outsider'):
        person = {**deepcopy(original), '_id': ObjectId(), 'name': name, 'email': name.lower()+'@example.com', 'role': 'member', 'ilr_access': name=='Facilitator'}
        person.pop('owner', None)
        db.users.insert_one(person)
        client = app.test_client()
        assert post(client, '/login', {'email': person['email'], 'password': PW}).status_code==303
        people.append((person, client))
    return app, db, creator, people


def create(client, db, participant, facilitator=None, title='York incident learning'):
    page = get(client, '/planning/ilr/new')
    creation = re.search(r'name="creation" value="([^"]+)"', page.text)[1]
    token = re.search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
    data = {'creation': creation, 'csrf_token': token, 'title': title, 'participants': [str(participant['_id'])],
            'question': [q for q,_ in DEFAULT_QUESTIONS],
            'question_required': [str(i) for i,(_,required) in enumerate(DEFAULT_QUESTIONS) if required]}
    if facilitator: data['facilitators'] = [str(facilitator['_id'])]
    result = client.post('/planning/ilr/new', base_url=BASE, headers={'Referer': BASE+'/planning/ilr/new'}, data=data)
    assert result.status_code==303, result.text
    return db.ilr_reviews.find_one({'_id': creation}), data


def unlock(app, review, participant):
    client = app.test_client()
    token = app.extensions['ilr'].token(review, participant)
    result = post(client, '/ilr/unlock', {'token': token}, form='/ilr/respond')
    assert result.status_code==303, result.text
    client.questionnaire = result.location
    return client


def answer(client, review, db, action='submit', body='Participant evidence', revision=None):
    response = db.ilr_responses.find_one({'_id':client.questionnaire.rsplit('/',1)[1]})
    values = {'revision': revision if revision is not None else (response or {}).get('revision',0), 'action': action}
    values.update({'answer_'+q['id']: body for q in review['questions']})
    return post(client, client.questionnaire, values)


def board(client, db, review, action, **values):
    path = '/planning/ilr/'+review['_id']
    current = db.ilr_reviews.find_one({'_id':review['_id']})
    return post(client, path+'/board', {'revision':current['revision'], 'action':action, **values}, form=path)


def test_creation_is_private_idempotent_and_generates_unique_links_without_email(setup):
    app,db,creator,people=setup
    participant,facilitator,outsider=[p for p,_ in people]
    review,data=create(creator,db,participant,facilitator)
    assert review['reference']=='ILR0001' and len(review['questions'])==5
    assert db.ilr_mail.count_documents({})==0
    assert creator.post('/planning/ilr/new',base_url=BASE,headers={'Referer':BASE+'/planning/ilr/new'},data=data).status_code==303
    assert db.ilr_reviews.count_documents({})==1
    path='/planning/ilr/'+review['_id']
    assert get(creator,path).status_code==200
    assert get(people[1][1],path).status_code==200
    assert get(people[0][1],path).status_code==403
    assert get(people[2][1],path).status_code==403
    assert review['title'] not in get(people[2][1],'/planning/ilr').text
    assert board(creator,db,review,'participants',participants=str(outsider['_id'])).status_code==303
    current=db.ilr_reviews.find_one({'_id':review['_id']})
    links=[app.extensions['ilr'].link(current,p) for p in current['participants']]
    assert len({urlsplit(link).path for link in links})==2
    assert len({urlsplit(link).fragment for link in links})==2
    assert db.ilr_mail.count_documents({})==0


def test_opening_another_invitation_in_the_same_browser_keeps_each_form_private(setup):
    app,db,creator,people=setup
    review,_=create(creator,db,people[0][0])
    assert board(creator,db,review,'participants',participants=str(people[2][0]['_id'])).status_code==303
    review=db.ilr_reviews.find_one({'_id':review['_id']})
    first,second=review['participants']
    page=get(creator,'/planning/ilr/'+review['_id'])
    links=[urlsplit(link) for link in re.findall(r'value="([^"]+)" data-ilr-link',page.text)]
    assert [link.fragment for link in links]==[app.extensions['ilr'].token(review,p) for p in (first,second)]
    client=app.test_client()
    paths=[]
    for link,person in zip(links,[first,second]):
        landing=get(client,link.path)
        assert 'data-ilr-unlock' in landing.text and review['title'] not in landing.text
        target=re.search(r'action="([^"]+)" class="stack" data-ilr-unlock',landing.text)[1]
        result=post(client,target,{'token':link.fragment},form=link.path)
        assert result.status_code==303 and link.fragment not in result.location
        paths.append(result.location)
        assert person['name'] in get(client,result.location).text
        assert get(app.test_client(),result.location).status_code==400
    assert paths[0]!=paths[1]
    assert post(client,target,{'token':links[0].fragment},form=links[1].path).status_code==400
    # Older invitations still need the unlock page, including after a successful redemption.
    assert 'data-ilr-unlock' in get(client,'/ilr/respond').text
    stale=post(client,'/ilr/respond',{'action':'submit','revision':0,
        **{'answer_'+q['id']:'Unsaved <notes>' for q in review['questions']}})
    assert stale.status_code==400 and 'Unsaved &lt;notes&gt;' in stale.text
    assert db.ilr_responses.count_documents({})==0
    for path,person,action in zip(paths,[first,second],['draft','submit']):
        data={'revision':0,'action':action,**{'answer_'+q['id']:person['name']+' evidence' for q in review['questions']}}
        assert post(client,path,data).location==path
        assert set(db.ilr_responses.find_one({'_id':person['id']})['answers'].values())=={person['name']+' evidence'}
    assert second['name']+' evidence' not in get(client,paths[0]).text
    assert first['name']+' evidence' not in get(client,paths[1]).text
    assert post(client,paths[0]+'/leave',{},form=paths[0]).status_code==303
    assert get(client,paths[0]).status_code==400
    assert second['name']+' evidence' in get(client,paths[1]).text


def test_ilr_feature_access_is_explicit_and_cannot_be_bypassed_by_admin_or_facilitator_selection(setup):
    from test_planning import MEMBERSHIP
    app,db,creator,people=setup
    participant,facilitator,outsider=[p for p,_ in people]
    review,_=create(creator,db,participant,facilitator);path='/planning/ilr/'+review['_id']
    board(creator,db,review,'recommendation',text='Agree an improved response plan')
    rec=db.ilr_reviews.find_one({'_id':review['_id']})['recommendations'][0]
    # Names and administrator role do not grant access, even with a legacy facilitator entry.
    db.users.update_one({'_id':outsider['_id']},{'$set':{'role':'admin','name':'Elaine McPhee',**MEMBERSHIP}})
    db.ilr_reviews.update_one({'_id':review['_id']},{'$addToSet':{'facilitator_ids':str(outsider['_id'])}})
    denied=people[2][1]
    assert 'href="/planning/ilr"' not in get(denied,'/account').text
    assert 'href="/planning/ilr"' in get(creator,'/account').text
    for endpoint in ('/planning/ilr','/planning/ilr/new',path,path+'/invitations',
                     path+'/responses/'+review['participants'][0]['id'],
                     path+'/recommendations/'+rec['id']+'/create-action'):
        assert get(denied,endpoint).status_code==403
    assert post(denied,path+'/board',{'revision':2,'action':'notes','meeting_notes':'forged'},form='/account').status_code==403
    assert board(creator,db,review,'access',facilitators=[str(outsider['_id'])]).status_code==400
    html=get(creator,'/planning/ilr/new').text
    choices=re.search(r'<legend>Additional facilitators.*?</fieldset>',html,re.S)[0]
    assert facilitator['email'] in choices and outsider['email'] not in choices and participant['email'] not in choices
    # Revocation applies to an existing session, without changing the questionnaire capability.
    db.users.update_one({'_id':facilitator['_id']},{'$set':{'ilr_access':False}})
    assert get(people[1][1],path).status_code==403
    public=unlock(app,review,review['participants'][0])
    assert answer(public,review,db,body='Participant can still respond').status_code==303


def test_questionnaire_drafts_are_private_and_published_answers_keep_versions(setup):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0],people[1][0])
    client=unlock(app,review,review['participants'][0]);path='/planning/ilr/'+review['_id']
    assert get(client,path).status_code==302
    assert answer(client,review,db,action='draft',body='Draft private content').status_code==303
    assert 'Draft private content' not in get(creator,path).text
    assert 'Draft private content' not in get(people[1][1],path).text
    assert answer(client,review,db,body='').status_code==400
    assert answer(client,review,db,body='Original submitted content').status_code==303
    assert 'Original submitted content' in get(creator,path).text
    assert answer(client,review,db,action='draft',body='Unsubmitted revision').status_code==303
    page=get(creator,path).text
    assert 'Original submitted content' in page and 'Unsubmitted revision' not in page
    assert answer(client,review,db,body='Updated submitted content').status_code==303
    saved=db.ilr_responses.find_one({'review_id':review['_id']})
    assert len(saved['submissions'])==2
    assert 'Original submitted content' in saved['submissions'][0]['answers'].values()
    assert 'Updated submitted content' in get(creator,path).text
    assert answer(client,review,db,body='Stale overwrite',revision=0).status_code==409
    assert 'Stale overwrite' not in str(db.ilr_responses.find_one({'_id':saved['_id']}))


def test_themes_recommendations_assignment_and_stale_edits(setup):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0],people[1][0])
    client=unlock(app,review,review['participants'][0]);answer(client,review,db)
    assert board(people[1][1],db,review,'theme',title='Communication',notes='Agree a clear handover').status_code==303
    current=db.ilr_reviews.find_one({'_id':review['_id']});theme=current['themes'][0]
    aid=current['participants'][0]['id']+'-'+current['questions'][0]['id']
    assert board(creator,db,review,'assign',id=aid,theme_ids=[theme['id']]).status_code==303
    assert board(creator,db,review,'assign',id=aid,theme_ids=['forged']).status_code==400
    assert board(creator,db,review,'recommendation',text='Standardise the handover',theme_ids=[theme['id']],
                 owner_id=str(people[1][0]['_id']),due_date='2027-01-15',status='Agreed').status_code==303
    assert board(creator,db,review,'remove_theme',id=theme['id'],confirm='yes').status_code==400
    assert board(creator,db,review,'recommendation',text='Invalid theme',theme_ids=['forged']).status_code==400
    assert board(creator,db,review,'notes',meeting_notes='Meeting decision: adopt the revised handover.').status_code==303
    assert db.planning_records.count_documents({})==0 and db.ilr_mail.count_documents({})==0
    current=db.ilr_reviews.find_one({'_id':review['_id']});assert current['response_themes'][aid]==[theme['id']]
    path='/planning/ilr/'+review['_id']
    assert post(creator,path+'/board',{'revision':1,'action':'theme','title':'stale'},form=path).status_code==409
    assert board(creator,db,review,'assign',id=aid,theme_ids=[]).status_code==303
    rec=current['recommendations'][0]
    assert board(creator,db,review,'remove_recommendation',id=rec['id'],confirm='yes').status_code==303
    assert board(creator,db,review,'remove_theme',id=theme['id'],confirm='yes').status_code==303


def test_recommendation_creates_linked_action_with_private_source_and_safe_retries(setup):
    from html import unescape
    from test_planning import MEMBERSHIP
    app,db,creator,people=setup
    for person,_ in people:
        db.users.update_one({'_id':person['_id']},{'$set':MEMBERSHIP})
    review,_=create(creator,db,people[0][0],people[1][0],title='Private incident title')
    participant=unlock(app,review,review['participants'][0]);answer(participant,review,db,body='Private participant evidence')
    board(creator,db,review,'recommendation',text='Publish a recovery decision checklist')
    review=db.ilr_reviews.find_one({'_id':review['_id']});rec=review['recommendations'][0]
    assert not {'owner_id','due_date','status'} & rec.keys()
    path=f"/planning/ilr/{review['_id']}/recommendations/{rec['id']}/create-action"
    destination=f"/planning/ilr/{review['_id']}#recommendation-{rec['id']}"
    for client in (people[0][1],people[2][1]):
        assert get(client,path).status_code==403
    page=get(people[1][1],path)
    assert page.status_code==200 and rec['text'] in page.text
    assert 'Private participant evidence' not in page.text and 'Private incident title' not in page.text
    token=unescape(re.search(r'name="ilr_creation_token" value="([^"]+)"',page.text)[1])
    values={'ilr_creation_token':token,'title':'Recovery checklist','description':rec['text'],
            'due_date':'2027-01-15','owner_id':str(people[0][0]['_id']),'status':'Open',**MEMBERSHIP}
    assert post(creator,path,values).status_code==400  # A token belongs to its facilitator.
    result=post(people[1][1],path,values)
    assert result.status_code==303 and result.location==destination
    action=db.planning_records.find_one({'source_ilr_id':review['_id']})
    assert action['source_ilr_recommendation_id']==rec['id'] and action['owner_id']==str(people[0][0]['_id'])
    assert action['reference'].startswith('A') and action['due_date']=='2027-01-15' and action['status']=='Open'
    assert 'Private participant evidence' not in str(action) and 'Private incident title' not in str(action)
    assert not db.ilr_reviews.find_one({'_id':review['_id']}).get('pending_actions')
    assert post(people[1][1],path,values).status_code==303
    assert db.planning_records.count_documents({'source_ilr_id':review['_id']})==1
    html=get(creator,f"/planning/ilr/{review['_id']}").text
    assert action['reference'] in html and 'Actions for this recommendation' in html
    assert board(creator,db,review,'recommendation',id=rec['id'],text='Revised checklist recommendation').status_code==303
    assert action['reference'] in get(creator,f"/planning/ilr/{review['_id']}").text
    assert board(creator,db,review,'remove_recommendation',id=rec['id'],confirm='yes').status_code==400
    assert 'Source recommendation:' in get(creator,'/planning/record/'+action['_id']).text
    assert 'Source recommendation:' not in get(people[2][1],'/planning/record/'+action['_id']).text
    assert get(people[2][1],f"/planning/ilr/{review['_id']}").status_code==403
    assert db.ilr_mail.count_documents({})==0


def test_inline_recommendation_actions_are_nested_repeatable_and_validate_without_navigation(setup):
    from html import unescape
    from test_planning import MEMBERSHIP
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0])
    path='/planning/ilr/'+review['_id']
    assert 'data-ilr-create-action' not in get(creator,path).text
    board(creator,db,review,'recommendation',text='Improve recovery communication')
    html=get(creator,path).text
    form=re.search(r'<form[^>]+data-ilr-create-action>.*?</form>',html,re.S)[0]
    token=unescape(re.search(r'name="ilr_creation_token" value="([^"]+)"',form)[1])
    endpoint=unescape(re.search(r'action="([^"]+)"',form)[1])
    csrf=re.search(r'name="csrf_token" value="([^"]+)"',form)[1]
    values={'ilr_creation_token':token,'csrf_token':csrf,'title':'Agree a communication lead',
            'owner_id':str(people[0][0]['_id']),'status':'Open',**MEMBERSHIP}
    def submit(data):
        return creator.post(endpoint,base_url=BASE,headers={'Referer':BASE+path,'Accept':'application/json'},data=data)
    invalid=submit(values)
    assert invalid.status_code==400 and invalid.is_json and 'date' in invalid.json['error'].lower()
    assert db.planning_records.count_documents({})==0
    values['due_date']='2027-01-15'
    first=submit(values)
    assert first.status_code==200 and 'Actions for this recommendation' in first.json['actions_html']
    assert first.json['creation_token']!=token
    assert submit(values).status_code==200 and db.planning_records.count_documents({})==1
    second=submit({**values,'ilr_creation_token':first.json['creation_token'],'title':'Publish the agreed recovery plan'})
    assert second.status_code==200 and db.planning_records.count_documents({})==2
    assert 'Agree a communication lead' in second.json['actions_html'] and 'Publish the agreed recovery plan' in second.json['actions_html']
    assert 'data-ilr-create-action' in get(creator,path).text


def test_recommendation_action_recovers_interruption_and_preserves_meeting_edits(setup,monkeypatch):
    from test_planning import MEMBERSHIP
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0])
    board(creator,db,review,'recommendation',text='Improve station handover')
    review=db.ilr_reviews.find_one({'_id':review['_id']});rec=review['recommendations'][0]
    # Previously captured delivery metadata stays in history/storage, but is no longer editable on the board.
    db.ilr_reviews.update_one({'_id':review['_id']},{'$set':{'recommendations.0.owner_id':str(people[0][0]['_id']),
        'recommendations.0.due_date':'2027-01-01','recommendations.0.status':'Agreed'}})
    board(creator,db,review,'recommendation',id=rec['id'],text='Improved handover',status='forged',due_date='bad')
    saved=db.ilr_reviews.find_one({'_id':review['_id']})['recommendations'][0]
    assert saved['status']=='Agreed' and saved['due_date']=='2027-01-01'
    path=f"/planning/ilr/{review['_id']}/recommendations/{rec['id']}/create-action"
    def form_values():
        html=get(creator,path).text
        token=re.search(r'name="ilr_creation_token" value="([^"]+)"',html)[1]
        return {'ilr_creation_token':token,'title':'Improve station handover','due_date':'2027-02-01','status':'Open',**MEMBERSHIP}
    values=form_values();board(creator,db,review,'notes',meeting_notes='New decision')
    original=db.planning_records.update_one
    def interrupted(*args,**kwargs):
        raise RuntimeError('Simulated database interruption')
    monkeypatch.setattr(db.planning_records,'update_one',interrupted)
    with pytest.raises(RuntimeError,match='Simulated database interruption'):
        post(creator,path,values)
    assert len(db.ilr_reviews.find_one({'_id':review['_id']})['pending_actions'])==1
    monkeypatch.setattr(db.planning_records,'update_one',original)
    assert get(creator,f"/planning/ilr/{review['_id']}").status_code==200
    assert db.planning_records.count_documents({'source_ilr_id':review['_id']})==1
    assert post(creator,path,values).status_code==303
    assert db.planning_records.count_documents({'source_ilr_id':review['_id']})==1
    assert db.ilr_reviews.find_one({'_id':review['_id']})['meeting_notes']=='New decision'


def test_creator_controls_access_and_closed_expired_tampered_links_fail(setup):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0],people[1][0]);path='/planning/ilr/'+review['_id']
    assert board(people[1][1],db,review,'access',facilitators=[]).status_code==403
    assert board(creator,db,review,'access',facilitators=[]).status_code==303
    assert get(people[1][1],path).status_code==404
    assert post(people[1][1],path+'/board',{'action':'notes','revision':1,'meeting_notes':'forged'},form='/planning/ilr').status_code==404
    client=unlock(app,review,review['participants'][0])
    assert board(creator,db,review,'status',status='Closed').status_code==303
    assert answer(client,review,db).status_code==400
    assert db.ilr_responses.count_documents({})==0
    token=app.extensions['ilr'].token(review,review['participants'][0]);stranger=app.test_client()
    assert post(stranger,'/ilr/unlock',{'token':token[:-1]+('0' if token[-1]!='0' else '1')},form='/ilr/respond').status_code==400
    db.ilr_reviews.update_one({'_id':review['_id']},{'$set':{'access_expires':now()-timedelta(seconds=1)}})
    assert post(stranger,'/ilr/unlock',{'token':token},form='/ilr/respond').status_code==400
    assert review['title'] not in get(client,client.questionnaire).text
    assert get(creator,'/planning/ilr/'+review['_id']).status_code==200


def test_invitations_require_preview_confirmation_and_do_not_repeat(setup,monkeypatch):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0],people[1][0]);path='/planning/ilr/'+review['_id']+'/invitations'
    send=Mock(return_value={'status':'accepted','provider_id':'fixture-mail'});monkeypatch.setattr('ilr_mail.send',send)
    app.config.update(MAIL_ILR_ENABLED=True,RESEND_API_KEY='fixture-only',MAIL_FROM='fixture@example.com')
    assert get(creator,path).status_code==200;send.assert_not_called()
    values={'revision':review['revision'],'participants':[review['participants'][0]['id']]}
    assert post(creator,path,values).status_code==400;send.assert_not_called()
    assert post(creator,path,{**values,'confirm':'yes','participants':['forged']}).status_code==400;send.assert_not_called()
    assert post(creator,path,{**values,'confirm':'yes'}).status_code==303
    assert send.call_count==1
    assert send.call_args.args[2]['email']==people[0][0]['email']
    assert send.call_args.args[3]==app.extensions['ilr'].link(review,review['participants'][0])
    current=db.ilr_reviews.find_one({'_id':review['_id']})
    assert post(creator,path,{**values,'revision':current['revision'],'confirm':'yes'}).status_code==303
    assert send.call_count==1
    assert get(people[2][1],path).status_code==403


def test_csrf_invalid_people_question_limits_and_ajax_conflict(setup):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0]);path='/planning/ilr/'+review['_id']
    assert creator.post(path+'/board',base_url=BASE,data={'action':'theme','title':'forged','revision':1}).status_code==400
    csrf=re.search(r'name="csrf_token" value="([^"]+)"',get(creator,path).text)[1]
    response=creator.post(path+'/board',base_url=BASE,headers={'Referer':BASE+path,'Accept':'application/json'},
        data={'csrf_token':csrf,'action':'theme','title':'First theme','revision':review['revision']})
    assert response.status_code==200 and response.json['kind']=='theme' and 'First theme' in response.json['html']
    stale=creator.post(path+'/board',base_url=BASE,headers={'Referer':BASE+path,'Accept':'application/json'},
        data={'csrf_token':csrf,'action':'notes','meeting_notes':'stale','revision':review['revision']})
    assert stale.status_code==409 and 'unsaved' in stale.json['error']
    assert board(creator,db,review,'participants',participants='bad-user').status_code==400
    response_client=unlock(app,review,review['participants'][0])
    assert response_client.post(response_client.questionnaire,base_url=BASE,data={'revision':0,'action':'submit'}).status_code==400


def test_invitation_payload_is_personal_and_uncertain_delivery_is_not_retried(setup, monkeypatch):
    import json
    import ilr_mail
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0]);p=review['participants'][0]
    app.config.update(MAIL_ILR_ENABLED=True,RESEND_API_KEY='fixture-key',MAIL_FROM='fixture@example.com')
    response=Mock();response.read.return_value=b'{"id":"fixture-id"}'
    context=Mock();context.__enter__=Mock(return_value=response);context.__exit__=Mock(return_value=False)
    transport=Mock(return_value=context);monkeypatch.setattr(ilr_mail,'urlopen',transport)
    link=app.extensions['ilr'].link(review,p)
    assert ilr_mail.send(app.config,review,p,link)['status']=='accepted'
    payload=json.loads(transport.call_args.args[0].data)
    assert payload['to']==[p['email']] and link in payload['text']
    assert people[1][0]['email'] not in str(payload)
    transport.side_effect=TimeoutError
    path='/planning/ilr/'+review['_id']+'/invitations'
    values={'participants':[p['id']],'confirm':'yes','revision':review['revision']}
    assert post(creator,path,values).status_code==303
    assert db.ilr_mail.find_one({'_id':p['id']})['status']=='unconfirmed'
    calls=transport.call_count
    current=db.ilr_reviews.find_one({'_id':review['_id']})
    assert post(creator,path,{**values,'revision':current['revision']}).status_code==303
    assert transport.call_count==calls


def test_response_history_is_scoped_and_excludes_unsubmitted_drafts(setup):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0],people[1][0])
    participant=review['participants'][0];client=unlock(app,review,participant)
    answer(client,review,db,body='First published account')
    answer(client,review,db,body='Second published account')
    answer(client,review,db,action='draft',body='PRIVATE UNPUBLISHED CHANGES')
    path='/planning/ilr/'+review['_id']+'/responses/'+participant['id']
    result=get(people[1][1],path)
    assert result.status_code==200 and 'First published account' in result.text and 'Second published account' in result.text
    assert 'PRIVATE UNPUBLISHED CHANGES' not in result.text
    assert get(people[2][1],path).status_code==403
    assert get(client,path).status_code==302


def test_rejected_public_form_preserves_entries_but_never_saves_without_csrf(setup):
    app,db,creator,people=setup;review,_=create(creator,db,people[0][0]);client=unlock(app,review,review['participants'][0])
    data={'revision':0,'action':'submit',**{'answer_'+q['id']:'Keep my unsaved evidence' for q in review['questions']}}
    result=client.post(client.questionnaire,base_url=BASE,data=data,headers={'Referer':BASE+client.questionnaire})
    assert result.status_code==400 and 'form has been refreshed' in result.text
    assert 'Keep my unsaved evidence' in result.text and db.ilr_responses.count_documents({})==0
    csrf=re.search(r'name="csrf_token" value="([^"]+)"',result.text)[1]
    assert client.post(client.questionnaire,base_url=BASE,data={**data,'csrf_token':csrf},headers={'Referer':BASE+client.questionnaire}).status_code==303
    assert db.ilr_responses.count_documents({})==1
