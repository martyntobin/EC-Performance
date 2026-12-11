from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from threading import Lock
import mongomock
from pymongo.errors import DuplicateKeyError
import pytest
from record_references import RecordReferences
from test_accounts import env, owner, get, post, ADMIN
from test_planning import create, MEMBERSHIP
from test_problem_statements import DATA


def test_atomic_unique_stable_references_and_missing_record_race(monkeypatch):
    db=mongomock.MongoClient().test
    refs=RecordReferences(db);refs.create_index()
    # MongoDB returns the value from the same atomic update. Mongomock instead
    # reads it in a separate operation, which can see another thread's increment.
    # Emulate that database guarantee while retaining concurrent application calls.
    counter_lock=Lock()
    counter_update=refs.counters.find_one_and_update
    def atomic_counter_update(*args, **kwargs):
        with counter_lock:
            return counter_update(*args, **kwargs)
    monkeypatch.setattr(refs.counters,'find_one_and_update',atomic_counter_update)
    def insert(i):
        record=refs.prepare({'_id':str(i),'kind':'risk'})
        db.planning_records.insert_one(record)
        return record['reference']
    with ThreadPoolExecutor(max_workers=8) as pool: values=list(pool.map(insert,range(60)))
    assert len(set(values))==60 and min(values)=='R0001' and max(values)=='R0060'
    assert refs.prepare({'_id':'0','kind':'risk'})['reference']==db.planning_records.find_one({'_id':'0'})['reference']
    assert refs.prepare({'_id':'p','kind':'plan'})['reference']=='P0001'
    original={'_id':'old','kind':'action','archived':True,'revision':9,'plan_id':'p','history':[{'message':'Retain'}],'comments':[{'body':'Retain'}]}
    db.planning_records.insert_one(deepcopy(original))
    with ThreadPoolExecutor(max_workers=8) as pool: results=list(pool.map(lambda _:refs.ensure(original),range(20)))
    assert len({r['reference'] for r in results})==1
    saved=db.planning_records.find_one({'_id':'old'})
    assert {k:saved[k] for k in original}==original
    with pytest.raises(DuplicateKeyError): db.planning_records.insert_one({'_id':'duplicate','reference':saved['reference']})
    assert refs.ensure({'_id':'missing','kind':'risk'})=={'_id':'missing','kind':'risk'}


def test_reference_search_and_create_paths_preserve_links(env):
    app,db=env;client=owner(app)
    p=create(client,db,'plan',title='Original',reference='P9999',**{'milestone_title':'Output','milestone_period':'2028-P13'})
    assert p['reference']=='P0001'
    detail='/planning/record/'+p['_id']
    m=create(client,db,'milestone',title='Step',plan_id=p['_id'],period_id='2028-P01',status='Not Started')
    assert m['reference'].startswith('M') and m['plan_id']==p['_id']
    response=post(client,detail+'/quick-add-milestone',{'title':'Quick step','period_id':'2028-P02','status':'Not Started'})
    assert response.status_code==303
    quick=db.planning_records.find_one({'title':'Quick step'})
    assert quick['reference']!=m['reference'] and quick['plan_id']==p['_id']
    assert post(client,detail+'/edit',{'title':'Renamed',**MEMBERSHIP,'revision':1,'reference':'P9999'}).status_code==303
    assert db.planning_records.find_one({'_id':p['_id']})['reference']==p['reference']
    html=get(client,'/planning/plan?view=all&q='+p['reference']).text
    assert 'Renamed' in html and p['reference'] in html
    assert 'Renamed' not in get(client,'/planning/plan?q='+p['reference']).text  # reference search cannot escape ownership
    assert p['reference'] in get(client,'/planning/plan/export?view=all&q='+p['reference']).text
    db.planning_records.update_one({'_id':p['_id']},{'$set':{'legacy_reference':'P-old-private'}})
    html=get(client,detail).text
    assert 'Previous system reference' not in html and 'P-old-private' not in html

    initial=db.planning_records.find_one({'title':'Output'})
    assert initial['reference']=='M0001' and initial['plan_id']==p['_id']
    source=create(client,db,'opportunity',**DATA)
    assert source['reference']=='PS0001'
    url='/planning/problem/'+source['_id']+'/create-plan'
    response=post(client,url,{'title':'Converted',**MEMBERSHIP,'source_revision':source['revision'],
                             'milestone_title':'Converted step','milestone_period':'2028-P03'})
    assert response.status_code==303
    converted=db.planning_records.find_one({'source_problem_id':source['_id']})
    step=db.planning_records.find_one({'title':'Converted step'})
    assert converted['reference']=='P0002' and step['reference'].startswith('M')
    assert len(db.planning_records.distinct('reference'))==db.planning_records.count_documents({})
    refs=RecordReferences(db)
    assert refs.prepare(converted)['reference']=='P0002'
