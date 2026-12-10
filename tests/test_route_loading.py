from collections import Counter
from datetime import date, datetime, timezone
from urllib.parse import urlencode
from unittest.mock import patch
from mongomock.collection import Collection

from test_accounts import env, owner, get, post, ADMIN
from test_planning import MEMBERSHIP, create
from test_my_risks_actions import risk, action
from test_problem_statements import DATA
from test_rail_maps import map_data
from test_route_overview import record_ids
from reporting import reporting_data
from audit_display import format_history


def test_route_load_is_bounded_and_records_only_load_on_request(env, monkeypatch):
    import planning
    monkeypatch.setattr(planning,'today',lambda:date(2026,12,9))
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    def add(n):
        base={**MEMBERSHIP,'kind':'plan','archived':False,'revision':1,'created':datetime(2026,12,9,tzinfo=timezone.utc),
              'responsible_id':uid,'headcodes':['1Y16'],'headcode_operator_id':'org-lner'}
        db.planning_records.insert_many([{**base,'_id':f'p{i}','reference':f'P{i:04d}','title':f'Detail fetched only after click {i}',
                                         'comments':[{'body':'Large comment '*1000}], 'history':[]} for i in range(n)])
    add(100)
    reads=Counter();original=Collection.find
    def counted(collection,*args,**kwargs):
        reads[collection.name]+=1
        return original(collection,*args,**kwargs)
    with patch.object(Collection,'find',counted): response=get(c,'/planning/route-overview')
    assert len(map_data(response))==100
    assert sum(reads.values())<40,reads
    assert 'Detail fetched only after click' not in response.text
    assert 'Large comment' not in response.text
    assert 'data-operator-column="org-lner"' in response.text
    assert 'data-operator-column="org-network-rail"' not in response.text
    uri='/planning/route-records?'+urlencode({'id':'p1','return_to':'/planning/route-overview?headcode=1Y16'})
    details=get(c,uri)
    assert [r['title'] for r in details.json['records']]==['Detail fetched only after click 1']
    assert 'return_to=' in details.json['records'][0]['url']
    assert details.headers['Cache-Control']=='no-store'
    assert 'comments' not in details.json['records'][0]
    assert get(app.test_client(),uri).status_code==302
    assert get(c,'/planning/route-records').status_code==400
    assert get(c,'/planning/route-records?'+urlencode([('id',f'p{i}') for i in range(26)])).status_code==400
    db.planning_records.update_one({'_id':'p1'},{'$set':{'archived':True}})
    assert get(c,uri).json['records']==[]


def test_batch_details_match_existing_calculations_and_reflect_edits(env,monkeypatch):
    import planning
    monkeypatch.setattr(planning,'today',lambda:date(2026,12,9))
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    plan=create(c,db,'plan',title='Moved milestones',responsible_id=uid,headcodes='1Y16',headcode_operator_id='org-lner',location_mode='catalogue',location_id='YORK')
    m=create(c,db,'milestone',plan_id=plan['_id'],period_id='2027-P13',status='Started On-Track')
    history=[{'at':datetime(2026,12,1,tzinfo=timezone.utc),'by':'system','action':'Overdue','after':{'status':'System Change - Overdue'},'message':'Completion period original reason'},
             {'before':{'period_id':'2027-P01'},'after':{'period_id':'2027-P12'},'message':'Moved'},
             {'before':{'period_id':'2027-P12'},'after':{'period_id':'2027-P13'},'message':'Moved again'}]
    db.planning_records.update_one({'_id':m['_id']},{'$set':{'original_period_id':'2027-P01','status':'System Change - Overdue','history':history}})
    r=risk(c,db,'Risk',plan_id=plan['_id'],owner_id=uid)
    a=action(c,db,'Action',plan_id=plan['_id'],owner_id=uid)
    ids=[plan['_id'],r['_id'],a['_id']]
    uri='/planning/route-records?'+urlencode([('id',i) for i in ids])
    batched=get(c,uri).json
    assert [item['id'] for item in batched['records']]==[plan['_id'],r['_id']]
    with monkeypatch.context() as scoped:
        scoped.setattr(planning,'load_summary_data',lambda *_:None)
        assert get(c,uri).json==batched
    assert batched['records'][0]['rag']=='Red'
    db.users.update_one({'email':ADMIN},{'$set':{'name':'Updated owner'}})
    db.planning_records.update_one({'_id':m['_id']},{'$set':{'status':'Complete'}})
    fresh=get(c,uri).json
    assert fresh['records'][0]['rag']=='Complete' and fresh['records'][0]['owner']=='Updated owner'
    # Archived parent remains available for inherited geography but is not displayed itself.
    db.planning_records.update_one({'_id':plan['_id']},{'$set':{'archived':True}})
    data={r['id']:r for r in map_data(get(c,'/planning/route-overview'))}
    assert plan['_id'] not in data and a['_id'] not in data and data[r['_id']]['lat']==53.958279


def test_headcode_operators_are_explicit_inherited_audited_and_separate(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',title='LNER service',headcodes='1Y16',headcode_operator_id='org-lner')
    linked=risk(c,db,'Inherited service',plan_id=plan['_id'])
    separate=action(c,db,'Other operator same headcode',headcodes='1Y16',headcode_operator_id='org-crosscountry')
    unassigned=action(c,db,'Operator unknown',headcodes='1Y16')
    response=get(c,'/planning/route-overview')
    assert response.text.count('data-operator-column=')==1
    board=response.text.split('<details class="headcode-register">',1)[1]
    assert separate['_id'] not in board and unassigned['_id'] not in board
    assert plan['_id'] in board and linked['_id'] in board
    filtered=get(c,'/planning/route-overview?headcode=1Y16&headcode_operator=org-lner')
    assert record_ids(filtered)=={r['_id'].encode() for r in (plan,linked)}
    assert not record_ids(get(c,'/planning/route-overview?headcode=1Y16&headcode_operator=_unassigned'))
    data={r['_id']:r for r in reporting_data(db)['records']}
    assert data[linked['_id']]['headcode_operator_name']=='LNER'
    url='/planning/record/'+plan['_id']+'/edit'
    assert post(c,url,{'title':plan['title'],**MEMBERSHIP,'revision':1,'headcodes':'1Y16','headcode_operator_id':'missing'}).status_code==400
    assert post(c,url,{'title':plan['title'],**MEMBERSHIP,'revision':1,'headcodes':'1Y16','headcode_operator_id':'org-crosscountry'}).status_code==303
    history=format_history(db.planning_records.find_one({'_id':plan['_id']}),db)
    assert any(change['label']=='Headcodes and operators' and change['after']=='1Y16 · CrossCountry' for e in history for change in e['changes'])
    source=create(c,db,'opportunity',**{**DATA,'headcodes':'1S02','headcode_operator_id':'org-lner'})
    converted=post(c,'/planning/problem/'+source['_id']+'/create-plan',{'title':'Converted',**MEMBERSHIP,'source_revision':1})
    saved=db.planning_records.find_one({'_id':converted.location.rsplit('/',1)[-1]})
    assert saved['problem_context']['headcode_operator_id']=='org-lner'
    assert reporting_data(db)['records']
