from datetime import date
import json
import re
from html import unescape
from urllib.parse import urlencode
import pytest

from test_accounts import env, owner, get, post, ADMIN
from test_planning import create, MEMBERSHIP
from test_my_risks_actions import risk, action
from test_problem_statements import DATA
from test_route_overview import record_ids
from rail_locations import location_payload, catalogue, search_locations
from route_overview import geography, headcode_register
from performance_regions import DEFAULT_REGIONS
from reporting import reporting_data


def map_data(response):
    return json.loads(unescape(re.search(r'data-map-records="([^"]+)"', response.text)[1]))


def test_catalogue_search_and_coordinates_are_authoritative():
    assert len(catalogue())>10000
    assert search_locations('kgx')[0]['id']=='KNGX'
    assert any(r['id']=='YORK' for r in search_locations('York'))
    assert search_locations('<script>')==[] and search_locations('y')==[]
    result=location_payload({'location_mode':'catalogue','location_id':'YORK','location_latitude':'0','location_longitude':'0','location_detail':'Wrong place'})
    assert result['location_detail']=='York' and result['location_latitude']==catalogue()['YORK']['lat']
    for form in [dict(location_mode='catalogue',location_id='missing'),dict(location_mode='bad')]:
        with pytest.raises(ValueError): location_payload(form)
    for lat,lon in [('NaN','0'),('Infinity','0'),('53',''),('48','0'),('54','20')]:
        with pytest.raises(ValueError): location_payload({'location_mode':'manual','location_detail':'Test','location_latitude':lat,'location_longitude':lon})


def test_manual_locations_inherit_only_compatible_pins_and_preserve_older_forms():
    saved=location_payload({'location_mode':'manual','location_detail':'Junction','location_latitude':'53.9','location_longitude':'-1.1'})
    parent={**saved,'ldg_area':'Scotland','headcodes':['1S02']}
    inherited=geography({},parent)
    assert inherited['map_latitude']==53.9 and inherited['headcodes_display']=='1S02'
    assert geography({'location_detail':'Different unpinned place'},parent)['map_latitude'] is None
    assert geography({'ldg_area':DEFAULT_REGIONS[0]['key']},parent)['map_latitude'] is None
    assert location_payload({},saved)==saved
    moved=location_payload({'location_detail':'Changed text'},saved)
    assert moved['location_latitude'] is None and moved['location_id']==''
    assert location_payload({'location_mode':''},saved)['location_latitude'] is None
    assert location_payload({'location_mode':'manual','location_detail':'Unknown location'})['location_latitude'] is None


def test_map_search_requires_access_and_escapes_queries(env):
    app,db=env;client=owner(app)
    url='/planning/rail-locations?q=KNGX'
    assert get(app.test_client(),url).status_code==302
    response=get(client,url)
    assert response.status_code==200 and response.json['locations'][0]['id']=='KNGX'
    assert response.headers['Cache-Control']=='no-store'
    assert get(client,'/planning/rail-locations?q=%3Cscript%3E').json['locations']==[]


def test_map_excludes_actions_but_keeps_unlocated_records_and_type_toggles(env,monkeypatch):
    import planning
    monkeypatch.setattr(planning,'today',lambda:date(2026,12,9))
    app,db=env;client=owner(app)
    plan=create(client,db,'plan',title='Mapped plan',ldg_area=DEFAULT_REGIONS[2]['key'],location_mode='catalogue',location_id='YORK',headcodes='1Y16,1S02')
    linked_risk=risk(client,db,'Linked risk',plan_id=plan['_id'])
    linked_action=action(client,db,'Linked action',plan_id=plan['_id'])
    standalone=action(client,db,'Standalone action',location_mode='manual',location_detail='Manual pin',location_latitude='54',location_longitude='-1',headcodes='1E01')
    unlocated=create(client,db,'opportunity',**{**DATA,'headcodes':'1Y16','location_detail':'No known coordinates'})
    response=get(client,'/planning/route-overview')
    assert record_ids(response)=={r['_id'].encode() for r in (plan,linked_risk,unlocated)}
    assert 'data-type-count="action"' not in response.text
    assert linked_action['_id'] not in response.text and standalone['_id'] not in response.text
    data={r['id']:r for r in map_data(response)}
    for r in (plan,linked_risk): assert data[r['_id']]['lat']==catalogue()['YORK']['lat']
    assert data[unlocated['_id']]['lat'] is None
    selected=get(client,'/planning/route-overview?types_set=1&types=risk&types=action')
    assert record_ids(selected)=={linked_risk['_id'].encode()}
    assert not record_ids(get(client,'/planning/route-overview?types_set=1'))
    assert get(client,'/planning/route-overview?types_set=1&types=bad').status_code==400
    assert not record_ids(get(client,'/planning/route-overview?headcode=1E01'))
    assert not record_ids(get(client,'/planning/route-overview?type=action'))
    # Remaining kinds support client-side toggling; actions are excluded from all map data.
    assert len(map_data(selected))==3
    assert get(client,'/planning/route-records?id='+standalone['_id']).json['records']==[]
    assert standalone['title'] in get(client,'/planning/action?view=all').text
    exported={r['_id']:r for r in reporting_data(db)['records']}
    assert exported[linked_action['_id']]['map_latitude']==catalogue()['YORK']['lat']
    assert exported[plan['_id']]['performance_region'].startswith('North (')


def test_regions_are_admin_editable_revision_checked_and_keep_assignments(env):
    app,db=env;client=owner(app)
    plan=create(client,db,'plan',title='Retains region',ldg_area=DEFAULT_REGIONS[0]['key'])
    url='/planning/settings/regions'
    assert get(client,url).status_code==200
    form={'revision':'1'}
    for i,r in enumerate(DEFAULT_REGIONS): form.update({f'name_{i}':r['name'],f'boundaries_{i}':r['boundaries']})
    form.update(name_0='Southern Region',boundaries_0='London to boundary marker')
    assert post(client,url,form).status_code==303
    assert db.planning_records.find_one({'_id':plan['_id']})['ldg_area']==DEFAULT_REGIONS[0]['key']
    assert 'Southern Region (London to boundary marker)' in get(client,'/planning/record/'+plan['_id']).text
    doc=db.planning_settings.find_one({'_id':'performance-regions'})
    assert doc['revision']==2 and doc['history'][-1]['before']['values'][0]['name']=='South'
    assert post(client,url,form).status_code==409
    assert post(client,url,{**form,'revision':'2','name_0':'North'}).status_code==400
    db.users.update_one({'email':ADMIN},{'$set':{'role':'member',**MEMBERSHIP}})
    assert get(client,url).status_code==403


def test_geographic_edits_are_audited_and_source_conversion_preserves_pin(env):
    app,db=env;client=owner(app)
    source=create(client,db,'opportunity',**{**DATA,'location_mode':'catalogue','location_id':'EDINBUR','headcodes':'1S02'})
    response=post(client,'/planning/problem/'+source['_id']+'/create-plan',{'title':'Converted plan',**MEMBERSHIP,'source_revision':1})
    plan=db.planning_records.find_one({'_id':response.location.rsplit('/',1)[-1]})
    assert geography(plan)['map_latitude']==catalogue()['EDINBUR']['lat']
    url='/planning/record/'+plan['_id']+'/edit'
    assert post(client,url,{'title':plan['title'],**MEMBERSHIP,'revision':1,'location_mode':'manual','location_detail':'Updated location','location_latitude':54,'location_longitude':-1.1}).status_code==303
    saved=db.planning_records.find_one({'_id':plan['_id']})
    assert saved['history'][-1]['after']['location_latitude']==54
    assert geography(saved)['map_longitude']==-1.1


def test_headcode_register_flags_gaps_without_inventing_unrecorded_services():
    p={'_id':'p','kind':'plan','headcodes_display':'1S02, 1Y16','rag':'Red'}
    r={'_id':'r','kind':'risk','plan_id':'p','headcodes_display':'1S02','status':'Open'}
    a={'_id':'a','kind':'action','plan_id':'p','headcodes_display':'1S02','status':'Open'}
    issue={'_id':'ps','kind':'opportunity','headcodes_display':'1Y16','status':'Open'}
    closed={'_id':'closed','kind':'action','headcodes_display':'1E01','status':'Complete'}
    rows={r['headcode']:r for r in headcode_register([p,r,a,issue,closed])}
    assert set(rows)=={'1S02','1Y16','1E01'}
    assert rows['1S02']['independent_records']==1 and rows['1S02']['unplanned_issues']==0
    assert rows['1Y16']['independent_records']==2 and rows['1Y16']['unplanned_issues']==1
    assert rows['1E01']['open']==0
