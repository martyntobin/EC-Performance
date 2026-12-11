import json
import pytest
from test_accounts import env, owner, get, post
from test_planning import create, MEMBERSHIP


def setup(app, db):
    client=owner(app)
    db.users.update_one({'owner':True},{'$set':MEMBERSHIP})
    db.org_units.insert_many([
        {'_id':'other-fn','kind':'function','parent':'org-network-rail','name':'Other area','name_key':'other area','active':True},
        {'_id':'other-sub','kind':'subfunction','parent':'other-fn','name':'Other team','name_key':'other team','active':True}])
    return client


def risk(client, db, title, other=False, **extra):
    return create(client,db,'risk',title=title,from_date='2026-04-01',to_date='2027-03-31',
        inherent_impact=5,inherent_likelihood=5,residual_impact=5 if other else 1,
        residual_likelihood=5 if other else 1,status='Open',
        **({'function_id':'other-fn','subfunction_id':'other-sub'} if other else {}),**extra)


def payload(**extra):
    return {**MEMBERSHIP,'period_id':'2027-P09','summary':'Executive summary',**extra}


def test_pbr_risk_search_defaults_limits_scope_and_permissions(env):
    app,db=env;client=setup(app,db)
    local=risk(client,db,'Signal [review]')
    other=risk(client,db,'Outside business area',other=True)
    archived=risk(client,db,'Archived risk');db.planning_records.update_one({'_id':archived['_id']},{'$set':{'archived':True}})
    html=get(client,'/planning/reports').text
    assert 'value="test-fn" data-parent="org-network-rail" selected' in html
    assert 'Signal [review]' in html and 'Outside business area' not in html and 'Archived risk' not in html
    endpoint='/planning/reports/risk-options'
    assert [r['_id'] for r in get(client,endpoint).json['risks']]==[local['_id']]
    assert [r['_id'] for r in get(client,endpoint+'?q=%5Breview%5D').json['risks']]==[local['_id']]
    assert not get(client,endpoint+'?more=1').json['risks']
    assert [r['_id'] for r in get(client,endpoint+'?more=1&q='+other['reference']).json['risks']]==[other['_id']]
    assert not get(client,endpoint+'?org_id=&function_id=').json['risks']
    assert not get(client,endpoint+'?org_id=org-lner&function_id=test-fn').json['risks']
    for i in range(9): risk(client,db,'Risk '+str(i))
    result=get(client,endpoint).json
    assert len(result['risks'])==8 and result['more']
    assert all(set(r)<={'_id','title','reference','org','function','status'} for r in result['risks'])
    assert get(app.test_client(),endpoint).status_code==302
    db.users.update_one({'owner':True},{'$set':{'role':'viewer'}})
    assert get(client,endpoint).status_code==403


def test_pbr_narratives_and_external_risks_are_frozen_without_changing_scores(env):
    app,db=env;client=setup(app,db)
    local=risk(client,db,'Local green risk');other=risk(client,db,'External red risk',other=True)
    data=payload(achievement1='Delivered one',achievement4='Delivered four',planned1='Deliver next',planned2='Second plan',
                 feedback1='A question',feedback2='<script>unsafe</script>',risks=[other['_id'],local['_id']])
    response=post(client,'/planning/reports',data)
    assert response.status_code==303,response.text
    report=db.pbr_reports.find_one()
    assert report['achievements']==['Delivered one','','','Delivered four']
    assert report['planned_activities']==['Deliver next','Second plan']
    assert report['period_feedback']==['A question','<script>unsafe</script>']
    assert report['card']['risk']['total']==1 and report['card']['risk']['rag']=='Green'
    assert [r['_id'] for r in report['highlighted_risks']]==[other['_id'],local['_id']]
    assert other['_id'] not in [r['_id'] for r in report['snapshot']]
    db.planning_records.update_one({'_id':other['_id']},{'$set':{'title':'Changed later','archived':True}})
    html=get(client,response.location).text
    for label in ['3. Key actions and activities achieved','4. Key actions and activities planned','5. Feedback, questions and challenges','6. Risks','External red risk','A question','Deliver next']:
        assert label in html
    assert 'Changed later' not in html and '<script>unsafe</script>' not in html and '&lt;script&gt;unsafe&lt;/script&gt;' in html
    assert 'excluded from this area’s RAG totals' in html
    exported=get(client,response.location+'?format=csv').text
    assert exported.count('External red risk')==1 and exported.count('Local green risk')==1
    assert json.loads(get(client,response.location+'?format=json').data)['planned_activities']==report['planned_activities']
    db.pbr_reports.update_one({'_id':report['_id']},{'$unset':{'format_version':'','planned_activities':'','period_feedback':'','highlighted_risks':''}})
    legacy=get(client,response.location)
    assert legacy.status_code==200 and 'Achievements and next actions' in legacy.text and 'Delivered four' in legacy.text
    assert '4. Key actions and activities planned' not in legacy.text


@pytest.mark.parametrize('extra',[
    {'achievement5':'Too many'}, {'planned3':'Too many'}, {'feedback3':'Too many'},
    {'planned1':'x'*1501}, {'feedback1':'x'*1501}, {'achievement1':'x'*1501},
    {'risks':['a','b','c','d','e']}, {'risks':['missing']}, {'risk_references':'R-does-not-exist'},
])
def test_pbr_rejects_invalid_limits_and_selections(env,extra):
    app,db=env;client=setup(app,db)
    assert post(client,'/planning/reports',payload(**extra)).status_code==400
    assert db.pbr_reports.count_documents({})==0


def test_pbr_error_preserves_entries_and_risk_selection_and_reference_fallback(env):
    app,db=env;client=setup(app,db);other=risk(client,db,'External choice',other=True)
    data=payload(summary='',achievement4='Fourth entry kept',planned2='Plan kept',feedback2='Question kept',risks=[other['_id']])
    response=post(client,'/planning/reports',data)
    assert response.status_code==400
    for text in ('Fourth entry kept','Plan kept','Question kept','External choice'):
        assert text in response.text
    assert 'value="'+other['_id']+'" checked' in response.text
    response=post(client,'/planning/reports',payload(risk_references=other['reference'].lower()))
    assert response.status_code==303,response.text
    assert db.pbr_reports.find_one()['selected_risks']==[other['_id']]
    db.planning_records.update_one({'_id':other['_id']},{'$set':{'archived':True}})
    assert post(client,'/planning/reports',payload(risks=[other['_id']])).status_code==400
    plan=create(client,db,'plan')
    assert post(client,'/planning/reports',payload(risks=[plan['_id']])).status_code==400


def test_pbr_accepts_all_narrative_fields_at_unicode_limits(env):
    app,db=env;client=setup(app,db)
    data=payload(summary='✓'*5000)
    for prefix,maximum in [('achievement',4),('planned',2),('feedback',2)]:
        data.update({f'{prefix}{i}':'✓'*1500 for i in range(1,maximum+1)})
    response=post(client,'/planning/reports',data)
    assert response.status_code==303,response.text
    assert db.pbr_reports.find_one()['period_feedback']==['✓'*1500,'✓'*1500]
