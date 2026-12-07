"""Shared route geography. Locations and headcodes are entered, never inferred."""
import re
from problem_statements import LDG_AREAS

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
        'headcodes_display':', '.join(source.get('headcodes') or [])}
    area=record.get('ldg_area') or inherited['route_area']
    location=record.get('location_detail') or (inherited['specific_location'] if area==inherited['route_area'] else '')
    return {'route_area':area if area in LDG_AREAS else UNKNOWN_AREA,
            'specific_location':location,
            'headcodes_display':', '.join(record.get('headcodes') or []) or inherited['headcodes_display']}
