from html import unescape
import re
from urllib.parse import urlencode, urlsplit, parse_qs

from test_accounts import env, owner, get, ADMIN
from test_planning import create, MEMBERSHIP
from test_my_risks_actions import risk, action
from test_problem_statements import DATA
from test_rail_maps import map_data


def map_link(response):
    return unescape(re.search(r'href="([^"]+)" data-map-toggle',response.text)[1])


def map_ids(response):
    assert response.status_code==200,response.text
    return {r['id'] for r in map_data(response)}


def test_plan_map_keeps_mine_search_business_model_and_back_navigation(env):
    app,db=env;client=owner(app);uid=str(db.users.find_one({'email':ADMIN})['_id'])
    db.planning_lookups.insert_many([{'_id':key,'kind':'system_model','name':key,'active':True} for key in ('fleet','people')])
    match=create(client,db,'plan',title='Fleet delivery',responsible_id=uid,system_model_id='fleet',location_mode='catalogue',location_id='YORK')
    other=create(client,db,'plan',title='Fleet delivery other',system_model_id='fleet',location_mode='catalogue',location_id='KNGX')
    create(client,db,'plan',title='Different title',responsible_id=uid,system_model_id='fleet')
    create(client,db,'plan',title='Fleet people',responsible_id=uid,system_model_id='people')
    wrong_business=create(client,db,'plan',title='Fleet other business',responsible_id=uid,system_model_id='fleet')
    db.planning_records.update_one({'_id':wrong_business['_id']},{'$set':{'org_id':'org-lner'}})
    risk(client,db,'Fleet risk',owner_id=uid,location_mode='catalogue',location_id='YORK')
    uri='/planning/plan?'+urlencode({**MEMBERSHIP,'q':'Fleet','system_model_id':'fleet'})
    map_url=map_link(get(client,uri));response=get(client,map_url)
    assert map_ids(response)=={match['_id']}
    assert all(r['kind']=='plan' for r in map_data(response))
    assert 'name="map" value="1"' in response.text
    back=map_link(response)
    assert parse_qs(urlsplit(back).query)==parse_qs(urlsplit(uri).query)
    show_all=unescape(re.search(r'href="([^"]+)">Show all',response.text)[1])
    assert parse_qs(urlsplit(show_all).query)['map']==['1']
    assert map_ids(get(client,show_all))=={match['_id'],other['_id']}
    details_url=unescape(re.search(r'data-records-url="([^"]+)"',response.text)[1])
    detail=get(client,details_url+'&'+urlencode([('id',match['_id']),('id',other['_id']),('return_to',map_url)]))
    assert [r['id'] for r in detail.json['records']]==[match['_id']]
    target=detail.json['records'][0]['url']
    assert parse_qs(urlsplit(target).query)['return_to']==[map_url]
    assert 'map=1' in get(client,target).text


def test_risk_map_keeps_default_open_and_additional_owner_scope(env):
    app,db=env;client=owner(app);uid=str(db.users.find_one({'email':ADMIN})['_id'])
    mine=risk(client,db,'Mine',owner_id=uid)
    shared=risk(client,db,'Shared')
    db.planning_records.update_one({'_id':shared['_id']},{'$set':{'additional_owners':[{'email':ADMIN,'name':'Reviewer'}]}})
    closed=risk(client,db,'Closed',owner_id=uid)
    db.planning_records.update_one({'_id':closed['_id']},{'$set':{'status':'Closed'}})
    other=risk(client,db,'Other')
    action(client,db,'Action',owner_id=uid)
    assert map_ids(get(client,'/planning/risk?map=1'))=={mine['_id'],shared['_id']}
    assert map_ids(get(client,'/planning/risk?map=1&status=closed'))=={closed['_id']}
    assert map_ids(get(client,'/planning/risk?map=1&view=all&status=all'))=={r['_id'] for r in (mine,shared,closed,other)}
    assert get(client,'/planning/risk?map=1&status=invalid').status_code==400


def test_problem_map_keeps_category_region_status_and_reference_search(env):
    app,db=env;client=owner(app)
    rows=[]
    for area,model in [('Scotland','People'),('Scotland','Recovery'),('Whole Route','People')]:
        rows.append(create(client,db,'opportunity',**{**DATA,'ldg_area':area,'wsm_area':model}))
    db.planning_records.update_one({'_id':rows[0]['_id']},{'$set':{'status':'Hold'}})
    url='/planning/opportunity?'+urlencode({'ldg_area':'Scotland','wsm_area':'People','status':'Hold','q':rows[0]['reference']})
    assert map_ids(get(client,map_link(get(client,url))))=={rows[0]['_id']}
    assert map_ids(get(client,'/planning/opportunity?map=1&wsm_area=Fleet'))==set()
    assert 'View records without map pins' in get(client,url+'&map=1').text


def test_maps_include_all_result_pages_but_keep_details_lazy_and_archived_scope(env):
    app,db=env;client=owner(app)
    template=create(client,db,'plan',title='Seed',location_mode='catalogue',location_id='YORK')
    copies=[{**template,'_id':'map-copy-'+str(i),'reference':'P9'+str(i).zfill(3),
        'title':'Map matching record '+str(i),'comments':[{'body':'LARGE PRIVATE COMMENT'}]} for i in range(35)]
    db.planning_records.insert_many(copies)
    url='/planning/plan?view=all&q=Map+matching&page=2'
    response=get(client,map_link(get(client,url)))
    assert len(map_ids(response))==35 and 'Map matching record' not in response.text and 'LARGE PRIVATE COMMENT' not in response.text
    assert parse_qs(urlsplit(map_link(response)).query)['page']==['2']
    db.planning_records.update_one({'_id':copies[0]['_id']},{'$set':{'archived':True}})
    archived=get(client,'/planning/plan?view=all&map=1&archived=1')
    assert map_ids(archived)=={copies[0]['_id']}
    details=unescape(re.search(r'data-records-url="([^"]+)"',archived.text)[1])
    assert get(client,details+'&id='+copies[0]['_id']).json['records'][0]['id']==copies[0]['_id']
    assert get(client,'/planning/plan/map-records?view=all&id='+copies[0]['_id']).json['records']==[]


def test_map_details_recheck_filters_permissions_and_kind(env):
    app,db=env;client=owner(app);uid=str(db.users.find_one({'email':ADMIN})['_id'])
    record=risk(client,db,'Current risk',owner_id=uid)
    uri='/planning/risk/map-records?id='+record['_id']
    assert len(get(client,uri).json['records'])==1
    db.planning_records.update_one({'_id':record['_id']},{'$set':{'status':'Closed'}})
    assert get(client,uri).json['records']==[]
    assert get(app.test_client(),uri).status_code==302
    assert get(client,'/planning/action/map-records?id='+record['_id']).status_code==404
    assert get(client,'/planning/plan/map-records').status_code==400
    assert 'data-map-toggle' not in get(client,'/planning/action').text
