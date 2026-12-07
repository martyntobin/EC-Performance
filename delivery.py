"""Shared delivery assurance for portal screens and reporting."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from milestone_schedule import schedule_report, baseline
from scoring import MILESTONE_RAG, SCORES, overdue_milestone, risk_rag, individual_plan

CONFIDENCES=('On track','At risk','Off track')
ATTENTION_TYPES={'overdue':'Overdue work','baseline':'Original commitment missed','slippage':'Later forecast',
                 'repeated':'Repeated date changes','blocked':'Blocked work','review':'Review due',
                 'owner':'Missing owner','milestones':'No milestones','risk':'High risk','confidence':'Delivery concern',
                 'calendar':'Missing calendar'}

def calendar_date(value):
    if isinstance(value,datetime):
        return (value.replace(tzinfo=ZoneInfo('UTC')) if value.tzinfo is None else value).astimezone(ZoneInfo('Europe/London')).date()
    if isinstance(value,date): return value
    return date.fromisoformat(value[:10]) if value else None

def milestone_delivery(m, periods, day, grace=3):
    pmap={p['_id']:p for p in periods}
    schedule=schedule_report(m,periods)
    original=pmap.get(schedule['original_period_id'])
    current=pmap.get(m.get('period_id'))
    complete=m.get('status')=='Complete'
    current_late=not complete and bool(current and day>date.fromisoformat(current['end']))
    original_late=not complete and bool(original and day>date.fromisoformat(original['end'])+timedelta(days=grace))
    slipped=(schedule['periods_moved'] or 0)>0
    repeated=schedule['period_change_count']>=2
    rag=MILESTONE_RAG.get(m.get('status'))
    if not complete:
        if overdue_milestone(m,current,day,grace) or original_late: rag='Red'
        elif slipped or repeated:
            rag=max((rag or 'Green','Amber'),key=SCORES.get)
        elif not current: rag=None
    return {**schedule,'rag':rag,'past_due':current_late,'original_commitment_missed':original_late,
            'slipped':slipped,'repeated_movement':repeated,'calendar_missing':not current}

def review_state(plan,periods,day):
    reviewed=calendar_date(plan.get('last_reviewed_at'))
    anchor=reviewed or calendar_date(plan.get('created'))
    period=next((p for p in periods if anchor and p['start']<=anchor.isoformat()<=p['end']),None)
    # One period's duration after the last explicit review (creation for an unreviewed plan).
    days=(date.fromisoformat(period['end'])-date.fromisoformat(period['start'])).days+1 if period else 28
    due=anchor+timedelta(days=days) if anchor else day
    return {'review_due':day>=due,'review_due_date':due.isoformat(),
            'last_reviewed_date':reviewed.isoformat() if reviewed else None,
            'review_state':'Review due' if day>=due else 'Reviewed' if reviewed else 'Not yet reviewed'}

def plan_delivery(plan,linked,periods,day,rules):
    children=[r for r in linked if not r.get('archived')]
    ms=[r for r in children if r['kind']=='milestone']
    assessed=[(m,milestone_delivery(m,periods,day,rules['grace_days'])) for m in ms]
    unfinished=[(m,a) for m,a in assessed if m['status']!='Complete']
    flags=[]
    def flag(code,text,record=None):
        flags.append({'code':code,'text':text,'record_id':(record or plan)['_id']})
    if not ms: flag('milestones','Add delivery milestones.')
    if not any(plan.get(k) for k in ('responsible_id','responsible_email')):
        flag('owner','Assign a responsible owner.')
    if not any(plan.get(k) for k in ('accountable_id','accountable_email')):
        flag('owner','Assign an accountable owner.')
    for m,a in unfinished:
        title=m['title']
        if a['past_due']: flag('overdue',title+': completion period has ended.',m)
        if a['original_commitment_missed']: flag('baseline',title+': original commitment missed.',m)
        if a['slipped']: flag('slippage',title+': '+str(a['periods_moved'])+' periods later than original.',m)
        if a['repeated_movement']: flag('repeated',title+': completion period changed '+str(a['period_change_count'])+' times.',m)
        if a['calendar_missing']: flag('calendar',title+': completion period unavailable.',m)
        if not any(m.get(k) for k in ('owner_id','owner_email','external_owner')): flag('owner',title+': no milestone owner.',m)
    for r in children:
        if r['kind']=='action' and r['status']!='Closed' and r.get('due_date','9999')<day.isoformat():
            flag('overdue',r['title']+': action overdue.',r)
        if r['kind']=='risk' and r['status']!='Closed' and risk_rag(r['residual_impact'],r['residual_likelihood'],rules)=='Red':
            flag('risk',r['title']+': high residual risk.',r)
        if r['kind'] in ('risk','action') and r['status']!='Closed' and not any(r.get(k) for k in ('owner_id','owner_email','external_owner')):
            flag('owner',r['title']+': no owner.',r)
    freshness=review_state(plan,periods,day)
    complete=bool(ms) and not unfinished
    if not complete and freshness['review_due']: flag('review','Review this plan with its owners.')
    if plan.get('blocker'): flag('blocked',plan['blocker'])
    if plan.get('delivery_confidence') in ('At risk','Off track'): flag('confidence','Owner confidence: '+plan['delivery_confidence']+'.')
    rag=individual_plan([{**m,'rag':a['rag']} for m,a in assessed],set())
    if not complete and plan.get('blocker') and rag!='Red': rag='Amber'
    return {**freshness,'rag':rag,'attention_flags':flags,'needs_attention':bool(flags),
        'overdue_milestones':sum(a['past_due'] for _,a in unfinished),
        'missed_original_milestones':sum(a['original_commitment_missed'] for _,a in unfinished),
        'slipped_milestones':sum(a['slipped'] for _,a in unfinished),
        'repeated_movement_milestones':sum(a['repeated_movement'] for _,a in unfinished),
        'max_periods_moved':max([a['periods_moved'] or 0 for _,a in assessed],default=0),
        'delivery_confidence':plan.get('delivery_confidence') or 'Not assessed'}
