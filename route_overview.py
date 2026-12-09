"""Shared route geography. Locations and headcodes are entered, never inferred."""
import re
from problem_statements import LDG_AREAS
from rail_locations import valid_coordinates
from scoring import is_closed

UNKNOWN_AREA='Area not recorded'

def parse_headcodes(value):
    entries=value if isinstance(value,list) else re.split(r'[,;\s]+',(value or '').strip())
    result=[]
    for entry in entries:
        code=entry.strip().upper()
        if not code: continue
        if not re.fullmatch(r'[0-9][A-Z][0-9]{2}',code):
            raise ValueError('Use four-character headcodes such as 1Y16, separated by commas.')
        if code not in result: result.append(code)
    if len(result)>30: raise ValueError('Enter up to 30 headcodes.')
    return result

def geography(record, parent=None):
    source=record.get('problem_context') or {}
    inherited=geography(parent) if parent else {
        'route_area':source.get('ldg_area') or UNKNOWN_AREA,
        'specific_location':source.get('location_detail') or '',
        'headcodes_display':', '.join(source.get('headcodes') or []),
        'headcode_operator_id':source.get('headcode_operator_id','')}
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
            'headcodes_display':', '.join(record.get('headcodes') or []) or inherited['headcodes_display'],
            'headcode_operator_id':record.get('headcode_operator_id') or (inherited.get('headcode_operator_id','') if not record.get('headcodes') else ''),
            'map_latitude':lat if mapped else None, 'map_longitude':lon if mapped else None,
            'map_location_id':position.get('map_location_id',position.get('location_id','')),
            'map_location_source':position.get('map_location_source',position.get('location_source',''))}


def headcode_register(items):
    """Only manually recorded services. Inherited links are not separate programmes."""
    plans={r['_id']:r for r in items if r['kind']=='plan'}
    result={}
    for r in items:
        for code in dict.fromkeys(r.get('headcodes_display','').split(', ')):
            if not re.fullmatch(r'[0-9][A-Z][0-9]{2}',code): continue
            row=result.setdefault((r.get('headcode_operator_id',''),code),{'operator_id':r.get('headcode_operator_id',''),'operator_name':r.get('headcode_operator_name','Operator not specified'),'headcode':code,'records':[],'open':0,'unplanned_issues':0,'roots':set(),
                                        'counts':{k:0 for k in ('plan','risk','action','opportunity')}})
            row['records'].append(r)
            row['counts'][r['kind']]+=1
            closed=is_closed(r) or r.get('rag')=='Complete' or (r['kind']=='opportunity' and r.get('status') in ('Reject','Not progressing','Delivered'))
            row['open']+=not closed
            linked=plans.get(r.get('plan_id'))
            row['roots'].add(linked['_id'] if linked else r['_id'])
            if r['kind'] in ('risk','opportunity') and not closed and (not linked or linked.get('rag')=='Complete'):
                row['unplanned_issues']+=1
    for row in result.values(): row['independent_records']=len(row.pop('roots'))
    return sorted(result.values(),key=lambda r:(-r['unplanned_issues'],-r['independent_records'],r['headcode']))
