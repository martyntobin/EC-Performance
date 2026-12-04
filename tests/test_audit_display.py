from datetime import datetime, timezone
from bson import ObjectId
import mongomock
from audit_display import format_history


def test_creation_resolves_names_and_hides_empty_duplicate_fields():
    db=mongomock.MongoClient().db
    uid=ObjectId()
    db.users.insert_one({'_id':uid,'name':'Alex Smith'})
    original={'_id':'plan','kind':'plan','history':[{'action':'Created','name':'Reviewer','at':datetime(2026,7,1,10,tzinfo=timezone.utc),
       'before':{},'after':{'title':'Dispatch plan','description':'','org_id':'org-lner','org':'LNER',
       'accountable_id':str(uid),'flags':[]}}]}
    result=format_history(original,db)[0]
    assert result['summary']=='Created plan'
    assert result['at']=='01 Jul 2026 at 11:00 BST'
    assert [(r['label'],r['after']) for r in result['changes']]==[
        ('Title','Dispatch plan'),('Organisation','LNER'),('Accountable','Alex Smith')]
    assert original['history'][0]['after']['accountable_id']==str(uid)


def test_update_shows_changes_and_deleted_reference_without_raw_ids():
    db=mongomock.MongoClient().db
    db.planning_periods.insert_one({'_id':'2027-P13','name':'2026/27 P13'})
    rows=format_history({'kind':'milestone','history':[{'action':'Updated','name':'Reviewer',
        'before':{'status':'Not Started','period_id':'missing-period','description':'Old detail'},
        'after':{'status':'Complete','period_id':'2027-P13','description':''}}]},db)[0]
    assert rows['summary']=='Changed status, completion period, description'
    assert rows['changes'][0]=={'label':'Status','before':'Not Started','after':'Complete'}
    assert rows['changes'][1]['before']=='Previous period unavailable'
    assert rows['changes'][1]['after']=='2026/27 P13'
    assert rows['changes'][2]['after']=='Not set'
