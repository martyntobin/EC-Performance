"""Contextual, local-only return paths for planning pages."""
import re
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import current_app, g, request, url_for
from record_references import RecordReferences


LABELS = {
    '/planning/meetings/escalations': 'Escalations',
    '/planning/meetings': 'Meetings', '/planning/meetings/report': 'Meeting period report', '/planning/meetings/diary': 'Performance calendar',
    '/planning/feedback': 'Feedback', '/planning/feedback-access': 'Users and access', '/planning/settings/people': 'Users and access', '/review': 'Users and access',
    '/planning/ilr': 'Incident Learning Reviews',
    '/workspace': 'Overview', '/planning': 'Overview',
    '/planning/route-overview': 'Route overview', '/planning/progress-report': 'Progress report',
    '/planning/subscription-reports': 'Reports', '/planning/reports': 'PBR reports',
    '/planning/import-review': 'Import review', '/settings': 'Settings',
}
KINDS = {'plan': 'Plans', 'risk': 'Risks', 'action': 'Actions', 'opportunity': 'Problem statements'}
QUERY_KEYS = {'q', 'view', 'mine', 'map', 'page', 'year', 'period', 'archived', 'outstanding', 'org_id', 'function_id',
              'types', 'types_set', 'headcode', 'headcode_operator', 'subfunction_id', 'system_model_id', 'wsm_area', 'ldg_area', 'status', 'plan_id',
              'area', 'type', 'model', 'rag', 'period_id', 'section', 'system', 'date_from', 'date_to', 'forum_id', 'owner'}


def local_path(value, depth=0):
    """Only return to known, read-only portal pages; bound nested navigation."""
    if not isinstance(value, str) or not value or len(value) > 6000 or depth > 5:
        return None
    if any(ord(c) < 32 for c in value) or '\\' in value:
        return None
    try:
        parts = urlsplit(value)
        if parts.netloc or parts.scheme:
            origin = urlsplit(request.host_url)
            if (parts.scheme, parts.netloc) != (origin.scheme, origin.netloc):
                return None
        path = parts.path
        if not path.startswith('/') or path.startswith('//'):
            return None
        allowed = path in LABELS or path in ['/planning/' + kind for kind in KINDS]
        allowed = allowed or bool(re.fullmatch(r'/planning/(?:feedback|ilr|meetings)/[a-f0-9]{32}', path))
        allowed = allowed or bool(re.fullmatch(r'/planning/(?:record|reports)/[A-Za-z0-9_-]{1,200}', path))
        if not allowed:
            return None
        query = []
        for key, val in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=50):
            if key == 'return_to':
                parent = local_path(val, depth + 1)
                if parent and urlsplit(parent).path != path:
                    query.append((key, parent))
            elif key in QUERY_KEYS and len(val) <= 500:
                query.append((key, val))
        return urlunsplit(('', '', path, urlencode(query), parts.fragment[:200]))
    except ValueError:
        return None


def source_path():
    if 'return_to' in request.args:
        source = local_path(request.args['return_to'])
    elif request.method == 'GET':
        source = local_path(request.referrer)
    else:
        source = None
    return source if source and urlsplit(source).path != request.path else None


def nav_url(endpoint, **values):
    """Carry the view that opened a record, including filters and pagination."""
    destination = url_for(endpoint, **values)
    source = source_path()
    same_record = endpoint == 'planning.detail' and values.get('rid') == (request.view_args or {}).get('rid')
    carry = endpoint in ('planning.edit', 'planning.archive', 'planning.comment') or same_record
    if endpoint == 'planning.close_record':
        carry = values.get('rid') == (request.view_args or {}).get('rid')
    if not carry and request.method == 'GET':
        source = local_path(request.full_path.rstrip('?')) or source
    if source:
        return url_for(endpoint, **{**values, 'return_to': source})
    return destination


def describe(path):
    parts = urlsplit(path)
    args = dict(parse_qsl(parts.query))
    if parts.path in LABELS:
        return LABELS[parts.path]
    kind = parts.path.removeprefix('/planning/')
    if kind in KINDS:
        return 'My '+KINDS[kind].lower() if kind in ('plan','risk','action') and args.get('view') != 'all' else KINDS[kind]
    if parts.path.startswith('/planning/meetings/'):
        service = current_app.extensions['meetings']
        meeting = service.rows.find_one({'_id': parts.path.rsplit('/', 1)[-1], **service.scope()}, {'reference': 1})
        return meeting.get('reference') if meeting else None
    if parts.path.startswith('/planning/ilr/'):
        service = current_app.extensions['ilr']
        review = service.reviews.find_one({'_id': parts.path.rsplit('/',1)[-1], **service.scope()}, {'reference':1})
        return review.get('reference') if review else None
    if parts.path.startswith('/planning/feedback/'):
        case = current_app.extensions['feedback'].cases.find_one({'_id': parts.path.rsplit('/',1)[-1]}, {'reference':1})
        return case.get('reference') if case else None
    if parts.path.startswith('/planning/record/'):
        record = current_app.extensions['navigation_db'].planning_records.find_one(
            {'_id': parts.path.rsplit('/', 1)[-1]}, {'reference': 1, 'kind': 1})
        record = RecordReferences(current_app.extensions['navigation_db']).ensure(record)
        return record.get('reference', 'Record') if record else None
    if parts.path.startswith('/planning/reports/'):
        return 'Period report'
    return None


def navigation_context(view, values):
    if not g.user:
        return None
    title = values.get('title') or {'settings': 'Settings', 'account': 'My account',
                                   'review': 'Users and access', 'users': 'Users and access', 'profile': 'Your organisation'}.get(view, 'Overview')
    record = values.get('record')
    contextual = values.get('screen') in ('detail', 'form', 'quick', 'quick_add_milestone', 'close')
    if record and record.get('reference'):
        if values.get('screen') == 'detail': title = record['reference']
        elif values.get('screen') == 'quick': title = values.get('quick_label', 'Details') + ' · ' + record['reference']
    elif values.get('screen') == 'quick_add_milestone':
        subject = values.get('milestone') or values.get('plan') or {}
        title = ('Edit milestone' if values.get('milestone') else 'Add milestone') + ' · ' + subject.get('reference', '')
    contextual = contextual or (view=='feedback' and values.get('feedback_screen')=='detail')
    contextual = contextual or (view=='ilr' and values.get('ilr_screen')=='detail')
    contextual = contextual or (view=='meetings' and values.get('meeting_screen') in ('detail', 'create'))
    source = source_path() if contextual else None
    if view == 'meetings' and contextual and not source:
        source = url_for('meetings.index')
    if not source and record:
        parent = record.get('plan_id')
        source = url_for('planning.detail', rid=parent) if parent else url_for(
            'planning.listing', kind='plan' if record['kind'] == 'milestone' else record['kind'])
    trail, seen, cursor = [], {request.path}, source
    for _ in range(6):
        if not cursor:
            break
        parts = urlsplit(cursor)
        label = describe(cursor)
        if not label or parts.path in seen:
            break
        seen.add(parts.path)
        if label != 'Overview':
            trail.insert(0, {'url': cursor, 'label': label})
        cursor = local_path(dict(parse_qsl(parts.query)).get('return_to'))
    if record and values.get('screen') in ('form', 'close'):
        trail.append({'url': nav_url('planning.detail', rid=record['_id']), 'label': record.get('reference', 'Record')})
    if contextual and record and not trail and source and not describe(source):
        source = url_for('planning.listing', kind='plan' if record['kind'] == 'milestone' else record['kind'])
        trail.append({'url': source, 'label': describe(source)})
    return {'trail': trail, 'title': title, 'is_overview': request.path in ('/workspace', '/planning'),
            'back_url': source, 'back_label': describe(source) if source else None}


def register_navigation(app, db):
    app.extensions['navigation_db'] = db
    app.context_processor(lambda: {'nav_url': nav_url})
