import pytest
from werkzeug.datastructures import MultiDict

from test_accounts import env, owner, get, post
from test_planning import MEMBERSHIP, create
from test_my_risks_actions import risk, action
from test_problem_statements import DATA
from test_route_overview import record_ids
from headcodes import service_payload, stored_services, operator_metadata
from route_overview import geography
from reporting import reporting_data
from audit_display import format_history


def rows(*pairs):
    return {'headcode_rows_present':'1', 'service_headcode':[p[0] for p in pairs],
            'service_operator_id':[p[1] for p in pairs]}


PAIRS = [('1S11','org-lner'), ('1V50','org-crosscountry'), ('1S11','org-crosscountry')]


def test_mixed_operator_records_inherit_and_filter_the_same_pair(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',**rows(*PAIRS))
    linked_risk=risk(c,db,'Linked risk',plan_id=plan['_id'])
    linked_action=action(c,db,'Linked action',plan_id=plan['_id'])
    for code,op in PAIRS:
        page=get(c,f'/planning/route-overview?headcode={code}&headcode_operator={op}')
        assert record_ids(page)=={r['_id'].encode() for r in (plan,linked_risk)}
    assert record_ids(get(c,'/planning/route-overview?headcode=1V50&headcode_operator=org-lner'))==set()
    assert record_ids(get(c,'/planning/route-overview?headcode=1S11&headcode_operator=_unassigned'))==set()
    board=get(c,'/planning/route-overview').text
    assert board.count('data-operator-column=')==2
    assert board.count('data-headcode="1S11"')==2
    data={r['_id']:r for r in reporting_data(db)['records']}
    for item in (plan,linked_risk,linked_action):
        row=data[item['_id']]
        assert [(s['headcode'],s['operator_id']) for s in row['headcode_services']]==PAIRS
        assert row['headcode_operator_name']=='Multiple operators'
        assert row['headcode_operator_id']==''
        assert row['headcodes_with_operators']=='1S11 · GR, 1V50 · XC, 1S11 · XC'
    detail=get(c,'/planning/record/'+plan['_id']).text
    assert '1S11 · ' in detail and 'title="London North Eastern Railway (LNER)"' in detail


def test_edits_preserve_rows_and_audit_individual_operator_changes(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',**rows(*PAIRS))
    url='/planning/record/'+plan['_id']+'/edit'
    page=get(c,url).text
    assert page.count('value="1S11"')==2
    response=post(c,url,{'title':plan['title'],**MEMBERSHIP,'revision':1})
    assert response.status_code==303
    assert stored_services(db.planning_records.find_one({'_id':plan['_id']}))==stored_services(plan)
    changed=[('1S11','org-crosscountry'),('1V50','org-crosscountry')]
    assert post(c,url,{'title':plan['title'],**MEMBERSHIP,'revision':2,**rows(*changed)}).status_code==303
    saved=db.planning_records.find_one({'_id':plan['_id']})
    assert [(r['headcode'],r['operator_id']) for r in saved['headcode_services']]==changed
    events=format_history(saved,db)
    change=next(v for e in events for v in e['changes'] if v['label']=='Headcodes and operators' and v['before']!='Not set')
    assert change['before']=='1S11 · LNER; 1V50 · CrossCountry; 1S11 · CrossCountry'
    assert change['after']=='1S11 · CrossCountry; 1V50 · CrossCountry'
    failed=post(c,url,{'title':'',**MEMBERSHIP,'revision':3,**rows(*changed)})
    assert failed.status_code==400
    assert 'value="1S11"' in failed.text and 'value="1V50"' in failed.text
    assert failed.text.count('value="org-crosscountry" data-toc-code="XC" selected')==2
    assert db.planning_records.find_one({'_id':plan['_id']})['revision']==3


def test_legacy_records_expand_without_reassignment_or_false_audit(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',headcodes='1S11,1V50',headcode_operator_id='org-lner')
    db.planning_records.update_one({'_id':plan['_id']},{'$unset':{'headcode_services':''}})
    url='/planning/record/'+plan['_id']+'/edit'
    page=get(c,url).text
    assert 'value="1S11"' in page and 'value="1V50"' in page
    assert page.count('value="org-lner" data-toc-code="GR" selected')==2
    assert post(c,url,{'title':'Other edit',**MEMBERSHIP,'revision':1}).status_code==303
    saved=db.planning_records.find_one({'_id':plan['_id']})
    assert len(saved['headcode_services'])==2
    assert all(r['operator_id']=='org-lner' for r in saved['headcode_services'])
    assert 'headcode_services' not in saved['history'][-1]['after']


def test_problem_conversion_preserves_pairs_and_pin_inheritance(env):
    app,db=env;c=owner(app)
    source=create(c,db,'opportunity',**DATA,**rows(*PAIRS))
    url='/planning/problem/'+source['_id']+'/create-plan'
    assert get(c,url).text.count('value="1S11"')==2
    response=post(c,url,{'title':'Converted',**MEMBERSHIP,'source_revision':1})
    assert response.status_code==303
    plan=db.planning_records.find_one({'_id':response.location.rsplit('/',1)[-1]})
    assert geography(plan)['headcode_services']==source['headcode_services']
    assert geography({'headcode_services':[]},plan)['headcode_services']==source['headcode_services']
    override={'headcode_services':[{'headcode':'1E01','operator_id':'org-lner'}]}
    assert geography(override,plan)['headcode_services']==override['headcode_services']


@pytest.mark.parametrize('pairs,message',[
    ([('','org-lner')], 'one four-character'),
    ([('1S11,1E01','org-lner')], 'one four-character'),
    ([('1S11','missing')], 'valid train operator'),
    ([('1S11','org-lner')]*31, 'up to 30'),
])
def test_bad_rows_rejected(env,pairs,message):
    _,db=env
    with pytest.raises(ValueError,match=message):
        service_payload(MultiDict(rows(*pairs)),{},db.org_units)


def test_normalisation_duplicates_and_legacy_partial_updates(env):
    _,db=env
    saved=service_payload(MultiDict(rows(('1s11','org-lner'),('1S11','org-lner'),('1S11','org-crosscountry'),('',''))),{},db.org_units)
    assert len(saved['headcode_services'])==2 and saved['headcodes']==['1S11']
    assert saved['headcode_operator_id']==''
    assert service_payload(MultiDict({'headcodes':'1S11'}),saved,db.org_units)==saved
    assert service_payload(MultiDict(rows(('',''))),saved,db.org_units)['headcode_services']==[]
    assert service_payload(MultiDict(rows(('1S11',''))),{},db.org_units)['headcode_services']==[{'headcode':'1S11','operator_id':''}]
    with pytest.raises(ValueError,match='own operator field'):
        service_payload(MultiDict({'headcode_rows_present':'1','service_headcode':['1S11'],'service_operator_id':[]}),{},db.org_units)
    assert operator_metadata({'name':'LNER'})['toc_code']=='GR'
    assert operator_metadata({'name':'Custom operator'})['toc_code']==''


def test_legacy_operator_override_keeps_inherited_codes(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',**rows(('1S11','org-lner')))
    child=action(c,db,'Operator override',plan_id=plan['_id'])
    db.planning_records.update_one({'_id':child['_id']},{'$unset':{'headcode_services':''},'$set':{'headcode_operator_id':'org-crosscountry'}})
    raw=db.planning_records.find_one({'_id':child['_id']})
    assert geography(raw,plan)['headcode_services']==[{'headcode':'1S11','operator_id':'org-crosscountry'}]
    assert service_payload(MultiDict({}),raw,db.org_units)=={'headcodes':[],'headcode_operator_id':'org-crosscountry'}
    url='/planning/record/'+child['_id']+'/edit'
    # The shorter action form omits geography; an ordinary edit must retain its legacy override.
    assert post(c,url,{'title':'Updated action',**MEMBERSHIP,'revision':child['revision'],
        'status':'Open','due_date':child['due_date'],'plan_id':plan['_id']}).status_code==303
    saved=db.planning_records.find_one({'_id':child['_id']})
    assert saved['headcode_operator_id']=='org-crosscountry'
    assert geography(saved,plan)['headcode_services']==[{'headcode':'1S11','operator_id':'org-crosscountry'}]
