from datetime import date, datetime, timezone
from copy import deepcopy
import re
from progress_report import build_progress, completed_on
from scoring import DEFAULT_RULES
from test_accounts import env, owner, get, post, ADMIN, BASE
from test_planning import create, MEMBERSHIP
from test_my_risks_actions import action, risk

CAL=[{'_id':'old','year':2027,'number':1,'name':'2026/27 · P01','start':'2026-04-01','end':'2026-04-28'},
     {'_id':'now','year':2027,'number':9,'name':'2026/27 · P09','start':'2026-11-15','end':'2026-12-12'},
     {'_id':'future','year':2027,'number':10,'name':'2026/27 · P10','start':'2026-12-13','end':'2027-01-09'}]
DAY=date(2026,12,8)


def test_progress_calculations_use_real_completion_dates_and_current_rules():
    plan={'_id':'p','reference':'P0001','kind':'plan','title':'A plan','created':datetime(2026,12,1),'responsible_id':'user','accountable_id':'user','ldg_area':'Scotland'}
    def milestone(rid,**values):
        return {'_id':rid,'reference':'M'+rid,'kind':'milestone','title':'Step '+rid,'plan_id':'p','status':'Not Started',
                'period_id':'old','original_period_id':'old','history':[],'owner_id':'user',**values}
    good=milestone('1',status='Complete',actual_completion_date='2026-12-02',period_id='now')
    undated=milestone('2',status='Complete',history=[{'at':datetime(2026,12,3),'action':'Imported from previous planning system','after':{'status':'Complete'}}])
    moved=milestone('3',period_id='future',history=[{'at':datetime(2026,12,5),'name':'Reviewer','action':'Updated','before':{'period_id':'old'},'after':{'period_id':'future'},'message':'Access delayed'}])
    late=milestone('4')
    closed={'_id':'a1','kind':'action','title':'Done','plan_id':'p','status':'Closed','due_date':'2020-01-01'}
    open_action={**closed,'_id':'a2','status':'Open','owner_id':'user'}
    high={'_id':'r1','kind':'risk','title':'High risk','status':'Open','plan_id':'p','residual_impact':5,'residual_likelihood':4}
    low={**high,'_id':'r2','status':'Closed'}
    records=[plan,good,undated,moved,late,closed,open_action,high,low]
    before=deepcopy(records)
    result=build_progress(records,CAL,[{'_id':'user','name':'Owner'}],DEFAULT_RULES,DAY,CAL[1])
    assert result['completed_period']==1 and result['unknown_completion_dates']==1 and result['complete']==2
    assert result['overdue_milestones']==1 and result['slipped']==1 and result['missed_original']==2
    assert result['overdue_actions']==1 and len(result['actions'])==1
    assert result['high_risks']==1 and len(result['risks'])==1
    assert next(x for x in result['rag'] if x['name']=='Red')['count']==1
    assert len(result['changes'])==1 and result['changes'][0]['note']=='Access delayed'
    assert sum(b['total'] for b in result['buckets'])==4
    assert records==before
    assert completed_on(undated) is None
    assert completed_on(milestone('5',status='Complete',history=[{'at':datetime(2026,12,5),'action':'Updated','before':{'status':'Not Started'},'after':{'status':'Complete'}}]))==date(2026,12,5)
    assert len(build_progress(records,CAL,[],DEFAULT_RULES,DAY,CAL[1],area='Scotland')['plans'])==1
    assert len(build_progress(records,CAL,[],DEFAULT_RULES,DAY,CAL[1],area='Whole Route')['plans'])==0
    assert len(build_progress(records,CAL,[],DEFAULT_RULES,DAY,CAL[1],mine={'_id':'someone-else','email':'else@example.com'})['milestones'])==0
    assert len(build_progress(records,CAL,[],DEFAULT_RULES,DAY,CAL[1],mine={'_id':'user','email':'owner@example.com'})['milestones'])==4


def test_progress_page_scope_period_print_links_and_safe_empty_view(env,monkeypatch):
    import planning
    monkeypatch.setattr(planning,'today',lambda:DAY)
    app,db=env;client=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    plan=create(client,db,'plan',title='Scotland programme',responsible_id=uid,ldg_area='Scotland')
    create(client,db,'milestone',title='Delivery outcome',plan_id=plan['_id'],period_id='2027-P01',status='Not Started')
    risk(client,db,'High risk <script>x</script>',plan_id=plan['_id'],owner_id=uid)
    action(client,db,'My action',owner_id=uid)
    uri='/planning/progress-report?period_id=2027-P09'
    result=get(client,uri)
    assert result.status_code==200
    html=result.text
    for content in ('Print / save PDF','Plan delivery position','Highest open risks','Recent changes','P0001','Scotland programme','M0001'):
        assert content in html
    assert '<script>x</script>' not in html and '&lt;script&gt;' in html
    assert '/planning/progress-report' in get(client,'/workspace').text
    assert get(client,uri+'&view=mine&area=Scotland').status_code==200
    assert 'No plans in this scope.' in get(client,uri+'&area=Whole+Route').text
    assert get(client,uri+'&view=bogus').status_code==400
    assert get(client,uri+'&area=bogus').status_code==400
    assert get(client,'/planning/progress-report?period_id=missing').status_code==400
    assert get(app.test_client(),uri).status_code==302
    assert 'data-print-report' in html


def test_unused_business_filters_hide_until_used_but_forms_keep_every_choice(env):
    app,db=env;client=owner(app)
    path='/planning/plan?view=all'
    html=get(client,path).text
    filters=re.search(r'<form class="scope-filters".*?</form>',html,re.S)[0]
    assert 'value="org-lner"' not in filters and 'value="test-fn"' not in filters
    form=get(client,'/planning/plan/new').text
    assert 'value="org-lner"' in form and 'value="test-fn"' in form and 'value="test-sub"' in form
    risk(client,db,'Uses the business hierarchy')
    filters=re.search(r'<form class="scope-filters".*?</form>',get(client,path).text,re.S)[0]
    for key in ('org-network-rail','test-fn','test-sub'): assert 'value="'+key+'"' in filters
    assert 'value="org-lner"' not in filters
    db.planning_records.update_many({}, {'$set':{'archived':True}})
    filters=re.search(r'<form class="scope-filters".*?</form>',get(client,path).text,re.S)[0]
    assert 'value="test-fn"' not in filters


def test_latest_same_day_change_and_recompleted_milestone_date():
    r={'_id':'m','kind':'milestone','title':'Reopened work','status':'Complete','period_id':'now','original_period_id':'old',
       'actual_completion_date':'2026-04-05','history':[
        {'at':datetime(2026,12,5,8,tzinfo=timezone.utc),'action':'Updated','name':'Owner','before':{'status':'Complete'},'after':{'status':'Not Started'},'message':'Reopened'},
        {'at':datetime(2026,12,5,15,tzinfo=timezone.utc),'action':'Updated','name':'Owner','before':{'status':'Not Started'},'after':{'status':'Complete'},'message':'Completed again'}]}
    result=build_progress([r],CAL,[],DEFAULT_RULES,DAY,CAL[1])
    assert completed_on(r)==date(2026,12,5)
    assert result['completed_period']==1
    assert [e['note'] for e in result['changes']]==['Completed again','Reopened']


def test_business_scope_includes_whole_plans_and_independent_work():
    plan={'_id':'p','kind':'plan','title':'Business plan',**MEMBERSHIP}
    other={**plan,'_id':'other','subfunction_id':'other-sub'}
    milestone={'_id':'m','kind':'milestone','title':'Shared delivery','plan_id':'p','status':'Not Started',
               'period_id':'old','original_period_id':'old','org_id':'different-business'}
    risk={'_id':'r','kind':'risk','title':'Linked risk','plan_id':'p','status':'Open',
          'residual_impact':2,'residual_likelihood':2,'org_id':'different-business'}
    action={'_id':'a','kind':'action','title':'Linked action','plan_id':'p','status':'Open','due_date':'2020-01-01'}
    standalone={**action,**MEMBERSHIP,'_id':'solo','plan_id':''}
    excluded={**standalone,'_id':'outside','org_id':'elsewhere'}
    problem={'_id':'ps','kind':'opportunity','title':'Business problem','status':'Open',**MEMBERSHIP}
    records=[plan,other,milestone,risk,action,standalone,excluded,problem]
    before=deepcopy(records)
    result=build_progress(records,CAL,[],DEFAULT_RULES,DAY,CAL[1],business=MEMBERSHIP)
    assert [p['_id'] for p in result['plans']]==['p']
    assert [m['_id'] for m in result['milestones']]==['m']
    assert result['plans'][0]['overdue_milestones']==1
    assert [r['_id'] for r in result['risks']]==['r']
    assert {a['_id'] for a in result['actions']}=={'a','solo'}
    assert result['overdue_actions']==2 and result['problem_counts']=={'Open':1}
    assert sum(b['total'] for b in result['buckets'])==1
    assert len(build_progress(records,CAL,[],DEFAULT_RULES,DAY,CAL[1],business={'org_id':MEMBERSHIP['org_id']})['plans'])==2
    assert records==before


def test_report_defaults_to_profile_business_area_and_can_clear_or_change(env):
    app,db=env;client=owner(app)
    db.users.update_one({'email':ADMIN},{'$set':MEMBERSHIP})
    db.org_units.insert_many([
        {'_id':'second-sub','kind':'subfunction','parent':'test-fn','name':'Second team','name_key':'second team','active':True,'revision':1},
        {'_id':'other-fn','kind':'function','parent':'org-lner','name':'Fleet','name_key':'fleet','active':True,'revision':1},
        {'_id':'other-sub','kind':'subfunction','parent':'other-fn','name':'Azuma','name_key':'azuma','active':True,'revision':1}])
    create(client,db,'plan',title='Default business plan')
    create(client,db,'plan',title='Same area second team',subfunction_id='second-sub')
    create(client,db,'plan',title='Different business plan',org_id='org-lner',function_id='other-fn',subfunction_id='other-sub')
    uri='/planning/progress-report?period_id=2027-P09'
    html=get(client,uri).text
    assert 'Default business plan' in html and 'Same area second team' in html
    assert 'Different business plan' not in html
    assert '<h2>Network Rail / Operations</h2>' in html
    assert 'value="test-fn" data-parent="org-network-rail" selected' in html
    assert 'value="test-sub" data-parent="test-fn" selected' not in html
    assert 'value="org-avanti-west-coast"' not in html
    clear=re.search(r'href="([^"]+)">Clear filters',html)[1].replace('&amp;','&')
    assert 'Different business plan' in get(client,clear).text
    assert '<h2>All businesses</h2>' in get(client,clear).text
    selected=get(client,uri+'&org_id=org-lner&function_id=other-fn&subfunction_id=other-sub').text
    assert 'Different business plan' in selected and 'Default business plan' not in selected
    assert '<h2>LNER / Fleet / Azuma</h2>' in selected
    sub=get(client,uri+'&org_id=org-network-rail&function_id=test-fn&subfunction_id=test-sub').text
    assert 'Default business plan' in sub and 'Same area second team' not in sub
    for args in ('org_id=missing','org_id=org-lner&function_id=test-fn','function_id=test-fn',
                 'org_id=org-network-rail&function_id=test-fn&subfunction_id=other-sub'):
        assert get(client,uri+'&'+args).status_code==400
    # Viewing another business never changes the saved account defaults.
    user=db.users.find_one({'email':ADMIN})
    assert all(user[key]==value for key,value in MEMBERSHIP.items())
