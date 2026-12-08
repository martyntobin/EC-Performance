from io import BytesIO
from datetime import datetime, timezone
from openpyxl import load_workbook
from test_accounts import env, owner, get, post, request_member, issue, activate
from test_planning import create, MEMBERSHIP


def test_subscriptions_export_and_permissions(env):
    app,db=env;c=owner(app)
    plan=create(c,db,'plan',title='=Literal plan title')
    other=create(c,db,'plan',title='Other system plan')
    detail='/planning/record/'+plan['_id']
    url=detail+'/edit'
    form={'title':plan['title'],**MEMBERSHIP,'subscription_fields':'1','subscribe_esip':'1','revision':1}
    assert post(c,url,form,form=detail).status_code==303
    assert post(c,url,form,form=detail).status_code==409
    assert post(c,url,{**form,'subscribe_edison365':'1','revision':2},form=detail).status_code==303
    saved=db.planning_records.find_one({'_id':plan['_id']})
    assert saved['subscribe_esip'] and saved['subscribe_edison365']
    assert b'Report subscriptions' not in get(c,detail).data
    assert b'name="subscribe_esip"' in get(c,url).data
    assert b'name="subscribe_esip"' not in get(c,'/planning/plan/new').data
    assert get(c,'/planning/plan/'+plan['_id']+'/subscription').status_code==404
    assert any('subscribe_esip' in e.get('after',{}) for e in saved['history'])

    db.planning_records.update_one({'_id':other['_id']},{'$set':{'subscribe_edison365':True}})
    milestone=create(c,db,'milestone',title='Delivery',plan_id=plan['_id'],period_id='2028-P01',status='Not Started')
    events=[
        {'at':datetime(2026,12,1,9,tzinfo=timezone.utc),'by':'system','name':'System','action':'Overdue',
         'before':{'status':'Not Started'},'after':{'status':'System Change - Overdue'},'message':'Period ended'},
        {'at':datetime(2026,12,2,23,59,tzinfo=timezone.utc),'by':'user','name':'Reviewer','action':'Updated',
         'before':{'period_id':'2027-P12'},'after':{'period_id':'2027-P13'},'message':'Supplier delay'},
        {'at':datetime(2026,12,3,0,tzinfo=timezone.utc),'by':'user','name':'Reviewer','action':'Updated',
         'before':{'title':'Before'},'after':{'title':'After'},'message':'Outside dates'},
        {'at':datetime(2026,12,2,10,tzinfo=timezone.utc),'by':'user','name':'Reviewer','action':'Updated','before':{},'after':{}},
    ]
    db.planning_records.update_one({'_id':milestone['_id']},{'$set':{'history':events,'archived':True}})
    route='/planning/subscription-reports'
    data={'system':'esip','from_date':'2026-12-01','to_date':'2026-12-02'}
    response=post(c,route,data)
    assert response.status_code==200
    book=load_workbook(BytesIO(response.data))
    assert book.sheetnames==['Plan summary','Changes']
    assert 'Delivery confidence' not in [cell.value for cell in book['Plan summary'][4]]
    assert 'Headcodes' in [cell.value for cell in book['Plan summary'][4]]
    assert book['Plan summary']['L4'].value=='Expected completion year and period'
    assert book['Plan summary']['M4'].value=='Period end date'
    assert book['Plan summary'].max_row==5
    assert book['Plan summary']['B5'].value=='=Literal plan title'
    assert book['Plan summary']['B5'].data_type=='s'
    changes=list(book['Changes'].values)[4:]
    assert len(changes)==2
    assert {r[6] for r in changes}=={'Automatic','User'}
    assert {r[11] for r in changes}=={'Supplier delay','Period ended'}
    assert all(r[2]==milestone['_id'] for r in changes)
    edison=load_workbook(BytesIO(post(c,route,{**data,'system':'edison365'}).data))
    assert edison['Plan summary'].max_row==6
    assert post(c,route,{**data,'to_date':'2026-11-01'}).status_code==400
    assert post(c,route,{**data,'system':'invalid'}).status_code==400
    assert get(app.test_client(),route).status_code in (302,303)
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    db.users.update_one({'_id':user['_id']},{'$set':{'role':'viewer'}})
    assert post(member,url,{**form,'revision':3},form=route).status_code==403
    assert post(member,route,data).status_code==200
    assert post(c,url,{**form,'subscribe_esip':'','subscribe_edison365':'1','revision':3},form=detail).status_code==303
    book=load_workbook(BytesIO(post(c,route,data).data))
    assert book['Plan summary'].max_row==4 and book['Changes'].max_row==4
