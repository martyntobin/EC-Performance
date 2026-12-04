import base64
import re
from test_accounts import env, owner, get, post, request_member, issue, activate
from test_planning import create
from reporting import reporting_data


def test_reporting_credentials_and_scope(env):
    app,db=env;c=owner(app)
    assert get(c,'/reporting/v1/data').status_code==401
    page=post(c,'/planning/powerbi',{'action':'generate'})
    key=re.search(rb'<code>([A-Za-z0-9_-]{64})</code>',page.data)[1].decode()
    assert key not in str(db.planning_settings.find_one({'_id':'powerbi'}))
    assert key.encode() not in get(c,'/planning/powerbi').data
    headers={'Authorization':'Basic '+base64.b64encode(('powerbi:'+key).encode()).decode()}
    p=create(c,db,'plan',title='Reporting plan')
    m=create(c,db,'milestone',plan_id=p['_id'],period_id='2025-P01',status='Not Started')
    db.planning_records.update_one({'_id':p['_id']},{'$set':{'comments':[{'body':'secret comment'}],'owner_email':'private@example.com'}})
    result=c.get('/reporting/v1/data',base_url='https://planning.test',headers=headers)
    assert result.status_code==200
    assert b'secret comment' not in result.data and b'private@example.com' not in result.data and key.encode() not in result.data
    rows={r['_id']:r for r in result.json['records']}
    assert rows[m['_id']]['status']=='System Change - Overdue'
    assert rows[p['_id']]['rag']=='Red'
    # The reporting request itself never updates source records.
    db.planning_records.update_one({'_id':m['_id']},{'$set':{'status':'Not Started'}})
    reporting_data(db)
    assert db.planning_records.find_one({'_id':m['_id']})['status']=='Not Started'
    assert c.get('/reporting/v1/data',base_url='http://planning.test',headers=headers).status_code==403
    assert c.post('/reporting/v1/data',base_url='https://planning.test',headers=headers).status_code in (400,405)
    post(c,'/planning/powerbi',{'action':'generate'})
    assert c.get('/reporting/v1/data',base_url='https://planning.test',headers=headers).status_code==401
    post(c,'/planning/powerbi',{'action':'revoke'})
    assert db.planning_settings.find_one({'_id':'powerbi'})['key_hash'] is None
    member,user=request_member(app,db);activate(member,issue(c,user['_id']))
    assert get(member,'/planning/powerbi').status_code==403
