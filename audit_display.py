"""Human-readable presentation of the original, unchanged audit events."""
from datetime import datetime
from zoneinfo import ZoneInfo
from bson import ObjectId

LABELS = {'location_mode':'Location method','location_id':'Rail location code','location_latitude':'Latitude','location_longitude':'Longitude','location_source':'Location source',
    'progress_summary':'Progress','next_step':'Next step','blocker':'Blocker / decision needed','delivery_confidence':'Delivery confidence','last_review_period_id':'Review period',
    'subscribe_esip':'e-SIP subscription','subscribe_edison365':'edison.365 subscription',
    'org':'Organisation','org_id':'Organisation','function':'Function','function_id':'Function',
    'subfunction':'Sub-function','subfunction_id':'Sub-function','sketch_url':'Supporting document',
    'accountable_id':'Accountable','responsible_id':'Responsible','lead_id':'Performance lead','owner_id':'Owner',
    'accountable_email':'Accountable','responsible_email':'Responsible','lead_email':'Performance lead','owner_email':'Owner',
    'period_id':'Completion period','system_model_id':'System Performance Model','plan_id':'Linked plan',
    'source_feedback_reference':'Source feedback',
    'source_problem_id':'Source problem statement','forum_id':'Forum','wsm_area':'Whole System Performance Model Category',
    'ldg_area':'Performance Region','location_detail':'Specific location','headcodes':'Headcodes','headcode_operator_id':'Headcode operator','headcode_services':'Headcodes and operators','source_organisation':'Organisation','t3_impact':'Time to 3 impact',
    'reputation_impact':'Reputational and stakeholder impact','flags':'Plan flags','due_date':'Due date','original_period_id':'Original completion period',
}
EMPTY = (None, '', [], {})


def public_actor(name):
    return {'Previous portal — author not supplied': 'Author not supplied',
            'System (previous portal)': 'System', 'Legacy import': 'Data import'}.get(name, name)


def _format_record_history(record, db):
    cache = {}
    def lookup(collection, value, fallback, label='name'):
        key = (collection, str(value), label)
        if key not in cache:
            identity = ObjectId(value) if collection=='users' and ObjectId.is_valid(str(value)) else value
            found = db[collection].find_one({'_id':identity}, {label:1})
            cache[key] = found.get(label, fallback) if found else fallback
        return cache[key]

    def display(key, value, snapshot):
        if value in EMPTY: return 'Not set'
        if key == 'status' and record.get('kind') == 'action' and value in ('Closed', 'Completed'):
            return 'Complete'
        if key in ('org_id','function_id','subfunction_id','headcode_operator_id'):
            name = key[:-3]
            return snapshot.get(name) or lookup('org_units',value,'Previous selection unavailable')
        if key in ('owner_id','accountable_id','responsible_id','lead_id'):
            return lookup('users',value,snapshot.get(key[:-3]+'_email') or 'Previous person unavailable')
        if key in ('period_id','original_period_id','last_review_period_id'): return lookup('planning_periods',value,'Previous period unavailable')
        if key in ('plan_id','source_problem_id'): return lookup('planning_records',value,'Record unavailable','reference')
        if key in ('system_model_id','forum_id'): return lookup('planning_lookups',value,'Previous selection unavailable')
        if key=='flags': return ', '.join(lookup('planning_lookups',v,'Previous flag unavailable') for v in value)
        if isinstance(value,bool): return 'Yes' if value else 'No'
        if key=='headcodes': return ', '.join(value)
        if key=='headcode_services':
            return '; '.join(row['headcode']+' · '+(lookup('org_units',row['operator_id'],'Previous operator unavailable')
                if row.get('operator_id') else 'Operator not specified') for row in value)
        if isinstance(value,(dict,list)): return 'Recorded'
        if key.endswith('_date') or key=='date_raised':
            try: return datetime.fromisoformat(value).strftime('%d %b %Y')
            except (ValueError,TypeError): pass
        return str(value)

    events=[]
    for event in reversed(record.get('history',[])):
        before,after = event.get('before') or {},event.get('after') or {}
        keys = list(dict.fromkeys([*after,*before]))
        created = event.get('action','').startswith('Created')
        changes=[]
        for key in keys:
            if key in ('source_feedback_id', 'source_meeting_id', 'source_meeting_reference', 'source_meeting_agenda_id'): continue
            old,new=before.get(key),after.get(key)
            if old==new or (old in EMPTY and new in EMPTY): continue
            if key in ('headcodes','headcode_operator_id') and 'headcode_services' in keys: continue
            if key in ('org_id','function_id','subfunction_id') and key[:-3] in keys: continue
            if key.endswith('_email') and key[:-6]+'_id' in keys:
                idkey=key[:-6]+'_id'
                if before.get(idkey) or after.get(idkey): continue
            if key.startswith('_') or key in ('revision','updated','assignment_events','baseline_source','closed_at','closed_by','closure_comment'): continue
            changes.append({'label':LABELS.get(key,key.replace('_',' ').capitalize()),
                            'before':display(key,old,before), 'after':display(key,new,after)})
        action=event.get('action','Updated')
        message=event.get('message','')
        if action == 'Imported from previous planning system':
            action = 'Record imported'
            message = ('Import time is not the original creation or last review date. '
                       'Source values are retained. Earlier change dates and reasons were not supplied.')
        summary = ('Created ' + ('problem statement' if record.get('kind')=='opportunity' else record.get('kind','record'))) if created else action
        if action=='Updated' and changes:
            summary='Changed '+', '.join(c['label'].lower() for c in changes[:3])
            if len(changes)>3: summary+=' and '+str(len(changes)-3)+' other fields'
        at=event.get('at')
        if at:
            if at.tzinfo is None: at=at.replace(tzinfo=ZoneInfo('UTC'))
            at=at.astimezone(ZoneInfo('Europe/London')).strftime('%d %b %Y at %H:%M %Z')
        if event.get('legacy_undated'): at='Original date not supplied'
        label = ('Problem statement' if record.get('kind')=='opportunity' else record.get('kind','Record').capitalize())+' · '+record.get('title','Untitled')
        if record.get('reference'): label = record['reference'] + ' · ' + label
        events.append({'actor_type':'Automatic' if event.get('by')=='system' else 'Imported' if event.get('legacy_comment') else 'User','action':action, 'sort_at':event.get('at').replace(tzinfo=ZoneInfo('UTC')).timestamp() if event.get('at') else 0,'record_label':label,'record_id':record.get('_id'), 'record_reference':record.get('reference',''), 'summary':summary,'name':public_actor(event.get('name','System')),'at':at,
                       'message':message,'created':created,'changes':changes})
    return events


def format_history(record, db):
    events = _format_record_history(record, db)
    if record.get('kind') == 'plan':
        rid = record['_id']
        related = db.planning_records.find({'_id':{'$ne':rid}, '$or':[
            {'plan_id':rid},{'history.before.plan_id':rid},{'history.after.plan_id':rid}]})
        for child in related:
            linked = child.get('plan_id')
            selected = []
            for event in reversed(child.get('history',[])):
                before,after=event.get('before') or {},event.get('after') or {}
                if rid in (linked,before.get('plan_id'),after.get('plan_id')):
                    selected.append(event)
                if 'plan_id' in before: linked=before['plan_id']
            child['history']=list(reversed(selected))
            events.extend(_format_record_history(child,db))
    return sorted(events,key=lambda e:e['sort_at'],reverse=True)
