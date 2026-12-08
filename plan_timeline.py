"""Date-proportional plan timeline using the configured railway calendar."""
from datetime import date, timedelta


def build_timeline(plan, records, periods, today):
    calendar = sorted(periods, key=lambda p: p['start'])
    by_id = {p['_id']: p for p in calendar}
    rows, undated = [], []
    for record in records:
        kind = record['kind']
        if kind not in ('milestone', 'risk', 'action'):
            continue
        period = by_id.get(record.get('period_id'))
        if kind == 'milestone':
            start, end = (period['start'], period['end']) if period else (None, None)
            label = period['name'] if period else 'Reporting period unavailable'
        elif kind == 'risk':
            start, end = record.get('from_date'), record.get('to_date')
            label = f'{start} to {end}'
        else:
            start = end = record.get('due_date')
            due_period = next((p for p in calendar if start and p['start'] <= start <= p['end']), None)
            label = f"Due {start}" + (f" · {due_period['name']}" if due_period else ' · No rail period configured')
        if not start or not end:
            undated.append(record)
            continue
        rows.append({**record, 'start': date.fromisoformat(start), 'end': date.fromisoformat(end), 'date_label': label,
                     'done': record.get('status') in ('Complete', 'Completed', 'Closed')})
    if not rows:
        return {'rows': [], 'undated': undated}
    # Keep the rail-year baseline stable even when only a late milestone exists.
    baseline = next((p for p in calendar if p['year'] == 2027 and p['number'] == 1), None)
    first = date.fromisoformat(baseline['start']) if baseline else date(2026, 4, 1)
    last = max(date(2027, 3, 31), max(r['end'] for r in rows))
    included = [p for p in calendar if p['start'] <= last.isoformat() and p['end'] >= first.isoformat()]
    if included:
        first = min(first, date.fromisoformat(included[0]['start']))
        last = max(last, date.fromisoformat(included[-1]['end']))
    days = (last - first).days + 1
    left, plot = 220, max(650, len(included) * 50)
    def x(day):
        return round(left + (day - first).days / days * plot, 2)
    def span(start, end):
        return {'x': x(start), 'width': round((end - start).days / days * plot, 2)}
    bands, years = [], []
    for p in included:
        start, end = date.fromisoformat(p['start']), date.fromisoformat(p['end']) + timedelta(days=1)
        bands.append({**p, **span(start, end), 'middle': x(start + (end-start)/2)})
        year_label = f"{p['year']-1}/{str(p['year'])[-2:]}"
        if not years or years[-1]['label'] != year_label:
            years.append({'label': year_label, 'x': x(start), 'width': 0})
        years[-1]['width'] = round(x(end) - years[-1]['x'], 2)
    rows.sort(key=lambda r: ({'milestone': 0, 'risk': 1, 'action': 2}[r['kind']], r['start'], r['title'].casefold()))
    summary = {'_id': plan['_id'], 'kind': 'plan', 'title': 'Plan schedule', 'rag': plan.get('rag'),
               'status': 'Derived from linked records', 'rag_explanation': plan.get('rag_explanation',''), 'start': min(r['start'] for r in rows),
               'end': max(r['end'] for r in rows), 'done': False}
    summary['date_label'] = f"{summary['start'].isoformat()} to {summary['end'].isoformat()}"
    rows.insert(0, summary)
    for i, row in enumerate(rows):
        row['before_baseline'] = row['end'] < first
        row.update(span(max(first, row['start']), max(first, row['end'] + timedelta(days=1))))
        row['y'] = 102 + i * 58
        row['point_x'] = round(row['x'] + row['width']/2, 2)
        row['short_title'] = row['title'] if len(row['title']) <= 26 else row['title'][:23] + '…'
        row['accessible'] = f"{row['kind'].capitalize()}: {row['title']}. {row['date_label']}. {row['status']}. {row.get('rag') or 'Not scored'}. {row.get('status_explanation','')} {row.get('rag_explanation','')}"
    return {'rows': rows, 'periods': bands, 'years': years, 'undated': undated,
            'width': left + plot + 20, 'height': 114 + len(rows)*58, 'left': left, 'plot': plot,
            'today_x': x(today) if first <= today <= last else None,
            'calendar_gap': sum(p['width'] for p in bands) < plot - 1}
