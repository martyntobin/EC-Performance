"""Baseline and movement reporting without rewriting historic commitments."""
FIELDS = ('original_period_id','original_period_name','original_year','original_period_number',
          'baseline_source','current_period_name','current_year','current_period_number',
          'periods_moved','period_change_count','latest_period_change_reason')

def baseline(record):
    if record.get('original_period_id'):
        return record['original_period_id'],record.get('baseline_source','captured_at_creation')
    for event in record.get('history',[]):
        before,after=event.get('before') or {},event.get('after') or {}
        if before.get('period_id'): return before['period_id'],'audit_history'
        if after.get('period_id'): return after['period_id'],'audit_history'
    return record.get('period_id',''),'current_period_fallback'

def schedule_report(record, periods):
    original,source=baseline(record)
    ordered=sorted(periods,key=lambda p:p['start'])
    index={p['_id']:i for i,p in enumerate(ordered)}
    pmap={p['_id']:p for p in ordered}
    old=pmap.get(original,{})
    current=pmap.get(record.get('period_id'),{})
    changes=[e for e in record.get('history',[]) if (e.get('before') or {}).get('period_id')
             and (e.get('after') or {}).get('period_id')
             and e['before']['period_id']!=e['after']['period_id']]
    return dict(original_period_id=original,baseline_source=source,
        original_period_name=old.get('name',original),original_year=old.get('year'),
        original_period_number=old.get('number'),current_period_name=current.get('name'),
        current_year=current.get('year'),current_period_number=current.get('number'),
        periods_moved=(index[record['period_id']]-index[original]) if original in index and record.get('period_id') in index else None,
        period_change_count=len(changes),latest_period_change_reason=changes[-1].get('message','') if changes else '')


def plan_completion(milestones, periods):
    pmap={p['_id']:p for p in periods}
    scheduled=[pmap[m['period_id']] for m in milestones
               if not m.get('archived',False) and m.get('period_id') in pmap]
    latest=max(scheduled,key=lambda p:p['end']) if scheduled else None
    return {'expected_completion_date':latest['end'] if latest else None,
            'expected_completion_period':latest['name'] if latest else None}
