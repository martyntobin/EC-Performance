"""Shared route geography. Locations and headcodes are entered, never inferred."""
from headcodes import parse_headcodes, stored_services, compatibility_fields, legacy_operator_override
from problem_statements import LDG_AREAS
from rail_locations import valid_coordinates
from scoring import is_closed

UNKNOWN_AREA='Area not recorded'

def geography(record, parent=None):
    source=record.get('problem_context') or {}
    inherited=geography(parent) if parent else {
        'route_area':source.get('ldg_area') or UNKNOWN_AREA,
        'specific_location':source.get('location_detail') or '',
        **compatibility_fields(stored_services(source))}
    services = stored_services(record) or stored_services(inherited)
    if legacy_operator_override(record):
        services = [{**s, 'operator_id':record['headcode_operator_id']} for s in services]
    service_fields = compatibility_fields(services)
    area=record.get('ldg_area') or inherited['route_area']
    location=record.get('location_detail') or (inherited['specific_location'] if area==inherited['route_area'] else '')
    # A named but unpinned location must never inherit an unrelated pin.
    position = record if record.get('location_detail') or record.get('location_id') else None
    if position is None and area == inherited['route_area']:
        position = geography(parent) if parent else source
    position = position or {}
    lat=position.get('map_latitude',position.get('location_latitude'))
    lon=position.get('map_longitude',position.get('location_longitude'))
    mapped=valid_coordinates(lat,lon)
    return {'route_area':area if area in LDG_AREAS else UNKNOWN_AREA,
            'specific_location':location,
            **service_fields, 'headcodes_display':', '.join(service_fields['headcodes']),
            'map_latitude':lat if mapped else None, 'map_longitude':lon if mapped else None,
            'map_location_id':position.get('map_location_id',position.get('location_id','')),
            'map_location_source':position.get('map_location_source',position.get('location_source',''))}


def headcode_register(items):
    """Only manually recorded services. Inherited links are not separate programmes."""
    plans={r['_id']:r for r in items if r['kind']=='plan'}
    result={}
    for r in items:
        names = {s['operator_id']:s.get('operator_full_name',s.get('operator_name','Operator not specified')) for s in r.get('headcode_services',[])}
        for service in stored_services(r):
            code, operator = service['headcode'], service['operator_id']
            row=result.setdefault((operator,code),{'operator_id':operator,'operator_name':names.get(operator,r.get('headcode_operator_name','Operator not specified')),'headcode':code,'records':[],'open':0,'unplanned_issues':0,'roots':set(),
                                        'counts':{k:0 for k in ('plan','risk','action','opportunity','feedback')}})
            row['records'].append(r)
            row['counts'][r['kind']]+=1
            closed=is_closed(r) or r.get('rag')=='Complete' or (r['kind']=='opportunity' and r.get('status') in ('Reject','Not progressing','Delivered'))
            closed = closed or (r['kind']=='feedback' and r.get('status')=='Reviewed')
            row['open']+=not closed
            linked=plans.get(r.get('plan_id'))
            # A feedback case and its follow-up action are one source, not a recurrence.
            root = 'feedback-case-'+r['source_feedback_id'] if r.get('source_feedback_id') else r['_id']
            row['roots'].add(linked['_id'] if linked else root)
            if r['kind'] in ('risk','opportunity') and not closed and (not linked or linked.get('rag')=='Complete'):
                row['unplanned_issues']+=1
    for row in result.values(): row['independent_records']=len(row.pop('roots'))
    return sorted(result.values(),key=lambda r:(-r['unplanned_issues'],-r['independent_records'],r['headcode']))
