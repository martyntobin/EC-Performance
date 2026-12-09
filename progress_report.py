"""A current portfolio snapshot plus explicitly dated progress, with no inferred trends."""
from collections import Counter, defaultdict
from datetime import date, datetime
from zoneinfo import ZoneInfo
from delivery import milestone_delivery, plan_delivery
from milestone_schedule import plan_completion
from route_overview import geography
from scoring import is_closed, risk_rag
from audit_display import public_actor

BUSINESS_KEYS = ('org_id', 'function_id', 'subfunction_id')


def report_business(record, plans):
    """Linked work belongs to its plan's business; standalone work uses its own."""
    source = plans.get(record.get('plan_id'), record) if record['kind'] in ('milestone','risk','action') else record
    return {key:source.get(key, '') for key in BUSINESS_KEYS}


def event_day(value):
    if isinstance(value, datetime):
        if value.tzinfo is None: value=value.replace(tzinfo=ZoneInfo('UTC'))
        return value.astimezone(ZoneInfo('Europe/London')).date()
    if isinstance(value, date): return value
    try: return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError): return None


def completed_on(record):
    """An import timestamp or an undated status snapshot is not a completion date."""
    actual=event_day(record.get('actual_completion_date'))
    dates=[actual] if actual else []
    for event in record.get('history',[]):
        if event.get('legacy_comment') or event.get('legacy_undated') or event.get('action','').startswith('Imported'):
            continue
        before,after=event.get('before') or {},event.get('after') or {}
        when=event_day(event.get('at'))
        if when and before.get('status') and before.get('status')!='Complete' and after.get('status')=='Complete':
            dates.append(when)
    return max(dates) if dates else None


def build_progress(records, periods, users, rules, day, period, mine=None, area='', business=None):
    records=[dict(r) for r in records if not r.get('archived')]
    plan_map={r['_id']:r for r in records if r['kind']=='plan'}
    names={str(u['_id']):u.get('name') or u.get('email','Unassigned') for u in users}
    def owner(r,role='owner'):
        return names.get(str(r.get(role+'_id'))) or r.get(role+'_email') or r.get('external_owner') or 'Unassigned'
    def assigned(r,roles):
        return any((mine.get('_id') and str(r.get(role+'_id'))==str(mine['_id'])) or
                   (mine.get('email') and r.get(role+'_email')==mine['email'] and not r.get(role+'_id')) for role in roles)
    owned_plans={r['_id'] for r in plan_map.values() if mine and assigned(r,('accountable','responsible','lead'))}
    scoped=[]
    for record in records:
        membership = report_business(record, plan_map)
        if any(value and membership.get(key) != value for key, value in (business or {}).items()): continue
        record.update(geography(record,plan_map.get(record.get('plan_id')) if record['kind'] not in ('plan','opportunity') else None))
        if area and record['route_area']!=area: continue
        if mine:
            own=record['_id'] in owned_plans or record.get('plan_id') in owned_plans or assigned(record,('owner',))
            if record['kind']=='risk': own=own or any(p.get('email')==mine.get('email') for p in record.get('additional_owners',[]))
            if record['kind']=='opportunity': own=own or str(record.get('created_by'))==str(mine.get('_id'))
            if not own: continue
        record['owner_name']=owner(record,'responsible' if record['kind']=='plan' else 'owner')
        scoped.append(record)
    linked=defaultdict(list)
    # Plan scoring always includes all of its active children, even if a child has another explicit area.
    for r in records:
        if r.get('plan_id'): linked[r['plan_id']].append(r)
    plans=[];milestones=[]
    for r in scoped:
        if r['kind']=='plan':
            r.update(plan_delivery(r,linked[r['_id']],periods,day,rules))
            r.update(plan_completion([m for m in linked[r['_id']] if m['kind']=='milestone'],periods))
            r['milestone_total']=sum(m['kind']=='milestone' for m in linked[r['_id']])
            r['milestone_complete']=sum(m['kind']=='milestone' and m.get('status')=='Complete' for m in linked[r['_id']])
            plans.append(r)
        elif r['kind']=='milestone':
            r.update(milestone_delivery(r,periods,day,rules['grace_days']))
            milestones.append(r)
    risks=[r for r in scoped if r['kind']=='risk' and not is_closed(r)]
    for r in risks:
        r['score']=r['residual_impact']*r['residual_likelihood']
        r['rag']=risk_rag(r['residual_impact'],r['residual_likelihood'],rules)
    risks.sort(key=lambda r:(-r['score'],r.get('reference','')))
    actions=[r for r in scoped if r['kind']=='action' and not is_closed(r)]
    overdue_actions=[r for r in actions if r.get('due_date','9999')<day.isoformat()]
    incomplete=[m for m in milestones if m['status']!='Complete']
    complete=[m for m in milestones if m['status']=='Complete']
    start,end=event_day(period['start']),event_day(period['end'])
    dated=[(m,completed_on(m)) for m in complete]
    completed_period=[m for m,d in dated if d and start<=d<=min(end,day)]
    counts=Counter(p.get('rag') or 'Not scored' for p in plans)
    priority_plans=sorted(plans,key=lambda p:({'Red':0,'Amber':1,None:2,'Green':3,'Complete':4}.get(p.get('rag'),2),
                                             -p['overdue_milestones'],-p['slipped_milestones'],p.get('reference','')))
    rag=[{'name':name,'count':counts[name],'percent':100*counts[name]/len(plans) if plans else 0,
          'class':name.lower().replace(' ','-')} for name in ('Red','Amber','Green','Not scored','Complete')]
    calendar=[p for p in periods if p['year']==period['year']]
    buckets=[]
    for p in calendar:
        work=[m for m in milestones if m.get('period_id')==p['_id']]
        buckets.append({'label':f"P{p['number']:02d}", 'total':len(work),
                        'complete':sum(m['status']=='Complete' for m in work),
                        'overdue':sum(m['status']!='Complete' and m['past_due'] for m in work),
                        'open':sum(m['status']!='Complete' and not m['past_due'] for m in work)})
    scale=max([b['total'] for b in buckets],default=1) or 1
    issues=[]
    def issue(r,text,rank,due=''):
        issues.append({'record':r,'text':text,'rank':rank,'due':due,'owner':r['owner_name']})
    for m in incomplete:
        signals=[]
        if m['past_due']: signals.append('Overdue')
        if m['original_commitment_missed']: signals.append('Original commitment missed')
        if m['slipped']: signals.append(f"{m['periods_moved']} periods later than baseline")
        if m['repeated_movement']: signals.append('Repeated date changes')
        if signals: issue(m,' · '.join(signals),0 if m['past_due'] else 2,m.get('current_period_name') or 'Not scheduled')
    for r in overdue_actions: issue(r,'Overdue action',1,r['due_date'])
    for p in plans:
        if p.get('blocker'): issue(p,p['blocker'],0,p.get('expected_completion_period') or 'Not scheduled')
    issues.sort(key=lambda i:(i['rank'],i['due'],i['record'].get('reference','')))
    changes=[]
    for r in scoped:
        for event in r.get('history',[]):
            when=event_day(event.get('at'))
            action=event.get('action','')
            if not when or not start<=when<=min(end,day) or event.get('legacy_undated') or action.startswith('Imported'):
                continue
            before,after=event.get('before') or {},event.get('after') or {}
            if action=='Updated' and before==after and not event.get('message'): continue
            if not event.get('message') and action=='Created': continue
            recorded_at=event.get('at')
            if isinstance(recorded_at,datetime):
                order=recorded_at.replace(tzinfo=ZoneInfo('UTC')).timestamp() if recorded_at.tzinfo is None else recorded_at.timestamp()
            else:
                order=datetime.combine(when,datetime.min.time(),tzinfo=ZoneInfo('UTC')).timestamp()
            changes.append({'record':r,'date':when.isoformat(),'order':order,'action':action,'by':public_actor(event.get('name','System')),
                            'note':event.get('message',''),'automatic':event.get('by')=='system'})
    changes.sort(key=lambda e:e['order'],reverse=True)
    upcoming=[]
    pmap={p['_id']:p for p in periods}
    for m in incomplete:
        due=pmap.get(m.get('period_id'),{}).get('end')
        if due and day.isoformat()<=due<=period['end']: upcoming.append(m)
    upcoming.sort(key=lambda m:m.get('period_id',''))
    return dict(plans=plans,priority_plans=priority_plans,rag=rag,milestones=milestones,complete=len(complete),completed_period=len(completed_period),
        unknown_completion_dates=sum(d is None for _,d in dated),open_milestones=len(incomplete),
        overdue_milestones=sum(m['past_due'] for m in incomplete),slipped=sum(m['slipped'] for m in incomplete),
        missed_original=sum(m['original_commitment_missed'] for m in incomplete),
        risks=risks,high_risks=sum(r['rag']=='Red' for r in risks),actions=actions,overdue_actions=len(overdue_actions),
        problem_counts=Counter(r.get('status','Open') for r in scoped if r['kind']=='opportunity'),
        issues=issues,changes=changes,buckets=buckets,scale=scale,upcoming=upcoming,
        outside_year=len(milestones)-sum(b['total'] for b in buckets),as_of=day.strftime('%d %b %Y'),
        scope=('My portfolio' if mine else 'Whole route') + (' · '+area if area else ''),period=period)
