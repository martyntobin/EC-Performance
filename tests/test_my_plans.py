from test_accounts import env, owner, get, ADMIN
from test_planning import create


def test_plans_default_to_linked_user_with_toggle_and_export(env):
    app,db=env;c=owner(app)
    uid=str(db.users.find_one({'email':ADMIN})['_id'])
    for role in ('accountable_id','responsible_id','lead_id'):
        create(c,db,'plan',title='Linked '+role,**{role:uid})
    mail=create(c,db,'plan',title='Email linked plan')
    db.planning_records.update_one({'_id':mail['_id']},{'$set':{'lead_email':ADMIN}})
    create(c,db,'plan',title='Unassigned plan')
    page=get(c,'/planning/plan').data
    assert b'My plans' in page and b'Show all' in page
    assert b'Unassigned plan' not in page
    assert b'Email linked plan' in page
    for role in ('accountable_id','responsible_id','lead_id'): assert ('Linked '+role).encode() in page
    all_page=get(c,'/planning/plan?view=all&q=Unassigned').data
    assert b'Unassigned plan' in all_page and b'Show mine' in all_page
    assert b'name="view" value="all"' in all_page
    assert b'view=mine' in all_page and b'q=Unassigned' in all_page
    assert b'Unassigned plan' not in get(c,'/planning/plan/export').data
    assert b'Unassigned plan' in get(c,'/planning/plan/export?view=all').data
    assert b'Unassigned plan' not in get(c,'/planning/plan?view=mine').data
