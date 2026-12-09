"""Request-local bulk inputs for record summaries; no stale cross-request cache."""
from collections import defaultdict
from bson import ObjectId

# The route page does not need full comments, import payloads or document text.
SUMMARY_EXCLUSIONS = {key:0 for key in (
    'history', 'comments', 'legacy_source', 'assignment_events', '_initial_milestones',
    'description', 'problem', 'evidence', 'proposal', 'control', 'sketch_url')}


def load_summary_data(db, source):
    plans={r['_id']:r for r in source if r['kind']=='plan'}
    visible_plan_ids=list(plans)
    missing={r['plan_id'] for r in source if r.get('plan_id') and r['plan_id'] not in plans}
    # Active children may still inherit geography from an archived parent.
    if missing:
        plans.update((r['_id'],r) for r in db.planning_records.find(
            {'kind':'plan','_id':{'$in':list(missing)}}, SUMMARY_EXCLUSIONS))
    children=defaultdict(list)
    for r in source:
        if r.get('plan_id') in plans: children[r['plan_id']].append(r)
    if visible_plan_ids:
        projection={key:1 for key in ('kind','plan_id','title','status','period_id','original_period_id',
            'baseline_source','owner_id','owner_email','external_owner','archived',
            'due_date','residual_impact','residual_likelihood',
            'history.before.period_id','history.after.period_id','history.after.status',
            'history.by','history.action','history.at','history.message')}
        already_loaded={r['_id'] for r in source}
        for r in db.planning_records.find({'kind':{'$in':['milestone','risk','action']},'archived':False,
                                          'plan_id':{'$in':visible_plan_ids}}, projection):
            if r['_id'] not in already_loaded: children[r['plan_id']].append(r)
    people_ids={ObjectId(r[key]) for r in source for key in ('owner_id','responsible_id','accountable_id','lead_id')
                if r.get(key) and ObjectId.is_valid(r[key])}
    return {'plans':plans, 'children':children, 'periods':list(db.planning_periods.find()),
            'lookups':{(r['kind'],r['_id']):r for r in db.planning_lookups.find(
                {'kind':{'$in':['system_model','forum']}}, {'name':1,'kind':1})},
            'people':{str(r['_id']):r['name'] for r in db.users.find({'_id':{'$in':list(people_ids)}}, {'name':1})},
            'units':{r['_id']:r for r in db.org_units.find({}, {'history':0})}}
