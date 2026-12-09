"""Explicit headcode/operator pairs, with compatibility for earlier records."""
import re

# National Rail's operator directory, checked 9 December 2026.
# These are passenger TOC codes, not TRUST business codes. Unknown names are
# displayed in full; never guess a code from an organisation's initials.
TOC_CODES = {
    'avanti west coast':'VT', 'c2c':'CC', 'caledonian sleeper':'CS',
    'chiltern railways':'CH', 'crosscountry':'XC', 'east midlands railway':'EM',
    'elizabeth line':'XR', 'gatwick express':'GX', 'grand central':'GC',
    'great northern':'GN', 'great western railway':'GW', 'gwr':'GW',
    'greater anglia':'LE', 'heathrow express':'HX', 'hull trains':'HT',
    'first hull trains':'HT', 'lner':'GR', 'london north eastern railway':'GR',
    'london northwestern railway':'LN', 'london overground':'LO', 'lumo':'LD',
    'merseyrail':'ME', 'northern':'NT', 'northern trains ltd.':'NT',
    'scotrail':'SR', 'south western railway':'SW', 'southeastern':'SE',
    'southern':'SN', 'stansted express':'SX', 'thameslink':'TL',
    'transpennine express':'TP', 'transpennine trains':'TP',
    'transport for wales':'AW', 'west midlands railway':'WM',
    'eurostar':'ES', 'london underground':'LT',
    'govia thameslink railway - gn':'GN', 'govia thameslink railway - tl (n)':'TL',
}


def operator_metadata(unit):
    unit = unit or {}
    name = unit.get('name') or 'Operator not specified'
    full_name = {'lner':'London North Eastern Railway (LNER)',
                 'gwr':'Great Western Railway (GWR)'}.get(name.casefold(), name)
    return {**unit, 'full_name':full_name, 'toc_code':TOC_CODES.get(name.casefold(), '')}


def parse_headcodes(value):
    entries = value if isinstance(value, list) else re.split(r'[,;\s]+', (value or '').strip())
    result = []
    for entry in entries:
        code = entry.strip().upper()
        if not code: continue
        if not re.fullmatch(r'[0-9][A-Z][0-9]{2}', code):
            raise ValueError('Use four-character headcodes such as 1Y16.')
        if code not in result: result.append(code)
    if len(result) > 30: raise ValueError('Enter up to 30 headcodes.')
    return result


def stored_services(record):
    """Read canonical rows or expand the earlier shared-operator format."""
    if isinstance(record.get('headcode_services'), list):
        rows = record['headcode_services']
    else:
        codes = record.get('headcodes') or record.get('headcodes_display') or []
        if isinstance(codes, str): codes = re.split(r'[,;\s]+', codes)
        rows = [{'headcode':code, 'operator_id':record.get('headcode_operator_id') or ''} for code in codes]
    result, seen = [], set()
    for row in rows:
        code = str(row.get('headcode') or '').strip().upper()
        operator = row.get('operator_id') or ''
        if not re.fullmatch(r'[0-9][A-Z][0-9]{2}', code) or (code, operator) in seen: continue
        result.append({'headcode':code, 'operator_id':operator})
        seen.add((code, operator))
    return result


def compatibility_fields(rows):
    operators = {row['operator_id'] for row in rows}
    return {'headcode_services':rows,
            'headcodes':list(dict.fromkeys(row['headcode'] for row in rows)),
            'headcode_operator_id':next(iter(operators)) if len(operators) == 1 else ''}


def legacy_operator_override(record):
    return not isinstance(record.get('headcode_services'), list) and not record.get('headcodes') and bool(record.get('headcode_operator_id'))


def form_rows(values):
    if 'headcode_rows_present' in values:
        codes, operators = values.getlist('service_headcode'), values.getlist('service_operator_id')
        return [{'headcode':codes[i] if i < len(codes) else '',
                 'operator_id':operators[i] if i < len(operators) else ''}
                for i in range(min(max(len(codes), len(operators)), 30))] or [{}]
    return stored_services(values) or [{}]


def service_payload(form, previous, units):
    if 'headcode_rows_present' in form:
        codes, operators = form.getlist('service_headcode'), form.getlist('service_operator_id')
        if len(codes) != len(operators): raise ValueError('Each headcode needs its own operator field.')
        if len(codes) > 30: raise ValueError('Enter up to 30 headcodes.')
        rows, seen = [], set()
        for code, operator in zip(codes, operators):
            code, operator = code.strip().upper(), operator.strip()
            if not code and not operator: continue
            if not re.fullmatch(r'[0-9][A-Z][0-9]{2}', code):
                raise ValueError('Enter one four-character headcode per row, for example 1S11.')
            if (code, operator) not in seen:
                rows.append({'headcode':code, 'operator_id':operator})
                seen.add((code, operator))
    elif 'headcodes' in form or 'headcode_operator_id' in form:
        # Support older clients without discarding mixed operators on unrelated edits.
        old_rows = stored_services(previous)
        codes = parse_headcodes(form.get('headcodes', list(dict.fromkeys(r['headcode'] for r in old_rows))))
        if 'headcode_operator_id' in form:
            rows = [{'headcode':code, 'operator_id':form.get('headcode_operator_id', '').strip()} for code in codes]
        else:
            rows = [row for row in old_rows if row['headcode'] in codes]
            rows += [{'headcode':code, 'operator_id':''} for code in codes if not any(r['headcode'] == code for r in rows)]
    else:
        if legacy_operator_override(previous):
            return {'headcodes':[], 'headcode_operator_id':previous['headcode_operator_id']}
        rows = stored_services(previous)
    if len(rows) > 30: raise ValueError('Enter up to 30 headcodes.')
    ids = {r['operator_id'] for r in rows if r['operator_id']}
    if ids:
        found = {r['_id'] for r in units.find({'_id':{'$in':list(ids)}, 'kind':'organisation'}, {'_id':1})}
        if found != ids: raise ValueError('Choose a valid train operator for each headcode.')
    return compatibility_fields(rows)


def decorate_services(record, units):
    rows = []
    for row in stored_services(record):
        operator = operator_metadata(units.get(row['operator_id']))
        rows.append({**row, 'operator_name':operator.get('name', 'Operator not specified'),
                     'operator_full_name':operator['full_name'], 'operator_code':operator['toc_code']})
    names = list(dict.fromkeys(r['operator_name'] for r in rows))
    return {'headcode_services':rows,
            'headcode_operator_name':names[0] if len(names) == 1 else 'Multiple operators' if names else 'Operator not specified',
            'headcodes_with_operators':', '.join(r['headcode'] + ' · ' + (r['operator_code'] or r['operator_name']) for r in rows)}


def matches_service(record, headcode='', operator=''):
    if not headcode and not operator: return True
    return any((not headcode or row['headcode'] == headcode.upper()) and
               (not operator or row['operator_id'] == ('' if operator == '_unassigned' else operator))
               for row in stored_services(record))
