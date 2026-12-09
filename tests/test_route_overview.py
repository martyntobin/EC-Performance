import re
import json
from html import unescape
from urllib.parse import urlencode
import pytest
from route_overview import geography, parse_headcodes, UNKNOWN_AREA
from test_accounts import env,owner,get,post,ADMIN
from test_planning import create,MEMBERSHIP
from test_problem_statements import DATA
from reporting import reporting_data


def record_ids(response):
    assert response.status_code==200,response.data.decode()
    selected={kind.decode() for kind in re.findall(rb'value="([a-z]+)" data-map-type checked',response.data)}
    data=json.loads(unescape(re.search(r'data-map-records="([^"]+)"',response.text)[1]))
    return {r['id'].encode() for r in data if r['kind'] in selected}


def test_geography_and_headcodes_are_not_guessed():
    assert parse_headcodes('1y16, 1S02; 1Y16')==['1Y16','1S02']
    for invalid in ('Edinburgh','1Y16<script>','1234'):
        with pytest.raises(ValueError): parse_headcodes(invalid)
    parent={'ldg_area':'Scotland','location_detail':'Edinburgh Waverley','headcodes':['1S02']}
    assert geography({'headcodes':['1Y16']})['route_area']==UNKNOWN_AREA
    inherited=geography({},parent)
    assert inherited['specific_location']=='Edinburgh Waverley' and inherited['headcodes_display']=='1S02'
    override=geography({'ldg_area':'Kings Cross to Stoke (South)','location_detail':'','headcodes':['1Y16']},parent)
    assert override['specific_location']=='' and override['headcodes_display']=='1Y16'
    source=geography({'problem_context':parent})
    assert source==inherited


def test_route_filters_counts_and_missing_areas(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',title='Scottish delivery',ldg_area='Scotland',location_detail='Edinburgh Waverley',headcodes='1s02, 1S04')
    risk=create(c,db,'risk',title='Dispatch capacity',plan_id=plan['_id'],from_date='2026-01-01',to_date='2028-12-31',inherent_impact=5,inherent_likelihood=5,residual_impact=4,residual_likelihood=5,status='Open')
    problem=create(c,db,'opportunity',**{**DATA,'title':'Whole route issue','ldg_area':'Whole Route','headcodes':'1Y16'})
    unmapped=create(c,db,'plan',title='Service-specific work',headcodes='1Y16')
    archived=create(c,db,'plan',title='Archived plan',ldg_area='Scotland')
    db.planning_records.update_one({'_id':archived['_id']},{'$set':{'archived':True}})
    ids=lambda *rows:{r['_id'].encode() for r in rows}
    route='/planning/route-overview'
    assert record_ids(get(c,route))==ids(plan,risk,problem,unmapped)
    assert record_ids(get(c,route+'?'+urlencode({'area':'Scotland'})))==ids(plan,risk)
    assert record_ids(get(c,route+'?'+urlencode({'area':UNKNOWN_AREA})))==ids(unmapped)
    assert record_ids(get(c,route+'?q=1s02'))==ids(plan,risk)
    assert record_ids(get(c,route+'?q=1Y16'))==ids(problem,unmapped)
    assert record_ids(get(c,route+'?q=Edinburgh&type=risk&rag=Red&status=Open'))==ids(risk)
    assert record_ids(get(c,route+'?'+urlencode({'model':'Operating Plan'})))==ids(problem)
    assert not record_ids(get(c,route+'?q=NoMatchingService'))
    db.planning_records.update_one({'_id':risk['_id']},{'$set':{'status':'Closed'}})
    assert record_ids(get(c,route+'?status=Closed'))==ids(risk)
    assert get(app.test_client(),route).status_code in (302,303)
    data={r['_id']:r for r in reporting_data(db)['records']}
    assert data[risk['_id']]['route_area']=='Scotland'
    assert data[risk['_id']]['specific_location']=='Edinburgh Waverley'
    assert data[risk['_id']]['headcodes_display']=='1S02, 1S04'


def test_geography_form_validation_conversion_and_audit(env):
    app,db=env;c=owner(app)
    source=create(c,db,'opportunity',**{**DATA,'ldg_area':'Scotland','location_detail':'Haymarket','headcodes':'1S02'})
    url='/planning/problem/'+source['_id']+'/create-plan'
    response=post(c,url,{'title':'Source plan',**MEMBERSHIP,'source_revision':1})
    assert response.status_code==303
    plan=db.planning_records.find_one({'_id':response.location.rsplit('/',1)[-1]})
    geo=geography(plan)
    assert {key:geo[key] for key in ('route_area','specific_location','headcodes_display')}=={'route_area':'Scotland','specific_location':'Haymarket','headcodes_display':'1S02'}
    assert geo['map_latitude'] is None
    edit='/planning/record/'+plan['_id']+'/edit'
    form={'revision':1,'title':plan['title'],**MEMBERSHIP,'ldg_area':'Scotland','location_detail':'Edinburgh Waverley','headcodes':'1S04, 1S06'}
    assert post(c,edit,{**form,'headcodes':'invalid'}).status_code==400
    assert post(c,edit,{**form,'ldg_area':'Made up'}).status_code==400
    assert post(c,edit,form).status_code==303
    saved=db.planning_records.find_one({'_id':plan['_id']})
    assert saved['headcodes']==['1S04','1S06']
    assert saved['history'][-1]['after']['location_detail']=='Edinburgh Waverley'
    detail=get(c,'/planning/record/'+plan['_id']).text
    assert '1S04 · ' in detail and '1S06 · ' in detail
    assert post(c,edit,{**form,'location_detail':'Stale overwrite'}).status_code==409
