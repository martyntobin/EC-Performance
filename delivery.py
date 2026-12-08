"""Shared delivery assurance for portal screens and reporting."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo
from milestone_schedule import schedule_report, baseline
from scoring import MILESTONE_RAG, SCORES, OVERDUE, overdue_milestone, risk_rag, individual_plan

ATTENTION_TYPES={'overdue':'Overdue work','baseline':'Original commitment missed','slippage':'Later forecast',
                 'repeated':'Repeated date changes','blocked':'Blocked work','review':'Review due',
                 'owner':'Missing owner','milestones':'No milestones','risk':'High risk',
                 'calendar':'Missing calendar'}

def display_date(value):
    return calendar_date(value).strftime('%d %b %Y')

def overdue_reason(period, grace):
    end=date.fromisoformat(period['end'])
    deadline=end+timedelta(days=grace)
    return (f"Completion period {period.get('name',period.get('_id',''))} ended on {display_date(end)}. "
            f"The {grace}-day grace period ended on {display_date(deadline)}. "
            f"The milestone was not Complete, so it became eligible for automatic overdue status from {display_date(deadline+timedelta(days=1))}.")

def risk_explanation(record, rules):
    impact,likelihood=record['residual_impact'],record['residual_likelihood']
    return (f"Residual impact {impact} × likelihood {likelihood} = {impact*likelihood}. "
            f"Red starts at {rules['risk_red_min']}; Amber starts at {rules['risk_amber_min']}; lower scores are Green. "
            + ('This risk is Closed; its residual score remains visible but it is excluded from the open-risk roll-up.' if record.get('status')=='Closed' else ''))

def action_explanation(record, day):
    if record['status']=='Closed': return 'Green because this action is Closed; its due date no longer makes it overdue.'
    due=record['due_date']
    if due<day.isoformat():
        return f"Red because this action is still {record['status']} and its due date, {display_date(due)}, has passed (checked on {display_date(day)})."
    return f"Green because this action is still {record['status']} and its due date, {display_date(due)}, has not passed (checked on {display_date(day)})."

def rollup_explanation(card, category):
    entry=card[category]
    rules=card['rules']
    if category=='overall':
        if entry['rag'] is None: return 'Not scored because these categories have no score: '+', '.join(entry.get('missing',[]))+'.'
        parts=', '.join(f"{label} {card[key]['rag']} ({entry['weights'][label]*100:.1f}%)" for label,key in [('Plans','plan'),('Risks','risk'),('Actions','action')])
        return f"{parts}. Green = 1, Amber = 2, Red = 3. Weighted score {entry['raw']:.2f}, rounded to the nearest whole score (halves upwards), gives {entry['rag']}."
    if not entry['total']: return f"Not scored because no {category} records are included in this snapshot."
    if category=='action': return f"{entry['late']} of {entry['total']} actions are open and past their due date as at {display_date(card['as_of'])}. Any overdue action makes this roll-up Red; otherwise it is Green."
    counts=entry['counts']; total=entry['total']
    red=counts['Red']*100/total
    amber=(counts['Amber']+(counts['Red'] if category=='plan' else 0))*100/total
    return (f"{counts['Red']} Red, {counts['Amber']} Amber and {counts['Green']} Green out of {total} scored {'milestones' if category=='plan' else 'open risks'}. "
            f"Red share {red:.1f}% must exceed {rules[category+'_red_pct']}% for Red. "
            f"Otherwise {'Red plus Amber' if category=='plan' else 'Amber'} share {amber:.1f}% must exceed {rules[category+'_amber_pct']}% for Amber; otherwise Green.")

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
    status_reason=''
    if m.get('status')==OVERDUE:
        # A reschedule does not clear a recorded overdue status. Explain the
        # original system decision rather than blaming a future forecast.
        event=next((e for e in reversed(m.get('history',[])) if e.get('by')=='system' and not e.get('action','').startswith('Imported') and e.get('after',{}).get('status')==OVERDUE),None)
        event_day=calendar_date(event.get('at')) if event else None
        period_id=m.get('period_id')
        if event:
            for change in reversed(m.get('history',[])):
                if change is event: break
                if 'period_id' in change.get('before',{}): period_id=change['before']['period_id']
        prior=pmap.get(period_id)
        if event and event.get('message','').startswith('Completion period '):
            status_reason=event['message']
        elif prior and (not event_day or event_day>date.fromisoformat(prior['end'])):
            status_reason=(f"Completion period {prior.get('name',period_id)} ended on {display_date(prior['end'])}. "
                           "The system marked it overdue because it was not Complete after the grace period.")
        else:
            status_reason='The system marked this milestone overdue because it was not Complete after its completion period and grace period ended.'
        if event_day: status_reason+=f" Automatic status recorded on {display_date(event_day)}."
        if current and not overdue_milestone(m,current,day,grace):
            status_reason+=f" The current forecast is {current.get('name',current['_id'])}, ending {display_date(current['end'])}; the recorded overdue status remains until it is updated."
    reasons=[]
    if complete:
        reasons=['Green because this milestone is Complete. Historical date movements do not create an active overdue rating.']
    else:
        if overdue_milestone(m,current,day,grace): reasons.append(overdue_reason(current,grace))
        if original_late:
            reasons.append(f"Original commitment {original.get('name',original['_id'])} ended on {display_date(original['end'])}; its {grace}-day grace period has also passed while the milestone remains incomplete. Moving the forecast does not clear that missed commitment.")
        if m.get('status')==OVERDUE and not overdue_milestone(m,current,day,grace): reasons.append(status_reason)
        if m.get('status') in ('Started - Major Issue','Started - Minor Issue','Delayed'):
            reasons.append(f"Recorded status {m['status']} is rated {MILESTONE_RAG[m['status']] }.")
        if slipped:
            reasons.append(f"Current forecast {current.get('name',current['_id'])} is {schedule['periods_moved']} rail periods later than original {original.get('name',original['_id'])}; this sets a minimum Amber rating.")
        if repeated: reasons.append(f"The completion period has changed {schedule['period_change_count']} times; two or more moves set a minimum Amber rating.")
        if not current: reasons.append('The completion period is missing from the calendar; a reliable due-date assessment is unavailable.')
        if not reasons: reasons.append(f"Recorded status {m.get('status')} is rated Green; no overdue commitment, later forecast or repeated date movement raises it.")
        reasons.insert(0,f"{rag or 'Not scored'} as at {display_date(day)}.")
    return {**schedule,'rag':rag,'past_due':current_late,'original_commitment_missed':original_late,
            'slipped':slipped,'repeated_movement':repeated,'calendar_missing':not current,
            'rag_explanation':' '.join(reasons),'status_explanation':status_reason}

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
    rag=individual_plan([{**m,'rag':a['rag']} for m,a in assessed],set())
    if not complete and plan.get('blocker') and rag!='Red': rag='Amber'
    if complete:
        reason=f"Complete because all {len(ms)} active milestones are Complete."
    elif rag is None:
        reason='Not scored because no active milestones have been added.' if not ms else 'Not scored because all unfinished milestones are Not Started and have no adverse schedule flags.'
    else:
        parts=[]
        drivers=[(m,a) for m,a in unfinished if a['rag']==rag and rag!='Green']
        for m,a in drivers[:3]: parts.append(f"{m['title']}: {a['rag_explanation']}")
        if len(drivers)>3: parts.append(f"{len(drivers)-3} further milestones also have this rating.")
        if rag=='Amber' and any(a['calendar_missing'] for _,a in unfinished):
            parts.append('At least one unfinished milestone has no valid completion period; this requires an Amber rating unless another milestone is Red.')
        if rag=='Amber' and plan.get('blocker'): parts.append('Recorded blocker sets a minimum Amber rating: '+plan['blocker'])
        if rag=='Green': parts.append(f"All {len(unfinished)} unfinished milestones are Green and at least one has started; no recorded blocker raises the rating.")
        reason=f"{rag} uses the worst unfinished milestone rating, with schedule and blocker checks. "+' '.join(parts)
    return {**freshness,'rag':rag,'rag_explanation':reason,'attention_flags':flags,'needs_attention':bool(flags),
        'overdue_milestones':sum(a['past_due'] for _,a in unfinished),
        'missed_original_milestones':sum(a['original_commitment_missed'] for _,a in unfinished),
        'slipped_milestones':sum(a['slipped'] for _,a in unfinished),
        'repeated_movement_milestones':sum(a['repeated_movement'] for _,a in unfinished),
        'max_periods_moved':max([a['periods_moved'] or 0 for _,a in assessed],default=0)}
