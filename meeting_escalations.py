"""One request per escalation, held on its source meeting and shared with the receiving forum."""
import re
from datetime import date
from zoneinfo import ZoneInfo

from flask import abort
from pymongo import ReturnDocument

OPEN = ('Raised', 'In review')
FILTERS = ('Open', 'Overdue', *OPEN, 'Resolved', 'Withdrawn', 'All')
PROJECTION = {'reference': 1, 'meeting_date': 1, 'forum_id': 1, 'forum_name': 1,
              'escalations': 1, 'period_id': 1}


def linked_records(service, form):
    refs = list(dict.fromkeys(filter(None, re.split(r'[\s,]+', form.get('references', '').upper()))))
    if not refs:
        return []
    if len(refs) > 5 or any(not re.fullmatch(r'(?:P|PS|M|A|R)\d{4,12}', ref) for ref in refs):
        raise ValueError('Enter up to five references, for example R0118, A0122 or P0042.')
    records = service.db.planning_records.find({'reference': {'$in': refs}, 'archived': {'$ne': True},
        'kind': {'$in': ['plan', 'milestone', 'risk', 'action', 'opportunity']}}, {'reference': 1})
    by_ref = {r['reference']: r['_id'] for r in records}
    missing = [ref for ref in refs if ref not in by_ref]
    if missing:
        raise ValueError('Check these references. No active record found for ' + ', '.join(missing) + '.')
    return [{'reference': ref, 'id': by_ref[ref]} for ref in refs]


def raise_request(service, row, form, text):
    service.require_forum(row['forum_id'], write=True)
    service.editable(row)
    target = next((forum for forum in service.forums_for() if forum['_id'] == form.get('target_forum_id')
                   and forum.get('active') and forum['_id'] != row['forum_id']), None)
    if not target:
        raise ValueError('Select a different, active forum to receive this escalation.')
    ask = text(form, 'request_text', 'Decision or support needed', 300, True)
    impact = text(form, 'impact', 'Impact', 2000)
    try:
        due = date.fromisoformat(form.get('due_date', '')).isoformat()
    except ValueError:
        raise ValueError('Choose a valid date for the decision.')
    if due < row['meeting_date']:
        raise ValueError('The decision cannot be due before the meeting date.')
    items = row.get('escalations', [])
    ref = f"{row['reference']}-E{len(items) + 1:02d}"
    links = linked_records(service, form)
    event = service.event('Raised')
    event['links'] = [link['reference'] for link in links]
    item = {'reference': ref, 'request_text': ask, 'impact': impact, 'due_date': due,
            'target_forum_id': target['_id'], 'target_name': target['name'],
            'links': links, 'status': 'Raised', 'events': [event]}
    detail = f"{ref} to {target['name']} · Due {due} · {ask}"
    return service.update(row, form.get('revision'), {'escalations': items + [item]}, 'Escalation raised', detail), ref


def discussed_at(item, mid):
    return any(event.get('meeting_id') == mid for event in item['events'])


def received_at(source, item, meeting):
    if item['target_forum_id'] != meeting['forum_id']:
        return False
    # The forum's live queue appears on upcoming and draft agendas only.
    return discussed_at(item, meeting['_id']) or (
        item['status'] in OPEN and meeting['status'] in ('Scheduled', 'Held')
        and source['meeting_date'] <= meeting['meeting_date'])


def progress(service, meeting, form):
    """Only the receiver records decisions. The originating forum can withdraw its request."""
    source_id = form.get('source_id', '')
    source = meeting if source_id == meeting['_id'] else service.get(source_id)
    index, item = next(((n, item) for n, item in enumerate(source.get('escalations', []))
                        if item['reference'] == form.get('escalation_ref')), (None, None))
    if not item:
        abort(404)
    incoming = meeting['_id'] != source['_id']
    if incoming and (not received_at(source, item, meeting) or meeting['status'] not in ('Scheduled', 'Held')):
        abort(409)
    status = form.get('next_status')
    if status == 'Withdrawn':
        if incoming:
            abort(403)
        service.require_forum(source['forum_id'], write=True)
    else:
        service.require_forum(item['target_forum_id'], write=True)
        if status not in ('In review', 'Resolved'):
            raise ValueError('Choose a valid escalation status.')
    if str(len(item['events'])) != form.get('event_count') or item['status'] not in OPEN:
        abort(409)
    note = form.get('outcome', '').strip()
    if not note or len(note) > 2000:
        raise ValueError('Record the update, decision or reason for withdrawal in up to 2,000 characters.')
    event = service.event(status, note)
    if incoming:
        event.update(meeting_id=meeting['_id'], meeting_reference=meeting['reference'])
    links = linked_records(service, form)
    links = item['links'] + [link for link in links if link not in item['links']]
    event['links'] = [link['reference'] for link in links if link not in item['links']]
    changes = {**item, 'status': status, 'events': item['events'] + [event], 'links': links}
    # Only the single checked item may be changed by a receiving forum. The minutes
    # and confirmed versions stay untouched, even if a decision comes weeks later.
    key = f'escalations.{index}'
    history = service.event('Escalation · ' + status, item['reference'] + ' · ' + note)
    saved = service.rows.find_one_and_update({'_id': source['_id'], 'revision': source['revision'],
            'forum_id': source['forum_id'], key + '.reference': item['reference'],
            key + '.target_forum_id': item['target_forum_id']},
        {'$set': {key: changes, 'updated': event['at']}, '$inc': {'revision': 1}, '$push': {'history': history}},
        return_document=ReturnDocument.AFTER)
    if not saved:
        abort(409)
    return (meeting if incoming else saved), item['reference']


def decorate(source, item, today):
    active = item['status'] in OPEN
    return {**item, 'source_id': source['_id'], 'source_ref': source['reference'],
            'source_name': source['forum_name'], 'source_forum_id': source['forum_id'],
            'active': active, 'overdue': active and item['due_date'] < today}


def order(item):
    return not item['active'], item['due_date'], item['reference']


def for_meeting(service, row, today):
    outgoing = [decorate(row, item, today) for item in row.get('escalations', [])]
    incoming = []
    for source in service.rows.find(service.query({'escalations.target_forum_id': row['forum_id']}), PROJECTION):
        for item in source['escalations']:
            if received_at(source, item, row):
                incoming.append(decorate(source, item, today))
    return sorted(incoming, key=order), sorted(outgoing, key=order)


def snapshot(service, row):
    incoming, outgoing = for_meeting(service, row, row['meeting_date'])
    return [{key: item[key] for key in ('reference', 'source_name', 'target_name', 'request_text', 'due_date', 'status')}
            | {'outcome': item['events'][-1]['detail']} for item in outgoing + incoming
            if item['source_id'] == row['_id'] or discussed_at(item, row['_id'])]


def register(service, today, forum='', status='Open', term='', period=None, prior_ids=()):
    if status not in FILTERS:
        abort(400)
    if forum:
        service.require_forum(forum)
    query = {'escalations.0': {'$exists': True}}
    if forum:
        query['$or'] = [{'forum_id': forum}, {'escalations.target_forum_id': forum}]
    rows = []
    for source in service.rows.find(service.query(query), PROJECTION):
        for item in source['escalations']:
            if forum and forum not in (source['forum_id'], item['target_forum_id']):
                continue
            entry = decorate(source, item, today)
            if (status == 'Open' and not entry['active']) or (status == 'Overdue' and not entry['overdue']):
                continue
            if status not in ('All', 'Open', 'Overdue') and status != entry['status']:
                continue
            if term and term.casefold() not in ' '.join([entry['reference'], entry['request_text'],
                    entry['source_name'], entry['target_name'], *(link['reference'] for link in item['links'])]).casefold():
                continue
            if period:
                pid = source.get('period_id')
                current = pid == period['_id'] if pid else period['start'] <= source['meeting_date'] <= period['end']
                previous = pid in prior_ids if pid else source['meeting_date'] < period['start']
                if not current and not (previous and (entry['active'] or
                        period['start'] <= item['events'][-1]['at'].astimezone(ZoneInfo('Europe/London')).date().isoformat() <= period['end'])):
                    continue
            rows.append(entry)
    return sorted(rows, key=order)
