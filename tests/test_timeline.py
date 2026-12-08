from datetime import date
from plan_timeline import build_timeline
from test_accounts import env, owner, get, post, request_member, issue, activate
from test_planning import create


def test_timeline_period_boundaries_and_missing_calendar():
    periods=[{'_id':'a','name':'2025/26 · P13','year':2026,'number':13,'start':'2026-03-01','end':'2026-03-31'},
             {'_id':'b','name':'2026/27 · P01','year':2027,'number':1,'start':'2026-04-01','end':'2026-04-28'}]
    records=[{'_id':'m','kind':'milestone','title':'Delivery','period_id':'b','status':'Complete','rag':'Green'},
             {'_id':'r','kind':'risk','title':'Risk','from_date':'2026-03-15','to_date':'2026-04-15','status':'Open','rag':'Red'},
             {'_id':'a','kind':'action','title':'Action','due_date':'2026-04-01','status':'Closed','rag':'Green'},
             {'_id':'missing','kind':'milestone','title':'Unknown period','period_id':'unknown','status':'Not Started'}]
    chart=build_timeline({'_id':'p','rag':'Red'},records,periods,date(2026,4,1))
    assert [y['label'] for y in chart['years']]==['2026/27']
    assert len(chart['rows'])==4 and len(chart['undated'])==1
    action=next(r for r in chart['rows'] if r['kind']=='action')
    milestone=next(r for r in chart['rows'] if r['kind']=='milestone')
    assert action['x']==milestone['x']==chart['periods'][0]['x']==chart['today_x']
    assert action['width'] < milestone['width'] and milestone['done']
    assert chart['rows'][0]['start']==date(2026,3,15)
    assert chart['calendar_gap']  # Fixture supplies only P01, not the full year.
    assert chart['rows'][0]['x'] == chart['left']
    chart=build_timeline({'_id':'p'},records,[],date(2026,4,1))
    assert chart['calendar_gap'] and len(chart['undated'])==2
    assert not build_timeline({'_id':'p'},[],periods,date(2026,4,1))['rows']


def test_plan_chart_and_comment_popup(env):
    app,db=env;c=owner(app)
    p=create(c,db,'plan',title='Timeline plan')
    create(c,db,'milestone',title='Rail period delivery',plan_id=p['_id'],period_id='2027-P13',status='Not Started')
    r=create(c,db,'risk',title='Linked risk',plan_id=p['_id'],from_date='2026-04-01',to_date='2027-03-31',inherent_impact=2,inherent_likelihood=2,residual_impact=2,residual_likelihood=2,status='Open')
    create(c,db,'action',title='Linked action',plan_id=p['_id'],due_date='2027-03-01',status='Open')
    hidden=create(c,db,'action',title='Archived action',plan_id=p['_id'],due_date='2027-03-01',status='Open')
    db.planning_records.update_one({'_id':hidden['_id']},{'$set':{'archived':True}})
    url='/planning/record/'+p['_id']
    page=get(c,url).data
    assert b'Plan timeline' in page and b'2026/27' in page and b'P13' in page
    assert b'Linked risk' in page and b'Linked action' in page and b'Archived action' not in page.split(b'<details class="plan-audit ')[0]
    assert b'Comments (0)' in page and b'name="body"' not in page
    popup=url+'/quick/notes?fragment=1'
    assert b'name="body"' in get(c,popup).data
    result=post(c,url+'/comment?fragment=1',{'revision':1,'body':'<script>private update</script>'},popup)
    assert result.status_code==200 and result.json['return_url']==url+'/quick/notes'
    saved=get(c,popup).data
    assert b'&lt;script&gt;private update&lt;/script&gt;' in saved
    assert post(c,url+'/comment?fragment=1',{'revision':1,'body':'Stale note'},popup).status_code==409
    assert len(db.planning_records.find_one({'_id':p['_id']})['comments'])==1
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert b'name="body"' not in get(member,popup).data
    assert post(member,url+'/comment?fragment=1',{'revision':2,'body':'Denied'},url).status_code==403
    assert b'Updates and comments' in get(c,'/planning/record/'+r['_id']).data


def test_late_milestone_keeps_p01_baseline():
    periods = [
        {'_id':'p01','name':'2026/27 P01','year':2027,'number':1,'start':'2026-04-01','end':'2026-04-28'},
        {'_id':'p11','name':'2026/27 P11','year':2027,'number':11,'start':'2027-01-10','end':'2027-02-06'},
    ]
    chart = build_timeline({'_id':'p'}, [
        {'_id':'m','kind':'milestone','title':'Delivery','period_id':'p11','status':'Not Started'}
    ], periods, date(2026,12,4))
    assert chart['periods'][0]['number'] == 1
    assert chart['periods'][0]['x'] == chart['left']
    assert chart['rows'][1]['x'] > chart['left'] + chart['plot'] * .75
    assert chart['rows'][1]['width'] < chart['plot'] * .1
    assert chart['today_x'] is not None
