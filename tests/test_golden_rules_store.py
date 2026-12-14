"""Shared storage tests use isolated mongomock fixtures; no production data."""
from copy import deepcopy
from uuid import uuid4
import re
from unittest.mock import patch
import mongomock
import pytest
from pymongo.errors import AutoReconnect
from bson import BSON
from golden_rules_store import GoldenRulesStore, InvalidWorkspace, WorkspaceConflict, validate_workspace
from test_accounts import env, owner, request_member, issue, activate, get, BASE, ADMIN

TEXT = "Good morning,\nWhat Happened Yesterday?\nSunday 6 December 2026\n3 trains were a TSDB service amendment(s).\nWhat's happening today?\nMonday 7 December 2026\n"

def workspace():
    return {'format':'ec-golden-rules-workspace','version':1,
        'reports':{'version':2,'startDate':'2026-12-06','category':'results','chosen':{'lner|2026-12-07':'report-a'},'reports':[
            {'id':'report-a','rawText':TEXT,'source':{'name':'Synthetic Monday email','kind':'lner'}}]},
        'vis':{'version':1,'view':'vis','rules':{'esr':{'greenMax':0,'amberMax':3}},
            'reviews':{'drivers|2026-12-07':{'rag':'Amber','reason':'Cover reviewed in fixture','basis':'fixture'}},
            'performance':{'2026-12-06':{'t3':{'value':56.2,'target':58.2},'canc':{'value':5.4,'target':4.4},'tsdb':{'value':1,'assumed':False}}},'sessions':{}}}

@pytest.fixture
def store():
    return GoldenRulesStore(mongomock.MongoClient(tz_aware=True).gr_test)

def save(store, value=None, revision=0, uid='a', mutation=None):
    return store.save(uid,'Fixture reviewer '+uid,value or workspace(),revision,mutation or uuid4().hex)

def api_get(client):
    return get(client,'/golden-rules/api/state')

def api_save(client,value,revision=0,mutation=None,token=None):
    if token is None:
        token=api_get(client).json['csrfToken']
    return client.post('/golden-rules/api/state',base_url=BASE,headers={'Referer':BASE+'/golden-rules/','X-CSRFToken':token},json={
        'workspace':value,'baseRevision':revision,'mutationId':mutation or uuid4().hex})

def test_shared_roundtrip_is_durable_across_store_instances_and_preferences_are_personal(store):
    value=workspace();result=save(store,value)
    fresh=GoldenRulesStore(store.heads.database)
    assert fresh.state('a')==result
    other=fresh.state('b')
    assert other['workspace']['reports']['reports']==value['reports']['reports']
    assert other['workspace']['vis']['performance']==result['workspace']['vis']['performance']
    assert other['workspace']['vis']['rules']==value['vis']['rules']
    assert other['workspace']['vis']['reviews']==value['vis']['reviews']
    assert other['workspace']['reports']['chosen']==value['reports']['chosen']
    fresh.save_preferences('b',{'startDate':'2026-12-01','category':'fleet','view':'compare'})
    assert fresh.state('b')['workspace']['reports']['startDate']=='2026-12-01'
    assert fresh.state('a')['workspace']['reports']['startDate']=='2026-12-06'
    assert fresh.head()['revision']==1

def test_report_bodies_are_deduplicated_and_metadata_kept_separate(store):
    value=workspace();value['reports']['reports']*=1
    value['reports']['reports'].append({**deepcopy(value['reports']['reports'][0]),'id':'report-b'})
    save(store,value)
    assert store.bodies.count_documents({})==1
    snapshot=store.versions.find_one()
    assert len(snapshot['reports'])==2 and 'rawText' not in snapshot
    assert 'source' not in snapshot['reports'][0]
    assert len(BSON.encode(snapshot))<16*1024*1024
    assert store.bodies.find_one()['payload'].find('3 trains')>=0

def test_nr_pdf_and_esr_snapshot_metadata_survives_without_flattening(store):
    value=workspace()
    nr={'kind':'nr','name':'Synthetic readiness.pdf','momRows':[{'location':'Finsbury Park','page':3,'shifts':[{'time':'06:00–18:00','status':'Green'},{'time':'18:00–06:00','status':'Red'}],'comment':'Fixture'}],
        'nrRestrictionFields':[{'page':4,'kind':'esr','reference':'E123','line':'Up Fast','reason':'Track'}]}
    snap={'kind':'tsrdb','name':'Synthetic ESR.csv','tsrdbSnapshot':{'date':'2026-12-07','rows':[{'ref':'E123','line':'Up Fast'}],'complete':True,'scope':'fixture','dateFormat':'dmy','mode':'source','coverage':['esr']}}
    value['reports']['reports'] += [{'id':'nr-a','rawText':'NR fixture','source':nr},{'id':'esr-a','rawText':'ESR fixture','source':snap}]
    loaded=save(store,value)['workspace']['reports']['reports']
    assert loaded[1]['source']==nr and loaded[2]['source']==snap

def test_idempotent_retry_does_not_create_a_second_revision(store):
    mutation=uuid4().hex
    first=save(store,mutation=mutation)
    assert save(store,mutation=mutation)==first
    assert store.head()['revision']==1 and store.versions.count_documents({})==1
    value=workspace();value['vis']['performance']['2026-12-06']['tsdb']['value']=2
    with pytest.raises(InvalidWorkspace):save(store,value,mutation=mutation)

def test_stale_revision_cannot_overwrite_saved_changes(store):
    save(store)
    other=workspace();other['vis']['performance']['2026-12-06']['t3']['value']=99
    with pytest.raises(WorkspaceConflict):save(store,other,uid='b')
    assert store.state('a')['workspace']['vis']['performance']['2026-12-06']['t3']['value']==56.2
    assert store.head()['revision']==1

def test_atomic_pointer_prevents_partial_saves_and_history_leaks(store):
    save(store)
    value=workspace();value['reports']['reports'][0]['rawText']+='Changed source\n'
    orphan=uuid4().hex
    with patch.object(store.heads,'find_one_and_update',side_effect=AutoReconnect('fixture')):
        with pytest.raises(AutoReconnect):save(store,value,1,mutation=orphan)
    assert store.head()['revision']==1
    assert store.state('a')['workspace']['reports']['reports'][0]['rawText']==TEXT
    assert orphan not in [x['id'] for x in store.history()]
    # Retrying a staged operation activates the complete body and metadata together.
    assert save(store,value,1,mutation=orphan)['revision']==2
    assert store.state('a')['workspace']['reports']['reports'][0]['rawText'].endswith('Changed source\n')

def test_first_save_race_cannot_insert_two_heads(store):
    actual=store.heads.find_one_and_update
    def competing(*args,**kwargs):
        store.heads.insert_one({'_id':'shared','revision':1,'recent_versions':[]})
        return actual(*args,**kwargs)
    with patch.object(store.heads,'find_one_and_update',side_effect=competing):
        with pytest.raises(WorkspaceConflict):save(store)
    assert store.heads.count_documents({})==1

def test_missing_report_never_appears_as_an_empty_successful_workspace(store):
    save(store);store.bodies.delete_many({})
    with pytest.raises(RuntimeError):store.state('a')

def test_history_exposes_latest_30_committed_snapshots(store):
    for revision in range(33):save(store,revision=revision)
    history=store.history()
    assert len(history)==30 and history[0]['revision']==33 and history[-1]['revision']==4
    assert store.state('a',version=store.versions.find_one({'_id':history[-1]['id']}))['revision']==4

@pytest.mark.parametrize('alter',[
    lambda w:w['reports'].update(startDate='2026-02-30'),
    lambda w:w['reports'].update(category=[]),
    lambda w:w['reports'].update(chosen={'bad':[]}),
    lambda w:w['reports']['reports'][0].update(id='../../bad'),
    lambda w:w['vis']['performance']['2026-12-06']['tsdb'].update(value=1.5),
    lambda w:w['vis']['performance']['2026-12-06']['t3'].update(value=101),
    lambda w:w['vis']['performance']['2026-12-06']['t3'].update(target=float('nan')),
    lambda w:w['vis']['performance']['2026-12-06']['t3'].update(value=10**500),
    lambda w:w['vis']['reviews']['drivers|2026-12-07'].update(rag=[]),
    lambda w:w['vis']['reviews']['drivers|2026-12-07'].update(reason=''),
    lambda w:w['vis']['rules'].update(esr={'greenMax':4,'amberMax':3}),
    lambda w:w['vis']['rules'].update(weather={'coldAmber':-3,'coldRed':0}),
    lambda w:w['vis']['rules'].update(drivers={'locations':[]}),
    lambda w:w.update(__proto__={'bad':True}),
    lambda w:w['reports']['reports'][0].update(rawText='x'*1500000),
])
def test_invalid_input_is_rejected_before_any_write(store,alter):
    value=workspace();alter(value)
    with pytest.raises(InvalidWorkspace):save(store,value)
    assert store.head()['revision']==0 and store.bodies.count_documents({})==0

def test_removed_tsr_component_cannot_be_restored(store):
    value=workspace();value['vis']['rules']['tsr']={'greenMax':999};value['vis']['reviews']['tsr|2026-12-07']={'rag':'Green'}
    result=save(store,value)['workspace']['vis']
    assert 'tsr' not in result['rules'] and 'tsr|2026-12-07' not in result['reviews']

def test_active_members_share_data_but_viewers_are_read_only(env):
    app,db=env;admin=owner(app);member,user=request_member(app,db);activate(member,issue(admin,str(user['_id'])))
    assert api_get(member).json['canEdit'] is True
    assert api_save(member,workspace()).status_code==200
    assert api_get(admin).json['workspace']['vis']['performance']['2026-12-06']['tsdb']['value']==1
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert get(member,'/golden-rules/').status_code==200
    assert api_get(member).json['canEdit'] is False
    assert api_save(member,workspace(),1).status_code==403
    token=api_get(member).json['csrfToken']
    result=member.post('/golden-rules/api/preferences',base_url=BASE,headers={'X-CSRFToken':token,'Referer':BASE+'/golden-rules/'},json={'startDate':'2026-12-01','category':'fleet','view':'compare'})
    assert result.status_code==200
    assert api_get(member).json['workspace']['reports']['startDate']=='2026-12-01'
    assert api_get(admin).json['revision']==1
    db.users.update_one({'_id':user['_id']},{'$set':{'status':'revoked'}})
    assert api_get(member).status_code==401
    assert api_get(app.test_client()).status_code==401

def test_csrf_token_is_required_and_embedded_in_tool_index(env):
    app,_=env;admin=owner(app)
    page=get(admin,'/golden-rules/')
    token=re.search(rb'name="golden-csrf" content="([^"]+)"',page.data)[1].decode()
    failed=admin.post('/golden-rules/api/state',base_url=BASE,json={'workspace':workspace(),'baseRevision':0,'mutationId':uuid4().hex},headers={'Referer':BASE+'/golden-rules/'})
    assert failed.status_code==400
    assert api_save(admin,workspace(),token=token).status_code==200
    state=api_get(admin)
    assert state.headers['Cache-Control']=='no-store'
    assert get(admin,'/golden-rules/api/status').json['revision']==1

def test_conflict_response_contains_latest_state_and_uncommitted_history_is_private(env):
    app,db=env;admin=owner(app);assert api_save(admin,workspace()).status_code==200
    result=api_save(admin,workspace())
    assert result.status_code==409 and result.json['conflict'] is True and result.json['revision']==1
    history=get(admin,'/golden-rules/api/history').json['versions']
    assert len(history)==1
    assert get(admin,'/golden-rules/api/history/'+history[0]['id']).json['workspace']['reports']['reports'][0]['rawText']==TEXT
    assert get(admin,'/golden-rules/api/history/uncommitted-id').status_code==404
    db.golden_rules_report_bodies.delete_many({})
    assert api_get(admin).status_code==503

def test_larger_workspace_request_limit_is_scoped_to_authenticated_save(env):
    app,_=env;admin=owner(app);value=workspace();value['reports']['reports'][0]['rawText']+='x'*40000
    assert api_save(admin,value).status_code==200
    assert admin.post('/login',base_url=BASE,data={'oversized':'x'*40000}).status_code==413


def test_weather_service_exposure_is_shared_and_validated(store):
    value=workspace();value['vis']['rules']['weather']={'scotlandWeight':10}
    assert save(store,value)['workspace']['vis']['rules']['weather']['scotlandWeight']==10
    for invalid in (-1,101,'10',True):
        value['vis']['rules']['weather']['scotlandWeight']=invalid
        with pytest.raises(InvalidWorkspace):validate_workspace(value)


def test_weekly_combination_rules_save_and_red_outcomes_cannot_be_overridden(store):
    value=workspace();value['vis']['rules']['overall']={'greenWithAmber':'Green','greenWithRed':'Amber','amberWithRed':'Amber'}
    assert save(store,value)['workspace']['vis']['rules']['overall']==value['vis']['rules']['overall']
    value['vis']['rules']['overall']['amberWithRed']='Red'
    assert save(store,value,1)['workspace']['vis']['rules']['overall']['amberWithRed']=='Red'
    for bad in ({'greenWithRed':'Green'},{'redWithGreen':'Green'},{'amberWithRed':[]},[]):
        value['vis']['rules']['overall']=bad
        with pytest.raises(InvalidWorkspace):validate_workspace(value)



def test_older_tabs_preserve_new_scoring_settings_and_retries_stay_idempotent(store):
    value=workspace();value['vis']['rules']['weather']={'windAmber':40,'windRed':60,'scotlandWeight':20};value['vis']['rules']['overall']={'amberWithRed':'Red'}
    save(store,value)
    legacy=workspace();legacy['vis']['rules']['weather']={'windAmber':40,'windRed':60}
    mutation=uuid4().hex;result=save(store,legacy,1,mutation=mutation)
    assert result['workspace']['vis']['rules']['weather']['scotlandWeight']==20
    assert result['workspace']['vis']['rules']['overall']['amberWithRed']=='Red'
    newer=deepcopy(result['workspace']);newer['vis']['rules']['weather']['scotlandWeight']=30;newer['vis']['rules']['overall']['amberWithRed']='Amber'
    save(store,newer,2)
    assert save(store,legacy,1,mutation=mutation)['revision']==2
    assert store.head()['revision']==3
    assert store.state('a')['workspace']['vis']['rules']['weather']['scotlandWeight']==30
