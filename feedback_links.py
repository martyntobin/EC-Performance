"""Search and associate planning work without copying or changing its ownership."""
import re

from flask import abort, g, request, url_for

from feedback import CONVERSIONS, now


def register_links(bp, db, service, staff):
    def item(record, fid):
        return {key: record.get(key, '') for key in ('_id', 'reference', 'title', 'kind', 'status')} | {
            'label': CONVERSIONS.get(record['kind'], record['kind'].capitalize()),
            'url': url_for('planning.detail', rid=record['_id']),
            'removable': record.get('source_feedback_id') != fid,
            'archived': bool(record.get('archived'))}

    @bp.get('/planning/feedback/<fid>/record-search')
    @staff
    def record_search(fid):
        service.get(fid)
        kind = request.args.get('kind', 'risk')
        if kind not in CONVERSIONS: abort(400)
        search = request.args.get('q', '').strip()[:150]
        query = {'kind': kind, 'archived': {'$ne': True}}
        if search:
            query['$or'] = [{key: {'$regex': re.escape(search), '$options': 'i'}} for key in ('reference', 'title')]
        rows = list(db.planning_records.find(query, {'reference':1, 'title':1, 'kind':1, 'status':1,
            'source_feedback_id':1}).sort([('reference',1), ('_id',1)]).limit(21))
        return {'records': [item(row, fid) for row in rows[:20]], 'more': len(rows)>20}

    @bp.route('/planning/feedback/<fid>/links', methods=['GET', 'POST'])
    @staff
    def links(fid):
        case = service.get(fid)
        if request.method == 'POST':
            if case['status'] == 'Closed':
                return {'error':'Reopen this feedback before changing its linked work.'}, 409
            ids = list(dict.fromkeys(request.form.getlist('record_id')))
            if not ids or len(ids)>50 or any(len(rid)>200 for rid in ids): abort(400)
            rows = list(db.planning_records.find({'_id':{'$in':ids}, 'kind':{'$in':list(CONVERSIONS)}}))
            if len(rows) != len(ids): return {'error':'One of the selected records is unavailable.'}, 400
            action = request.form.get('action', 'link')
            if action not in ('link','unlink'): abort(400)
            if action == 'link':
                if any(row.get('archived') for row in rows):
                    return {'error':'Archived records cannot be added. Select an active record.'}, 400
                for row in rows:
                    service.record_link(case, row, created=False)
            else:
                if any(row.get('source_feedback_id')==fid for row in rows):
                    return {'error':'Work created from feedback must retain its source link.'}, 400
                for row in rows:
                    when = now()
                    db.planning_records.update_one({'_id':row['_id'], 'feedback_ids':fid}, {
                        '$pull':{'feedback_ids':fid}, '$inc':{'revision':1}, '$set':{'updated':when},
                        '$push':{'history':{'at':when, 'by':str(g.user['_id']), 'name':g.user['name'],
                            'action':'Feedback unlinked', 'before':{'feedback_reference':case['reference']},
                            'after':{}, 'message':'Removed association with '+case['reference']+'.'}}})
                    service.cases.update_one({'_id':fid, 'linked_ids':row['_id']}, {
                        '$pull':{'linked_ids':row['_id']}, '$inc':{'revision':1}, '$set':{'updated':when},
                        '$push':{'history':service.event('Record unlinked',row.get('reference',row['_id'])+': '+row['title'])}})
        case = service.get(fid)
        return {'revision':case['revision'], 'records':[item(row,fid) for row in service.linked(fid)]}
