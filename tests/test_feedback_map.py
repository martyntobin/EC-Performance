from collections import Counter
from urllib.parse import urlencode, urlsplit, parse_qs
from unittest.mock import Mock, patch

from mongomock.collection import Collection

from test_accounts import env, get, post, BASE
from test_feedback import owner, submit
from test_planning import create, MEMBERSHIP
from test_headcode_services import rows, PAIRS
from test_rail_maps import map_data
from test_route_overview import record_ids
from test_navigation import breadcrumb
from route_overview import headcode_register
from rail_locations import catalogue


def test_feedback_map_uses_pins_headcodes_status_filters_and_lazy_safe_details(env,monkeypatch):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,title='Private case subject fetched after click',body='Confidential full narrative',
        name='Private submitter name',email='private@example.com',location_mode='catalogue',location_id='YORK',**rows(*PAIRS))
    person=db.users.find_one({'owner':True})
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'assigned_to':str(person['_id']),'ldg_area':'Scotland'}})
    _,manual=submit(app,db,title='Manual feedback pin',location_mode='manual',location_detail='Selected junction',
        location_latitude='54.02',location_longitude='-1.1',response_requested='')
    _,unmapped=submit(app,db,title='Feedback without coordinates',location='Unpinned location',response_requested='',**rows(*PAIRS))
    plan=create(admin,db,'plan',title='Normal plan still available',location_mode='catalogue',location_id='YORK')
    fids={'feedback-case-'+c['_id'] for c in (case,manual,unmapped)}
    service=app.extensions['feedback']
    monkeypatch.setattr(service,'finish_events',Mock(side_effect=AssertionError('Map must not send mail or create work')))
    response=get(admin,'/planning/route-overview')
    assert record_ids(response)=={i.encode() for i in fids|{plan['_id']}}
    data={r['id']:r for r in map_data(response)}
    assert data['feedback-case-'+case['_id']]['lat']==catalogue()['YORK']['lat']
    assert data['feedback-case-'+manual['_id']]['lat']==54.02
    assert data['feedback-case-'+unmapped['_id']]['lat'] is None
    assert 'data-operator-column="org-lner"' in response.text and 'data-operator-column="org-crosscountry"' in response.text
    for hidden in (case['title'],case['body'],case['email'],case['name'],case['access_version']):
        assert hidden not in response.text
    assert 'data-type-count="feedback"' in response.text
    assert record_ids(get(admin,'/planning/route-overview?type=feedback&area=Scotland'))=={('feedback-case-'+case['_id']).encode()}
    assert record_ids(get(admin,'/planning/route-overview?type=feedback&rag=Not+applicable'))=={i.encode() for i in fids}
    assert record_ids(get(admin,'/planning/route-overview?type=feedback&rag=Red'))==set()
    assert record_ids(get(admin,'/planning/route-overview?type=feedback&q='+case['reference']))=={('feedback-case-'+case['_id']).encode()}
    assert record_ids(get(admin,'/planning/route-overview?type=feedback&headcode=1V50&headcode_operator=org-crosscountry'))=={('feedback-case-'+c['_id']).encode() for c in (case,unmapped)}
    assert record_ids(get(admin,'/planning/route-overview?types_set=1&types=plan'))=={plan['_id'].encode()}
    source='/planning/route-overview?type=feedback&area=Scotland'
    ids=[plan['_id'],'feedback-case-'+case['_id']]
    result=get(admin,'/planning/route-records?'+urlencode([('id',i) for i in ids]+[('return_to',source)]))
    assert [r['id'] for r in result.json['records']]==ids
    detail=result.json['records'][1]
    assert detail['title']==case['title'] and detail['status']=='Received' and detail['owner']==person['name']
    assert detail['rag'] is None and detail['headcodes']=='1S11 · GR, 1V50 · XC, 1S11 · XC'
    assert detail['url'].startswith('/planning/feedback/'+case['_id'])
    assert parse_qs(urlsplit(detail['url']).query)['return_to']==[source]
    for hidden in (case['body'],case['email'],case['name'],case['access_version']):
        assert hidden not in result.text
    assert result.headers['Cache-Control']=='no-store'
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'status':'Reviewed'}})
    assert record_ids(get(admin,'/planning/route-overview?status=Reviewed'))=={('feedback-case-'+case['_id']).encode()}
    db.users.update_one({'_id':person['_id']},{'$set':{'name':'Updated feedback owner'}})
    fresh=get(admin,'/planning/route-records?id=feedback-case-'+case['_id']).json['records'][0]
    assert fresh['status']=='Reviewed' and fresh['owner']=='Updated feedback owner'


def test_feedback_map_permissions_are_rechecked_and_deleted_cases_are_excluded(env,monkeypatch):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,title='Restricted feedback',location_mode='catalogue',location_id='YORK',**rows(*PAIRS))
    fid='feedback-case-'+case['_id'];route='/planning/route-overview';details='/planning/route-records?id='+fid
    assert fid.encode() in record_ids(get(admin,route))
    # Explicit approval is required even for the portal administrator.
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':False}})
    reads=Counter();original=Collection.find
    def counted(collection,*args,**kwargs):
        reads[collection.name]+=1
        return original(collection,*args,**kwargs)
    with patch.object(Collection,'find',counted):
        hidden=get(admin,route);rejected=get(admin,details)
    assert reads['feedback_cases']==0
    assert fid not in hidden.text and 'data-map-type checked>Feedback' not in hidden.text
    assert 'data-type-count="feedback"' not in hidden.text and 'org-crosscountry' not in hidden.text
    assert rejected.json['records']==[]
    assert get(admin,route+'?type=feedback').status_code==400
    assert get(app.test_client(),route).status_code==302 and get(app.test_client(),details).status_code==302
    db.users.update_one({'owner':True},{'$set':{'performance_feedback_approval':True}})
    assert get(admin,details).json['records']
    db.feedback_cases.update_one({'_id':case['_id']},{'$set':{'deleted':True}})
    assert fid not in get(admin,route).text and get(admin,details).json['records']==[]


def test_feedback_route_reads_are_batched_and_do_not_process_pending_mail(env,monkeypatch):
    app,db=env;admin=owner(app)
    _,case=submit(app,db,location_mode='catalogue',location_id='YORK',**rows(*PAIRS))
    db.feedback_cases.insert_many([{**case,'_id':f'{i:032x}','reference':f'F{i+1000:04d}'} for i in range(100)])
    service=app.extensions['feedback']
    monkeypatch.setattr(service,'finish_events',Mock(side_effect=AssertionError('No workflow effects from map')))
    before=db.feedback_mail.count_documents({})
    reads=Counter();original=Collection.find
    def counted(collection,*args,**kwargs):
        reads[collection.name]+=1
        if collection.name=='feedback_cases':
            projection=args[1] if len(args)>1 else kwargs['projection']
            assert 'body' not in projection and 'email' not in projection and 'access_version' not in projection
        return original(collection,*args,**kwargs)
    with patch.object(Collection,'find',counted): response=get(admin,'/planning/route-overview')
    assert len(map_data(response))==101 and reads['feedback_cases']==1 and sum(reads.values())<40,reads
    assert db.feedback_mail.count_documents({})==before


def test_feedback_and_its_review_action_do_not_inflate_headcode_recurrences():
    feedback={'_id':'feedback-case-abc','kind':'feedback','status':'Received','headcodes':['1S11']}
    action={'_id':'review-abc','kind':'action','source_feedback_id':'abc','status':'Open','headcodes':['1S11']}
    row=headcode_register([feedback,action])[0]
    assert row['counts']['feedback']==1 and row['counts']['action']==1
    assert row['independent_records']==1
    feedback['status']='Reviewed'
    assert headcode_register([feedback])[0]['open']==1
    feedback['status']='Closed'
    assert headcode_register([feedback])[0]['open']==0


def test_feedback_opened_from_map_keeps_filtered_return_link(env):
    app,db=env;admin=owner(app)
    _,case=submit(app,db)
    source='/planning/route-overview?type=feedback&status=Received'
    response=get(admin,'/planning/feedback/'+case['_id']+'?'+urlencode({'return_to':source}))
    assert 'Route overview' in breadcrumb(response.text)
    assert 'type=feedback&amp;status=Received' in response.text
