"""Approved-user planning workspace. All writes are permission checked and audited."""
import csv
from navigation import nav_url
from record_references import RecordReferences
from record_summary import load_summary_data, SUMMARY_EXCLUSIONS
from progress_report import BUSINESS_KEYS, build_progress, report_business
import io
import json
import re
import uuid
from datetime import date, datetime, timedelta, timezone
from functools import wraps
from pathlib import Path
from urllib.parse import urlsplit, urlencode
from zoneinfo import ZoneInfo

from bson import ObjectId
from flask import Blueprint, Response, abort, flash, g, redirect, request, url_for, render_template, current_app, jsonify
from pymongo import ReturnDocument
from itsdangerous import URLSafeSerializer, BadSignature
from werkzeug.datastructures import MultiDict
from werkzeug.exceptions import Conflict

from plan_timeline import build_timeline
from route_overview import geography, headcode_register, UNKNOWN_AREA
from headcodes import operator_metadata, form_rows, service_payload, stored_services, decorate_services, matches_service, legacy_operator_override
from performance_regions import DEFAULT_REGIONS, region_document, region_labels
from rail_locations import LOCATION_FIELDS, location_payload, search_locations
from audit_display import format_history, public_actor
from legacy_import import contact_name
from delivery import (plan_delivery, milestone_delivery, ATTENTION_TYPES, overdue_reason,
                      risk_explanation, action_explanation, rollup_explanation)
from subscription_reports import SYSTEMS as SUBSCRIPTION_SYSTEMS, workbook as subscription_workbook
from milestone_schedule import baseline, schedule_report, plan_completion, FIELDS as SCHEDULE_FIELDS
from problem_statements import WSM_MODELS, LDG_AREAS, ORGANISATIONS, IMPACTS, IMPACT_FIELDS
from hierarchy import HierarchyError
from feedback import can_manage as can_manage_feedback, CONVERSIONS, feedback_geography, submitter_name, response_due
from feedback_forum import ensure_feedback_forum, backfill_feedback_forum
from meetings import can_manage as can_manage_meetings, leadership as forum_leadership, nominated_managers
from scoring import (DEFAULT_RULES, MILESTONE_STATUSES, MILESTONE_RAG, OVERDUE, action_rag,
                     CLOSED_STATUSES, is_closed, individual_plan, overall_rag, overdue_milestone, plan_rollup, risk_rag, risk_rollup)

KINDS = {'plan': 'Plans', 'milestone': 'Milestones', 'risk': 'Risks', 'action': 'Actions', 'opportunity': 'Problem Statements'}
TEXT_FIELDS = {
    'plan': [('description', 'Description'), ('sketch_url', 'Sketch / supporting document URL')],
    'milestone': [('description', 'Description')],
    'risk': [('description', 'Risk description'), ('regions', 'Affected regions'), ('control', 'Controls and mitigations')],
    'action': [('description', 'Action detail')],
    'opportunity': [('problem', 'Problem statement'), ('evidence', 'Further detail / evidence'), ('proposal', 'Legacy proposed solution'), ('source', 'Legacy source'), ('impact', 'Legacy impact area')],
}
LOOKUPS = {'system_model': 'System Performance Model', 'forum': 'Forums', 'flag': 'Plan flags', 'link': 'Reporting links'}
OPPORTUNITY_STATUSES = ('New', 'Under review', 'Accepted', 'Not progressing', 'Delivered')
RULE_LABELS = {'plan_red_pct': 'Plans: Red when red milestones exceed (%)', 'plan_amber_pct': 'Plans: Amber when red + amber milestones exceed (%)',
 'risk_red_pct': 'Risks: Red when red risks exceed (%)', 'risk_amber_pct': 'Risks: Amber when amber risks exceed (%)',
 'risk_red_min': 'Individual risk: Red from residual score', 'risk_amber_min': 'Individual risk: Amber from residual score',
 'plan_weight': 'Plans: relative weight', 'risk_weight': 'Risks: relative weight', 'action_weight': 'Actions: relative weight', 'grace_days': 'Milestone overdue grace (days after period end)'}
EMAIL_DEFAULTS = {
 'period': {'subject': 'Performance planning — period update', 'body': 'Please review your plans and update milestone progress for the current period in the East Coast Performance Planning System.'},
 'overdue': {'subject': 'Performance planning — overdue actions', 'body': 'Please review your overdue actions in the East Coast Performance Planning System and record an update or revised completion date.'},
}


def today():
    return datetime.now(ZoneInfo('Europe/London')).date()


def stamp():
    return datetime.now(timezone.utc)


def clean_url(value):
    if not value:
        return ''
    parsed = urlsplit(value)
    if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password or any(c.isspace() for c in value):
        raise ValueError('Use a complete HTTPS web address without credentials or spaces.')
    return value


def number(value, low, high):
    try:
        result = int(value)
    except (TypeError, ValueError):
        raise ValueError('Enter a whole number.')
    if not low <= result <= high:
        raise ValueError(f'Enter a number between {low} and {high}.')
    return result


def text(form, key, label, required=False, maximum=5000):
    value = form.get(key, '').strip()
    if (required and not value) or len(value) > maximum:
        raise ValueError(f'{label} must contain {"1 to " if required else "at most "}{maximum} characters.')
    return value


def iso_date(form, key, label):
    value = form.get(key, '')
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise ValueError(f'Enter a valid {label.lower()}.')


def csv_response(rows, filename):
    output = io.StringIO()
    writer = csv.writer(output)
    for row in rows:
        values = []
        for item in row:
            value = '' if item is None else str(item)
            if value.lstrip().startswith(('=', '+', '-', '@')) or value.startswith(('\t', '\r', '\n')):
                value = "'" + value
            values.append(value)
        writer.writerow(values)
    return Response('\ufeff' + output.getvalue(), mimetype='text/csv', headers={'Content-Disposition': f'attachment; filename="{filename}"'})


def register_planning(app, db, hierarchy, protected, page):
    bp = Blueprint('planning', __name__)
    assignments = app.extensions['assignments']
    records, periods, settings, lookups, reports = db.planning_records, db.planning_periods, db.planning_settings, db.planning_lookups, db.pbr_reports
    references = RecordReferences(db)
    references.create_index()
    app.jinja_env.filters['public_actor'] = public_actor
    records.create_index([('kind', 1), ('archived', 1), ('updated', -1)])
    records.create_index([('plan_id', 1), ('kind', 1)])
    records.create_index([('owner_id', 1), ('kind', 1)])
    records.create_index([('source_ilr_id', 1), ('kind', 1)])
    periods.create_index([('year', 1), ('number', 1)], unique=True)
    reports.create_index([('scope', 1), ('version', 1)], unique=True)
    for period in json.loads((Path(__file__).parent / 'data/periods.json').read_text()):
        periods.update_one({'_id': period['_id']}, {'$setOnInsert': period}, upsert=True)
    settings.update_one({'_id': 'rag'}, {'$setOnInsert': {'values': DEFAULT_RULES, 'revision': 1, 'history': []}}, upsert=True)
    for key, value in EMAIL_DEFAULTS.items():
        settings.update_one({'_id': 'email-' + key}, {'$setOnInsert': {**value, 'revision': 1, 'history': []}}, upsert=True)
    settings.update_one({'_id':'performance-regions'}, {'$setOnInsert':{'values':DEFAULT_REGIONS,'revision':1,'history':[]}}, upsert=True)
    backfill_feedback_forum(db)

    def editor(handler):
        @wraps(handler)
        @protected
        def checked(*args, **kwargs):
            if g.user['role'] not in ('admin', 'member'):
                abort(403)
            return handler(*args, **kwargs)
        return checked

    def rules():
        return {**DEFAULT_RULES, **settings.find_one({'_id': 'rag'})['values']}

    def event(action, before=None, after=None, message=''):
        return {'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'action': action,
                'before': before or {}, 'after': after or {}, 'message': message}

    def get_record(rid, kind=None):
        criteria = {'_id': rid}
        if kind:
            criteria['kind'] = kind
        record = records.find_one(criteria)
        if not record:
            abort(404)
        return references.ensure(record)

    def period_context(selected=None):
        ordered = list(periods.find().sort('start', 1))
        current = next((p for p in ordered if p['_id'] == selected), None) if selected else next((p for p in ordered if p['start'] <= today().isoformat() <= p['end']), None)
        if selected and not current:
            abort(400)
        previous = next((p for p in reversed(ordered) if current and p['end'] < current['start']), None)
        return ordered, current, {p['_id'] for p in (previous, current) if p}

    def reconcile():
        """Idempotent on-access reconciliation; no scheduler or mail delivery is implied."""
        app.extensions['meetings'].reconcile_followups()
        pmap = {p['_id']: p for p in periods.find()}
        grace = rules()['grace_days']
        for m in records.find({'kind': 'milestone', 'archived': False, 'status': {'$nin': ['Complete', OVERDUE]}},
                              {'period_id':1, 'status':1, 'revision':1}):
            if overdue_milestone(m, pmap.get(m['period_id']), today(), grace):
                when = stamp()
                message = overdue_reason(pmap[m['period_id']], grace) + f" Previous status: {m['status']}."
                records.update_one({'_id': m['_id'], 'revision': m['revision'], 'status': m['status']}, {
                    '$set': {'status': OVERDUE, 'updated': when}, '$inc': {'revision': 1},
                    '$push': {'history': {'at': when, 'by': 'system', 'name': 'System', 'action': 'Overdue', 'before': {'status': m['status']}, 'after': {'status': OVERDUE}, 'message': message},
                              'comments': {'at': when, 'by': 'system', 'name': 'System', 'body': message}}})

    @bp.before_request
    def require_profile():
        if g.user:
            if g.user['role'] != 'admin' and not hierarchy.profile(g.user):
                return redirect(url_for('profile'))
            reconcile()

    def region_names():
        if not hasattr(g,'performance_region_labels'): g.performance_region_labels=region_labels(db)
        return g.performance_region_labels

    def context(**kwargs):
        people = list(db.users.find({'status': 'active'}, {'name': 1, 'email': 1, 'org': 1, 'org_id': 1, 'function_id': 1, 'subfunction_id': 1}).sort('name', 1))
        ps, current, ids = period_context()
        kwargs['region_labels'] = region_names()
        kwargs['regions_document'] = region_document(db)
        kwargs['headcode_operators'] = [operator_metadata(r) for r in hierarchy.units.find({'kind':'organisation'}, {'name':1,'active':1}).sort('name',1)]
        kwargs['headcode_form_rows'] = form_rows
        used_org_unit_ids = set()
        if kwargs.get('screen') in ('list', 'reports'):
            for item in records.find({'archived': False}, {'org_id':1, 'function_id':1, 'subfunction_id':1}):
                used_org_unit_ids.update(item.get(k) for k in ('org_id', 'function_id', 'subfunction_id') if item.get(k))
        return dict(used_org_unit_ids=used_org_unit_ids, is_closed=is_closed, rollup_explanation=rollup_explanation, attention_types=ATTENTION_TYPES, subscription_systems=SUBSCRIPTION_SYSTEMS, schedule_summary=lambda record:schedule_report(record,list(periods.find())), readable_history=lambda record:format_history(record,db), kinds=KINDS, people=people, person_names={str(p['_id']): p['name'] for p in people},
                    periods=ps, current_period=current, can_edit=g.user['role'] in ('admin', 'member'),
                    can_report=g.user['role'] == 'admin' or (g.user['role'] == 'member' and g.user.get('pbr_access', False)),
                    lookup_items=list(lookups.find({'active': True}).sort('name', 1)),
                    system_models=list(lookups.find({'kind': 'system_model'}).sort('name', 1)), text_fields=TEXT_FIELDS,
                    milestone_statuses=MILESTONE_STATUSES, opportunity_statuses=OPPORTUNITY_STATUSES,
                    problem_statuses=['Open','Hold','Reject','Closed'] + sorted(set(records.distinct('status',{'kind':'opportunity'})) - {'Open','Hold','Reject','Closed'}),
                    assignment_email_ready=assignments.ready(), wsm_models=WSM_MODELS, ldg_areas=LDG_AREAS, problem_orgs=ORGANISATIONS, impact_levels=IMPACTS, impact_fields=IMPACT_FIELDS, **kwargs)

    def render(screen, **kwargs):
        return page('planning', **context(screen=screen, **kwargs))

    def scope_query(args):
        query = {'archived': False}
        for key in ('org_id', 'function_id', 'subfunction_id'):
            if args.get(key):
                query[key] = args[key]
        return query

    def decorate(record, pids=None, config=None, loaded=None):
        r = dict(references.ensure(record))
        r.pop('delivery_confidence', None)
        config = config or rules()
        model_source = r if r['kind'] == 'plan' else (loaded['plans'].get(r.get('plan_id'), {}) if loaded is not None
            else records.find_one({'_id': r.get('plan_id'), 'kind': 'plan'}) or {})
        r.update(geography(r, model_source if r['kind'] not in ('plan','opportunity') else None))
        r['performance_region'] = region_names().get(r['route_area'],r['route_area'])
        operator_ids={s['operator_id'] for s in r['headcode_services'] if s['operator_id']}
        operators=loaded['units'] if loaded is not None else {u['_id']:u for u in hierarchy.units.find(
            {'_id':{'$in':list(operator_ids)},'kind':'organisation'}, {'name':1})} if operator_ids else {}
        r.update(decorate_services(r, operators))
        r['system_model_id'] = model_source.get('system_model_id', '')
        model = (loaded['lookups'].get(('system_model', r['system_model_id'])) if loaded is not None
            else lookups.find_one({'_id': r['system_model_id'], 'kind': 'system_model'})) if r['system_model_id'] else None
        r['system_model_name'] = model['name'] if model else 'Unclassified'
        if r['kind']=='opportunity': r['system_model_name']=WSM_MODELS.get(r.get('wsm_area'),'Unclassified')

        if r['kind'] == 'plan':
            linked_query={'plan_id': r['_id']}
            if not r.get('archived'): linked_query['archived']=False
            linked = loaded['children'].get(r['_id'], []) if loaded is not None else list(records.find(linked_query))
            ms = [m for m in linked if m['kind']=='milestone']
            calendar = loaded['periods'] if loaded is not None else list(periods.find())
            r.update(plan_completion([{**m,'archived':False} for m in ms],calendar))
            r['due_date'] = r['expected_completion_date']
            r['expected_completion_display'] = r['expected_completion_period'] or 'Not scheduled'
            r.update(plan_delivery(r,linked,calendar,today(),config))
        elif r['kind'] == 'milestone':
            r.update(milestone_delivery(r,list(periods.find()),today(),config['grace_days']))
        elif r['kind'] == 'risk':
            r['rag'] = risk_rag(r['residual_impact'], r['residual_likelihood'], config)
            r['rag_explanation'] = risk_explanation(r, config)
            r['inherent_score'] = r['inherent_impact'] * r['inherent_likelihood']
            r['residual_score'] = r['residual_impact'] * r['residual_likelihood']
        elif r['kind'] == 'action':
            r['rag'] = action_rag(r, today())
            r['rag_explanation'] = action_explanation(r, today())
            r['display_status'] = 'Complete' if is_closed(r) else 'Late' if r['rag'] == 'Red' else r['status']
        else:
            r['rag'] = None
        r.update(hierarchy.profile(r, units=loaded['units'] if loaded is not None else None) or {})
        owner_id = r.get('owner_id') if r['kind']=='action' else (r.get('owner_id') or r.get('responsible_id'))
        if r['kind']=='plan':
            roles=('accountable','responsible','lead')
            ids=[ObjectId(r[role+'_id']) for role in roles if r.get(role+'_id') and ObjectId.is_valid(r[role+'_id'])]
            names=loaded['people'] if loaded is not None else {str(p['_id']):p['name'] for p in db.users.find({'_id':{'$in':ids}}, {'name':1})}
            for role in roles:
                r[role+'_name']=names.get(str(r.get(role+'_id')),contact_name(r,role) or 'Unassigned')
            r['owner_name']=r['responsible_name']
        else:
            person = ({'name':loaded['people'][str(owner_id)]} if str(owner_id) in loaded['people'] else None) if loaded is not None else (db.users.find_one({'_id': ObjectId(owner_id)}, {'name': 1}) if owner_id and ObjectId.is_valid(owner_id) else None)
            r['owner_name'] = person['name'] if person else (contact_name(r,'owner') or (contact_name(r,'responsible') if r['kind']!='action' else '') or 'Unassigned')
        r['assignment_pending'] = bool((r.get('owner_email') or (r.get('responsible_email') if r['kind']!='action' else '')) and not owner_id)
        if r['kind']=='action':
            forum=loaded['lookups'].get(('forum',r.get('forum_id'))) if loaded is not None else lookups.find_one({'_id':r.get('forum_id'),'kind':'forum'}, {'name':1})
            r['forum_name']=forum['name'] if forum else 'Not specified'
        return r

    def scorecard(args):
        _, period, pids = period_context(args.get('period_id'))
        scoped = list(records.find(scope_query(args)))
        config = rules()
        calendar=list(periods.find())
        milestones = [{**r,**milestone_delivery(r,calendar,today(),config['grace_days'])} for r in scoped if r['kind']=='milestone' and (r['period_id'] in pids or r['status']!='Complete')]
        risks = [r for r in scoped if r['kind'] == 'risk' and not is_closed(r) and (not period or r['from_date'] <= period['end'] and r['to_date'] >= period['start'])]
        actions = [r for r in scoped if r['kind'] == 'action']
        plan, risk = plan_rollup(milestones, config), risk_rollup(risks, config)
        action = ('Red' if any(action_rag(r, today()) == 'Red' for r in actions) else 'Green') if actions else None
        overall = overall_rag(plan['rag'], risk['rag'], action, config)
        return {'plan': plan, 'risk': risk, 'action': {'rag': action, 'total': len(actions), 'late': sum(action_rag(r, today()) == 'Red' for r in actions)},
                'overall': overall, 'period': period, 'rules': config, 'as_of': today().isoformat()}, scoped

    @bp.get('/planning')
    @protected
    def dashboard():
        personal = list(records.find({'archived': False, '$or': [
            {'kind':kind, **my_work_query(kind)} for kind in ('plan','risk','action')]}))
        plans = [decorate(r) for r in personal if r['kind'] == 'plan']
        risks = [decorate(r) for r in personal if r['kind'] == 'risk' and not is_closed(r)]
        actions = [decorate(r) for r in personal if r['kind'] == 'action' and not is_closed(r)]
        current = today().isoformat()
        for plan in plans:
            outstanding = list(records.find({'kind': 'milestone', 'plan_id': plan['_id'], 'archived': False, 'status': {'$ne': 'Complete'}}))
            plan['outstanding'] = len(outstanding)
            plan['overdue'] = plan['overdue_milestones']
        plans.sort(key=lambda r: (-r['overdue'], -r['outstanding'], r['title'].casefold()))
        risks.sort(key=lambda r: (-r['residual_score'], r['title'].casefold()))
        actions.sort(key=lambda r: (r['due_date'], r['title'].casefold()))
        groups = [('My plans', 'plan', plans), ('My risks', 'risk', risks), ('My actions', 'action', actions)]
        return render('dashboard', title='My workspace', groups=groups,
            overdue_actions=sum(r['due_date'] < current for r in actions),
            overdue_milestones=sum(r['overdue'] for r in plans), today_date=current)

    @bp.get('/planning/progress-report')
    @protected
    def progress_report():
        calendar, selected, _ = period_context(request.args.get('period_id') or None)
        if selected is None:
            selected = max((p for p in calendar if p['start'] <= today().isoformat()), key=lambda p:p['start'], default=calendar[0])
        area = request.args.get('area', '')
        if area and area not in (*LDG_AREAS, UNKNOWN_AREA): abort(400)
        scope = request.args.get('view', 'all')
        if scope not in ('mine', 'all'): abort(400)
        # One read for records and their audit fields; avoid a database round trip per plan/child.
        data = list(records.find({'archived':False}, {'legacy_source':0, 'comments':0, 'assignment_events':0, '_initial_milestones':0}))
        units = hierarchy.all()
        unit_map = {u['_id']:u for u in units}
        explicit_business = any(key in request.args for key in BUSINESS_KEYS)
        business = {key:request.args.get(key, '') if explicit_business else g.user.get(key, '') or ''
                    for key in BUSINESS_KEYS}
        if not explicit_business:
            business['subfunction_id'] = ''
        parent = ''
        for key, kind in zip(BUSINESS_KEYS, ('organisation','function','subfunction')):
            selected_unit = unit_map.get(business[key])
            if business[key] and (not selected_unit or selected_unit['kind'] != kind or selected_unit['parent'] != parent):
                if explicit_business: abort(400)
                business[key] = ''  # A removed profile area must not silently select another business.
            parent = business[key]
        plan_map = {r['_id']:r for r in data if r['kind']=='plan'}
        used_units = {value for r in data for value in report_business(r, plan_map).values() if value}
        used_units.update(value for value in business.values() if value)
        for uid in list(used_units):
            unit = unit_map.get(uid)
            while unit and unit.get('parent'):
                used_units.add(unit['parent'])
                unit = unit_map.get(unit['parent'])
        report = build_progress(data, calendar, list(db.users.find({}, {'name':1,'email':1})), rules(), today(), selected,
                                mine=g.user if scope=='mine' else None, area=area, business=business)
        report['scope'] = ' / '.join(unit_map[value]['name'] for value in business.values() if value) or 'All businesses'
        if scope == 'mine': report['scope'] += ' · My portfolio'
        if area: report['scope'] += ' · ' + region_names().get(area,area)
        return render('progress_report', title='Progress report', progress=report, selected_period=selected['_id'],
                      report_business=business, report_units=[u for u in units if u['_id'] in used_units],
                      report_scope=scope, report_area=area, report_areas=(*LDG_AREAS, UNKNOWN_AREA))

    def my_plan_query():
        uid,email=str(g.user['_id']),g.user.get('email')
        matches=[{role+'_id':uid} for role in ('accountable','responsible','lead')]
        if email: matches += [{role+'_email':email} for role in ('accountable','responsible','lead')]
        return {'$or':matches}

    def responsible_plan_query():
        matches=[{'responsible_id':str(g.user['_id'])}]
        if g.user.get('email'):
            matches.append({'responsible_email':g.user['email'],'responsible_id':{'$in':['',None]}})
        return {'$or':matches}

    @bp.get('/planning/rail-locations')
    @protected
    def rail_location_search():
        return {'locations':search_locations(request.args.get('q','')), 'source_date':'2025-12-01'}

    def route_feedback(ids=None, loaded=None):
        # This is a read-only, permission-filtered projection, not a visit to a
        # feedback case: loading the map must never send email or create work.
        if not can_manage_feedback(): return []
        query = {'deleted':{'$ne':True}}
        if ids is not None:
            ids = [rid.removeprefix('feedback-case-') for rid in ids
                   if re.fullmatch(r'feedback-case-[a-f0-9]{32}',rid)]
            if not ids: return []
            query['_id'] = {'$in':ids}
        fields = ('reference','title','status','assigned_to','ldg_area','location',
                  'headcodes','headcode_services','headcode_operator_id',*LOCATION_FIELDS)
        cases = list(db.feedback_cases.find(query,{key:1 for key in fields}))
        if not cases: return []
        owner_ids = [ObjectId(c['assigned_to']) for c in cases if ObjectId.is_valid(c.get('assigned_to',''))]
        names = {str(p['_id']):p['name'] for p in db.users.find({'_id':{'$in':owner_ids}},{'name':1})}
        units = loaded['units'] if loaded is not None else {u['_id']:u for u in db.org_units.find(
            {'kind':'organisation'},{'name':1})}
        result=[]
        for case in cases:
            geo=geography(feedback_geography(case))
            result.append({'_id':'feedback-case-'+case['_id'],'feedback_id':case['_id'],
                'kind':'feedback','title':case['title'],'reference':case['reference'],
                'status':case['status'],'route_status':case['status'],
                'route_owner':names.get(case.get('assigned_to'),'Unassigned'),
                'rag':None,'system_model_name':'Not applicable',**geo,
                'performance_region':region_names().get(geo['route_area'],geo['route_area']),
                **decorate_services(geo,units)})
        return result

    @bp.get('/planning/route-records')
    @protected
    def route_records():
        ids=list(dict.fromkeys(request.args.getlist('id')))
        if not ids or len(ids)>25 or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', rid) for rid in ids):
            abort(400)
        source=list(records.find({'_id':{'$in':ids},'archived':False,
            'kind':{'$in':['plan','risk','opportunity']}}, SUMMARY_EXCLUSIONS))
        return map_record_details(source,ids,include_feedback=True)

    def map_record_details(source, ids, *, include_feedback=False):
        loaded=load_summary_data(db, source)
        config=rules()
        items=[]
        for item in sorted(source, key=lambda r:ids.index(r['_id'])):
            r=decorate(item,config=config,loaded=loaded)
            status=(('Complete' if r['rag']=='Complete' else 'Active') if r['kind']=='plan'
                    else r.get('display_status',r.get('status','Open')))
            items.append({'id':r['_id'],'reference':r.get('reference',''),'title':r['title'],'kind':r['kind'],
                'status':status,'rag':r['rag'],'explanation':r.get('rag_explanation',''),
                'owner':(r.get('raised_by') or 'Not recorded') if r['kind']=='opportunity' else r['owner_name'],
                'location':r['specific_location'],'region':r['performance_region'],'headcodes':r['headcodes_with_operators'],
                'url':nav_url('planning.detail',rid=r['_id'])})
        for r in route_feedback(ids,loaded) if include_feedback else []:
            items.append({'id':r['_id'],'reference':r['reference'],'title':r['title'],'kind':'feedback',
                'status':r['route_status'],'rag':None,'explanation':'','owner':r['route_owner'],
                'location':r['specific_location'],'region':r['performance_region'],'headcodes':r['headcodes_with_operators'],
                'url':nav_url('feedback.detail',fid=r['feedback_id'])})
        return {'records':sorted(items,key=lambda r:ids.index(r['id']))}

    @bp.get('/planning/route-overview')
    @protected
    def route_overview():
        types={'plan':'Plans','risk':'Risks','opportunity':'Problem statements'}
        config=rules()
        source=list(records.find({'archived':False,'kind':{'$in':list(types)}}, SUMMARY_EXCLUSIONS))
        loaded=load_summary_data(db, source)
        items=[decorate(r,config=config,loaded=loaded) for r in source]
        for item in items:
            item['route_owner']=(item.get('raised_by') or 'Not recorded') if item['kind']=='opportunity' else item['owner_name']
            item['route_status']=(('Complete' if item['rag']=='Complete' else 'Active') if item['kind']=='plan'
                                  else item.get('display_status',item.get('status','Open')))
        if can_manage_feedback():
            types['feedback']='Feedback'
            items.extend(route_feedback(loaded=loaded))
        statuses=sorted({r['route_status'] for r in items})
        models=sorted({r['system_model_name'] for r in items})
        filters={k:request.args.get(k,'').strip()[:200] for k in ('area','type','status','model','rag','q','headcode','headcode_operator')}
        selected_types=request.args.getlist('types') if request.args.get('types_set')=='1' else ([filters['type']] if filters['type'] else list(types))
        # Older bookmarks may still request actions; omit that retired map type.
        if not set(selected_types)<=set(types)|{'action'}: abort(400)
        selected_types=[kind for kind in selected_types if kind in types]
        if filters['area'] and filters['area'] not in (*LDG_AREAS,UNKNOWN_AREA): abort(400)
        filtered=[]
        for r in items:
            if filters['status'] and r['route_status']!=filters['status']: continue
            if filters['model'] and r['system_model_name']!=filters['model']: continue
            rating=(r['rag'] or 'Not scored') if r['kind'] not in ('opportunity','feedback') else 'Not applicable'
            if filters['rag'] and rating!=filters['rag']: continue
            if not matches_service(r, filters['headcode'], filters['headcode_operator']): continue
            haystack=' '.join([r['title'],r.get('reference',''),r['specific_location'],r['headcodes_display']]).casefold()
            if filters['q'] and filters['q'].casefold() not in haystack: continue
            if filters['area'] and r['route_area']!=filters['area']: continue
            filtered.append(r)
        filtered.sort(key=lambda r:(list(types).index(r['kind']),r['title'].casefold()))
        selected=[r for r in filtered if r['kind'] in selected_types]
        map_records=[{'id':r['_id'],'kind':r['kind'],'lat':r['map_latitude'],'lon':r['map_longitude'],
                      'location':r['specific_location']} for r in filtered]
        register=headcode_register(items)
        operator_groups={}
        for row in register:
            group=operator_groups.setdefault(row['operator_id'],{'id':row['operator_id'],'name':row['operator_name'],'headcodes':[]})
            group['headcodes'].append(row)
        operator_columns=sorted(operator_groups.values(),key=lambda group:(not bool(group['id']),group['name'].casefold()))
        return render('route_overview',title='Route overview',items=filtered,selected_items=selected,
            route_filters=filters,route_statuses=statuses,route_models=models,route_types=types,selected_types=selected_types,
            route_areas=(*LDG_AREAS,UNKNOWN_AREA),map_records=map_records,
            operator_columns=operator_columns,headcode_rows=register,headcode_issue_count=sum(bool(r['unplanned_issues']) for r in register),
            headcode_repeat_count=sum(r['independent_records']>1 for r in register))

    @bp.get('/planning/attention')
    @protected
    def attention():
        query={**scope_query(request.args),'kind':'plan'}
        if request.args.get('view')=='mine': query.update(my_plan_query())
        if request.args.get('system_model_id'): query['system_model_id']=request.args['system_model_id']
        rows=[]
        for raw in records.find(query):
            p=decorate(raw)
            p['route_area']=p.get('ldg_area') or p.get('problem_context',{}).get('ldg_area') or 'Not classified'
            if request.args.get('area') and p['route_area']!=request.args['area']: continue
            if request.args.get('reason') and not any(f['code']==request.args['reason'] for f in p['attention_flags']): continue
            if p['needs_attention']: rows.append(p)
        rows.sort(key=lambda p:(-(p['rag']=='Red'),-p['missed_original_milestones'],-p['overdue_milestones'],-len(p['attention_flags']),p['title'].casefold()))
        unlinked=[]
        for r in records.find({**scope_query(request.args),'kind':{'$in':['action','risk']},'plan_id':{'$in':[None,'']},'status':{'$nin':list(CLOSED_STATUSES)}}):
            if request.args.get('area') or request.args.get('system_model_id'): continue
            if request.args.get('view')=='mine' and r.get('owner_id')!=str(g.user['_id']) and r.get('owner_email')!=g.user.get('email'): continue
            item=decorate(r)
            item['attention_flags']=[]
            if r['kind']=='action' and item['rag']=='Red': item['attention_flags'].append({'code':'overdue','text':'Action overdue.'})
            if r['kind']=='risk' and item['rag']=='Red': item['attention_flags'].append({'code':'risk','text':'High residual risk.'})
            if not any(r.get(k) for k in ('owner_id','owner_email','external_owner')): item['attention_flags'].append({'code':'owner','text':'Assign an owner.'})
            if item['attention_flags'] and (not request.args.get('reason') or any(f['code']==request.args['reason'] for f in item['attention_flags'])): unlinked.append(item)
        return render('attention',title='Needs attention',items=rows,unlinked=unlinked)

    @bp.get('/planning/updates')
    @editor
    def periodic_updates():
        plans=[decorate(p) for p in records.find({'kind':'plan','archived':False,**responsible_plan_query()}).sort('title',1)]
        return render('periodic_updates',title='Update my plans',items=plans)

    @bp.post('/planning/plan/<rid>/review')
    @editor
    def review_plan(rid):
        old=records.find_one({'_id':rid,'kind':'plan','archived':False,**responsible_plan_query()})
        if not old: abort(403)
        ajax=request.headers.get('X-Requested-With')=='XMLHttpRequest'
        try:
            revision=number(request.form.get('revision'),1,2147483647)
            mode=request.form.get('review_mode')
            if mode not in ('updated','no_change'): raise ValueError('Choose an update or Reviewed — no change.')
            value={}
            if mode=='updated':
                value={key:text(request.form,key,label,required=required,maximum=5000) for key,label,required in [
                    ('progress_summary','Progress since last review',True),('next_step','Next step',True),('blocker','Blocker',False)]}
            when=stamp()
            _,period,_=period_context()
            value.update(last_reviewed_at=when,last_reviewed_by=str(g.user['_id']),last_review_period_id=period['_id'] if period else '')
            message='Reviewed — no change.' if mode=='no_change' else 'Progress: '+value['progress_summary']+'\nNext step: '+value['next_step']+('\nBlocker: '+value['blocker'] if value['blocker'] else '')
            before={k:old.get(k) for k in value if k not in ('last_reviewed_at','last_reviewed_by')}
            after={k:v for k,v in value.items() if k not in ('last_reviewed_at','last_reviewed_by')}
            result=records.update_one({'_id':rid,'revision':revision,'archived':False,**responsible_plan_query()},
                {'$set':{**value,'updated':when},'$inc':{'revision':1},
                 '$push':{'history':event('Reviewed — no change' if mode=='no_change' else 'Periodic update',before,after,message)}})
            if not result.matched_count:
                if ajax: return {'error':'This plan changed since you opened it. Your entries are retained; reload the plan before retrying.'},409
                abort(409)
            if ajax:
                refreshed=decorate(records.find_one({'_id':rid}))
                return {'saved':True,'revision':revision+1,'reviewed':when.astimezone(ZoneInfo('Europe/London')).strftime('%d %b %Y %H:%M'),'rag':refreshed['rag'] or 'Not scored','rag_explanation':refreshed['rag_explanation'],'last_reviewed_date':refreshed['last_reviewed_date'],'review_state':refreshed['review_state'],'attention':[f['text'] for f in refreshed['attention_flags']]}
            flash('Review saved for '+old['title']+'.')
            return redirect(url_for('planning.periodic_updates'),303)
        except ValueError as exc:
            if ajax: return {'error':str(exc)},400
            plans=[decorate(p) for p in records.find({'kind':'plan','archived':False,**responsible_plan_query()}).sort('title',1)]
            return render('periodic_updates',title='Update my plans',items=plans,error=str(exc),failed_id=rid),400

    def owner_query(uid='', email=''):
        matches=[{'owner_id':uid}] if uid else []
        if email:
            matches.append({'owner_email':email,'owner_id':{'$in':['',None]}})
        return {'$or':matches} if matches else {'_id':{'$in':[]}}

    def my_work_query(kind):
        if kind=='plan': return my_plan_query()
        uid,email=str(g.user['_id']),g.user.get('email','')
        query=owner_query(uid,email)
        if kind=='risk' and email:
            query['$or'].append({'additional_owners.email':email})
        return query

    def selected_owner_query(value):
        if value=='none':
            return {'owner_id':{'$in':['',None]},'owner_email':{'$in':['',None]},'external_owner':{'$in':['',None]}}
        prefix,_,identity=value.partition(':')
        if prefix=='user' and ObjectId.is_valid(identity):
            person=db.users.find_one({'_id':ObjectId(identity)}, {'email':1})
            return owner_query(identity,person.get('email','') if person else '')
        if prefix=='email' and identity: return owner_query(email=identity)
        if prefix=='external' and identity:
            return {'owner_id':{'$in':['',None]},'owner_email':{'$in':['',None]},'external_owner':identity}
        return {'_id':{'$in':[]}}

    def action_owner_choices():
        users=list(db.users.find({}, {'name':1,'email':1}))
        by_id={str(u['_id']):u for u in users}
        by_email={u.get('email'):u for u in users if u.get('email')}
        choices={}
        for record in records.find({'kind':'action'}, {'owner_id':1,'owner_email':1,'external_owner':1,'legacy_source.contacts.owner':1}):
            uid,email=record.get('owner_id',''),record.get('owner_email','')
            person=by_id.get(uid) if uid else by_email.get(email)
            if person:
                key='user:'+str(person['_id'])
                label=person.get('name') or person.get('email') or 'Unnamed owner'
                if person.get('email'): label+=' · '+person['email']
            elif uid: key,label='user:'+uid,contact_name(record,'owner') or 'Previous owner'
            elif email: key,label='email:'+email,contact_name(record,'owner') or email
            elif record.get('external_owner'): key,label='external:'+record['external_owner'],record['external_owner']
            else: key,label='none','Unassigned'
            choices[key]=label
        return sorted(choices.items(),key=lambda item:item[1].casefold())

    def listing_query(kind, active_export=False):
        query=scope_query({} if kind in ('opportunity','action') else request.args)
        query['kind']=kind
        if not active_export and request.args.get('archived')=='1': query['archived']=True
        if kind in ('risk', 'action'):
            status_filter = request.args.get('status') or 'open'
            if status_filter == 'open': query['status'] = {'$nin': list(CLOSED_STATUSES)}
            elif status_filter == 'late' and kind == 'action':
                query.update(status={'$nin': list(CLOSED_STATUSES)}, due_date={'$lt': today().isoformat()})
            elif status_filter == 'closed': query['status'] = {'$in': list(CLOSED_STATUSES)}
            elif status_filter != 'all': abort(400)
        term=request.args.get('q','').strip()[:120]
        if kind in ('plan','risk','action') and request.args.get('view')!='all':
            query.update(my_work_query(kind))
        if kind=='opportunity' and request.args.get('mine'): query['created_by']=str(g.user['_id'])
        if request.args.get('plan_id'): query['plan_id']=request.args['plan_id']
        if kind=='plan' and request.args.get('system_model_id'): query['system_model_id']=request.args['system_model_id']
        if kind=='opportunity':
            for key in ('wsm_area','ldg_area','status'):
                if request.args.get(key): query[key]=request.args[key]
        if kind=='action':
            forum=request.args.get('forum_id')
            if forum: query['forum_id']={'$in':['',None]} if forum=='__none__' else forum
            if request.args.get('owner'):
                query={'$and':[query,selected_owner_query(request.args['owner'])]}
        if term:
            search = {'$regex': re.escape(term), '$options': 'i'}
            matches = [{'title': search}, {'reference': search}]
            if kind in ('plan', 'risk', 'action'):
                people = list(db.users.find({'$or': [{'name': search}, {'email': search}]}, {'email': 1}))
                ids = [str(person['_id']) for person in people]
                emails = [person['email'] for person in people if person.get('email')]
                roles = ('accountable', 'responsible', 'lead') if kind == 'plan' else ('owner',)
                for role in roles:
                    if ids:
                        matches.append({role + '_id': {'$in': ids}})
                    unlinked = {role + '_id': {'$in': ['', None]}}
                    addresses = [{role + '_email': search}]
                    if emails:
                        addresses.append({role + '_email': {'$in': emails}})
                    matches.append({'$and': [unlinked, {'$or': addresses}]})
                    # Imported names count only while they describe the current assignment.
                    source = 'legacy_source.contacts.' + role
                    matches.append({'$and': [unlinked, {source + '.name': search},
                        {role + '_email': {'$nin': ['', None]}},
                        {'$expr': {'$eq': [
                            {'$toLower': {'$ifNull': ['$' + role + '_email', '']}},
                            {'$toLower': {'$ifNull': ['$' + source + '.email', '']}}]}}]})
                if kind != 'plan':
                    matches.append({'owner_id': {'$in': ['', None]},
                        'owner_email': {'$in': ['', None]}, 'external_owner': search})
                if kind == 'risk':
                    matches.extend([{'additional_owners.name': search}, {'additional_owners.email': search}])
                    if emails:
                        matches.append({'additional_owners.email': {'$in': emails}})
            query = {'$and': [query, {'$or': matches}]}
        return query

    @bp.get('/planning/<kind>/map-records')
    @protected
    def list_map_records(kind):
        if kind not in ('plan','risk','opportunity'): abort(404)
        ids=list(dict.fromkeys(request.args.getlist('id')))
        if not ids or len(ids)>25 or any(not re.fullmatch(r'[A-Za-z0-9_-]{1,200}',rid) for rid in ids): abort(400)
        source=list(records.find({'$and':[listing_query(kind),{'_id':{'$in':ids}}]},SUMMARY_EXCLUSIONS))
        return map_record_details(source,ids)

    @bp.get('/planning/<kind>')
    @protected
    def listing(kind):
        if kind not in KINDS: abort(404)
        if kind=='milestone': return redirect(url_for('planning.listing',kind='plan'),302)
        query=listing_query(kind)
        mine_only=kind in ('plan','risk','action') and request.args.get('view')!='all'
        count = records.count_documents(query)
        index = max(1, min(request.args.get('page', 1, type=int), 100000))
        map_view = request.args.get('map')=='1' and kind in ('plan','risk','opportunity')
        map_records = []
        if map_view:
            source = list(records.find(query,SUMMARY_EXCLUSIONS))
            loaded, config = load_summary_data(db,source), rules()
            data = [decorate(r,config=config,loaded=loaded) for r in source]
            map_records = [{'id':r['_id'],'kind':kind,'lat':r['map_latitude'],'lon':r['map_longitude'],
                            'location':r['specific_location']} for r in data]
        else:
            data = [decorate(r) for r in records.find(query).sort('updated', -1).skip((index - 1) * 30).limit(30)]
        filter_args = {key:request.args[key] for key in ('q','view','mine','archived','outstanding','org_id',
            'function_id','subfunction_id','system_model_id','wsm_area','ldg_area','status','plan_id') if key in request.args}
        map_toggle_url = url_for('planning.listing',kind=kind,**filter_args,**({'page':index} if index>1 else {}),**({} if map_view else {'map':'1'}))
        def page_url(n):
            return url_for('planning.listing', kind=kind, **{**request.args.to_dict(), 'page': n})
        toggle_args={k:v for k,v in request.args.items() if k not in ('page','mine','view')}
        toggle_url=url_for('planning.listing',kind=kind,view='all' if mine_only else 'mine',**toggle_args)
        return render('list', mine_only=mine_only, toggle_url=toggle_url, title=('My '+KINDS[kind].lower() if mine_only else KINDS[kind]), kind=kind, items=data, total=count, number=index,
                      map_view=map_view, map_toggle_url=map_toggle_url, map_records=map_records,
                      map_details_url=url_for('planning.list_map_records',kind=kind,**filter_args) if map_view else '',
                      action_owners=action_owner_choices() if kind=='action' else [],
                      action_forums=list(lookups.find({'kind':'forum'},{'name':1,'active':1}).sort('name',1)) if kind=='action' else [],
                      prev_url=page_url(index-1) if index > 1 else None, next_url=page_url(index+1) if index * 30 < count else None)

    def closure_values(kind, value, old, comment):
        if kind not in ('risk', 'action'):
            return {}
        if is_closed(value) and not is_closed(old or {}):
            if not comment:
                raise ValueError('Add a comment explaining why the risk is closed.' if kind == 'risk'
                                 else 'Add a comment explaining how the action was completed.')
            return {'closed_at': stamp(), 'closed_by': str(g.user['_id']), 'closure_comment': comment}
        if old and is_closed(old) and not is_closed(value):
            return {'closed_at': None, 'closed_by': '', 'closure_comment': ''}
        return {}

    def payload(kind, form, old=None, *, geography_source=None):
        location_values={}
        if kind in ('plan','risk','action','opportunity'):
            previous=old or geography_source or {}
            area=form.get('ldg_area',previous.get('ldg_area',''))
            if area and area not in LDG_AREAS: raise ValueError('Select a valid Performance Region.')
            location_values={'ldg_area':area,
                **location_payload(form,previous), **service_payload(form,previous,hierarchy.units)}
        if kind == 'opportunity':
            value = {'title': text(form, 'title', 'Problem title', True, 200),
                     'problem': text(form, 'problem', 'Problem statement', True),
                     'evidence': text(form, 'evidence', 'Further detail / evidence'),
                     'raised_by': text(form, 'raised_by', 'Raised by', True, 150),
                     'date_raised': iso_date(form, 'date_raised', 'Date raised')}
            for key, options in [('wsm_area', WSM_MODELS), ('ldg_area', LDG_AREAS), ('source_organisation', ORGANISATIONS)]:
                value[key] = form.get(key, '')
                if value[key] not in options:
                    raise ValueError('Select a valid ' + key.replace('_',' ') + '.')
            for key,label in IMPACT_FIELDS:
                value[key] = form.get(key, '')
                if value[key] not in IMPACTS: raise ValueError('Select ' + label + '.')
            value['effort_score'] = number(form.get('effort_score'), 1, 10)
            org = next((u for u in hierarchy.choices() if u['kind']=='organisation' and u['name']==ORGANISATIONS[value['source_organisation']]), None)
            if not org: raise ValueError('The selected organisation is unavailable in Settings.')
            value.update(org_id=org['_id'], org=org['name'], function_id='', function='', subfunction_id='', subfunction='')
            value['status'] = old.get('status','Open') if old else 'Open'
            value.update(location_values)
            return value
        value = {'title': text(form, 'title', 'Milestone' if kind == 'milestone' else 'Title', True, 2000 if kind == 'milestone' else 200)}
        for key, label in TEXT_FIELDS[kind]:
            value[key] = old.get(key, '') if old and kind == 'milestone' and key not in form else text(form, key, label, required=kind == 'opportunity' and key in ('problem', 'proposal'))
        if kind == 'plan':
            value.update(hierarchy.path(form.get('org_id'), form.get('function_id'), form.get('subfunction_id')))
            value['sketch_url'] = clean_url(value['sketch_url'])
            model_id = form.get('system_model_id', old.get('system_model_id', '') if old else '')
            model = lookups.find_one({'_id': model_id, 'kind': 'system_model'}) if model_id else None
            if model_id and (not model or (not model['active'] and (not old or old.get('system_model_id') != model_id))):
                raise ValueError('Select an active System Performance Model category.')
            value['system_model_id'] = model_id

            for key in ('accountable_id', 'responsible_id', 'lead_id'):
                value.update(assignments.resolve(form, key))
            if old:
                for system in SUBSCRIPTION_SYSTEMS:
                    key='subscribe_'+system
                    value[key] = form.get(key)=='1' if form.get('subscription_fields')=='1' else bool(old.get(key))
            value['flags'] = form.getlist('flags')
            allowed = {r['_id'] for r in lookups.find({'kind': 'flag', 'active': True})}
            if not set(value['flags']) <= allowed:
                raise ValueError('Choose an available plan flag.')
        else:
            plan_id = form.get('plan_id', '')
            linked = records.find_one({'_id': plan_id, 'kind': 'plan', 'archived': False}) if plan_id else None
            if (plan_id and not linked) or (kind == 'milestone' and not linked):
                raise ValueError('Select an active plan.')
            value['plan_id'] = plan_id
            if kind != 'opportunity':
                value.update(assignments.resolve(form, 'owner_id'))
                value['external_owner'] = (old.get('external_owner', '') if old and kind == 'milestone' and 'external_owner' not in form else text(form, 'external_owner', 'External owner', maximum=150)) if not value['owner_id'] else ''
            if kind == 'milestone':
                value['period_id'] = form.get('period_id', '')
                if not periods.find_one({'_id': value['period_id']}):
                    raise ValueError('Select a reporting period.')
                status = form.get('status')
                if status not in MILESTONE_STATUSES and not (old and old['status'] == OVERDUE and status == OVERDUE):
                    raise ValueError('Select a milestone status. Overdue is set by the system.')
                value['status'] = status
                original, source = baseline(old) if old else (value['period_id'], 'captured_at_creation')
                value.update(original_period_id=original, baseline_source=source)
                if old and value['period_id'] != old['period_id'] and not text(form,'comment','Reason for changing completion period'):
                    raise ValueError('Give a reason for changing the completion period / year.')
            elif kind == 'risk':
                value['from_date'] = iso_date(form, 'from_date', 'Risk start date')
                value['to_date'] = iso_date(form, 'to_date', 'Risk end date')
                if value['from_date'] > value['to_date']:
                    raise ValueError('Risk end date must be on or after its start date.')
                for key in ('inherent_impact', 'inherent_likelihood', 'residual_impact', 'residual_likelihood'):
                    value[key] = number(form.get(key), 1, 5)
                value['status'] = form.get('status', 'Open')
            elif kind == 'action':
                value['due_date'] = iso_date(form, 'due_date', 'Expected completion date')
                value['forum_id'] = form.get('forum_id', '')
                if value['forum_id'] and not lookups.find_one({'_id': value['forum_id'], 'kind': 'forum', 'active': True}):
                    raise ValueError('Select an active forum.')
                value['status'] = form.get('status', 'Open')
                if old and not is_closed(value) and db.feedback_cases.find_one(
                        {'$or': [{'_id': {'$in': list(old.get('feedback_ids', [])) + ([old['source_feedback_id']] if old.get('source_feedback_id') else [])}}, {'linked_ids': old['_id']}], 'status': 'Closed', 'deleted': {'$ne': True}}):
                    raise ValueError('Reopen the linked feedback before reopening this action.')
            elif kind == 'opportunity':
                value['priority'] = form.get('priority', 'Medium')
                value['status'] = form.get('status', 'New')
                if value['priority'] not in ('Low', 'Medium', 'High') or value['status'] not in OPPORTUNITY_STATUSES:
                    raise ValueError('Select a valid priority and status.')
            if kind in ('risk', 'action'):
                if is_closed(value): value['status'] = 'Closed'
                if value['status'] not in ('Open', 'Closed'):
                    raise ValueError('Select Open or Complete; Late is calculated automatically.' if kind == 'action'
                                     else 'Select Open or Closed.')
                value.update(closure_values(kind, value, old, text(form, 'comment', 'Comment')))
            membership = hierarchy.profile(linked) if linked else None
            if kind == 'action' and value.get('owner_id'):
                person = db.users.find_one({'_id': ObjectId(value['owner_id'])})
                membership = hierarchy.profile(person) or membership
            value.update(membership or hierarchy.path(form.get('org_id'), form.get('function_id'), form.get('subfunction_id')))
        value.update(location_values)
        return value

    def plan_creation_token():
        signer = URLSafeSerializer(current_app.secret_key, salt='new-plan')
        return request.form.get('creation_token') or signer.dumps({'id':uuid.uuid4().hex,'user':str(g.user['_id'])})

    def prepare_feedback_review(case, person):
        membership = hierarchy.profile(person)
        if not membership:
            raise ValueError("Set the feedback owner's organisation, function and sub-function in Settings before allocating a review.")
        geography_values = feedback_geography(case)
        form = MultiDict({**membership, **{k:v if v is not None else '' for k,v in geography_values.items()
                                          if k not in ('headcodes','headcode_services','headcode_operator_id')},
            'title':('Review feedback '+case['reference']+' · '+case['title'])[:200],
            'description':'Review feedback '+case['reference']+'. Record the outcome in Feedback and respond if requested. '
                          'Complete this action with a comment when the review is finished.',
            'owner_id':str(person['_id']), 'due_date':response_due(case), 'status':'Open',
            'forum_id':ensure_feedback_forum(db)['_id'],
            'headcode_rows_present':'1'})
        form.setlist('service_headcode',[r['headcode'] for r in geography_values['headcode_services']])
        form.setlist('service_operator_id',[r['operator_id'] for r in geography_values['headcode_services']])
        value = payload('action',form)
        return {**value, 'source_feedback_id':case['_id'], 'source_feedback_reference':case['reference'],
                'feedback_review':True, 'feedback_response_due_date':response_due(case)}

    def sync_feedback_review(case):
        pending = case['pending_review_assignment']
        rid = 'feedback-review-'+case['_id']
        value = dict(pending['values']) if pending['values'] else None
        # Pending assignments from an earlier release also receive the default forum.
        if value and not value.get('forum_id'):
            value['forum_id'] = ensure_feedback_forum(db)['_id']
        audit = {'at':pending['at'], 'by':pending['by'], 'name':pending['name'],
                 'action':'Feedback review allocated', 'message':'Source: '+case['reference']}
        existing = records.find_one({'_id':rid})
        if not existing and value:
            record = references.prepare({'_id':rid,'kind':'action',**value, 'revision':1, 'archived':False,
                'created':pending['at'],'updated':pending['at'],'created_by':pending['by'],
                'feedback_assignment_revision':pending['sequence'], 'comments':[], 'assignment_events':[],
                'history':[{**audit,'before':{},'after':value}]})
            records.update_one({'_id':rid},{'$setOnInsert':record},upsert=True)
        for attempt in range(3):
            existing = records.find_one({'_id':rid})
            if not existing or is_closed(existing) or existing.get('feedback_assignment_revision',0)>=pending['sequence']:
                break
            patch = ({k:value[k] for k in ('owner_id','owner_email','org_id','org','function_id','function','subfunction_id','subfunction')}
                     if value else {'owner_id':'','owner_email':''})
            before = {k:existing.get(k,'') for k in patch if existing.get(k,'')!=patch[k]}
            changed = {k:patch[k] for k in before}
            update = {'$set':{**patch,'feedback_assignment_revision':pending['sequence'],'updated':pending['at']},
                      '$inc':{'revision':1}}
            if changed:
                update['$push']={'history':{**audit,'before':before,'after':changed}}
            if records.update_one({'_id':rid,'revision':existing['revision'],
                                   'status':{'$nin':list(CLOSED_STATUSES)}},update).matched_count:
                break
        else:
            abort(409)
        patch = {'$unset':{'pending_review_assignment':''}}
        if existing:
            patch['$addToSet']={'linked_ids':rid}
            app.extensions['feedback'].reopen_for_action(existing)
        db.feedback_cases.update_one({'_id':case['_id'],'pending_review_assignment.id':pending['id']},patch)

    app.extensions['feedback'].prepare_review_action = prepare_feedback_review
    app.extensions['feedback'].sync_review_action = sync_feedback_review

    def initial_milestones(plan, form):
        titles = form.getlist('milestone_title')
        if len(titles) > 20: raise ValueError('Add up to 20 milestones when creating a plan.')
        rows = []
        for i, title in enumerate(titles):
            def field(key):
                entries = form.getlist('milestone_' + key)
                return entries[i].strip() if i < len(entries) else ''
            title = title.strip()
            period, contact = field('period'), field('owner')
            if not title and not period and not contact: continue
            if not title or len(title)>2000: raise ValueError('Each milestone needs a title of up to 2,000 characters.')
            if not periods.find_one({'_id':period}): raise ValueError('Select a completion period for each milestone.')
            status = field('status') or 'Not Started'
            if status not in MILESTONE_STATUSES: raise ValueError('Select a valid milestone status.')
            value = {'title':title,'description':'','plan_id':plan['_id'],'period_id':period,'status':status,
                     'original_period_id':period,'baseline_source':'captured_at_creation',
                     'external_owner':'',**assignments.resolve({'owner_contact':contact},'owner_id'),
                     **{key:plan[key] for key in ('org_id','org','function_id','function','subfunction_id','subfunction')}}
            rows.append({'_id':plan['_id']+'-initial-'+str(i),'kind':'milestone',**value,'revision':1,
                'archived':False,'created':stamp(),'updated':stamp(),'created_by':str(g.user['_id']),
                'history':[event('Created with plan',after=value)],'comments':[],
                'assignment_events':assignments.events(value,None,g.user)})
        return rows

    def persist_new_plan(plan, *, send=True):
        # Retain prepared children until every insert succeeds; deterministic IDs make retries safe.
        plan = references.prepare(plan)
        records.update_one({'_id':plan['_id']},{'$setOnInsert':plan},upsert=True)
        saved = records.find_one({'_id':plan['_id']})
        references.ensure(saved)
        for child in saved.get('_initial_milestones',[]):
            child = references.prepare(child)
            records.update_one({'_id':child['_id']},{'$setOnInsert':child},upsert=True)
            references.ensure(records.find_one({'_id':child['_id']}))
            assignments.queue_record(child['_id'], send=send)
        records.update_one({'_id':plan['_id']},{'$unset':{'_initial_milestones':''}})
        assignments.queue_record(plan['_id'], send=send)

    def form_page(kind, record=None, error=None):
        data = request.form if request.method == 'POST' else record or {'raised_by':g.user['name'], 'date_raised':today().isoformat(), 'plan_id': request.args.get('plan_id', ''), **(hierarchy.profile(g.user) or {})}
        if request.method == 'GET' and record and legacy_operator_override(record):
            parent=records.find_one({'_id':record.get('plan_id'), 'kind':'plan'}) if record.get('plan_id') else None
            data={**data, 'headcode_services':geography(record,parent)['headcode_services']}
        return render('form', title=('Edit ' if record else 'New ') + ('problem statement' if kind=='opportunity' else kind), kind=kind, record=record, values=data,
                      plans=list(records.find({'kind': 'plan', 'archived': False}).sort('title', 1)), error=error, creation_token=plan_creation_token() if kind=='plan' and not record else '')

    @bp.route('/planning/feedback/<fid>/create/<kind>', methods=['GET', 'POST'])
    @editor
    def feedback_create(fid, kind):
        if not can_manage_feedback(): abort(403)
        if kind not in CONVERSIONS: abort(404)
        feedback = app.extensions['feedback']
        case = feedback.get(fid)
        review = feedback.review_draft(fid, request.args['review_id']) if request.args.get('review_id') else None
        if review and not review.get('linking') and review['outcome'] != kind: abort(400)
        signer = URLSafeSerializer(current_app.secret_key, salt='feedback-followup')
        creation_token = request.form.get('feedback_creation_token')
        if creation_token:
            try:
                identity = signer.loads(creation_token)
                if identity['fid'] != fid or identity['kind'] != kind or identity['by'] != str(g.user['_id']): abort(400)
                rid = identity['id']
            except (BadSignature, KeyError, TypeError): abort(400)
        elif review and review.get('linking'):
            rid = 'feedback-' + fid + '-' + kind + '-' + review['_id']
        elif request.method == 'GET' and not review:
            rid = 'feedback-' + fid + '-' + kind + '-' + uuid.uuid4().hex
        else:
            rid = 'feedback-' + fid + '-' + kind  # Earlier forms and saved reviews.
        creation_token = creation_token or signer.dumps({'id':rid,'fid':fid,'kind':kind,'by':str(g.user['_id'])})
        def review_return():
            return url_for('feedback.review',fid=fid,draft=review['_id']) if review.get('linking') else url_for('feedback.review_confirm',fid=fid,review_id=review['_id'])
        existing = records.find_one({'_id': rid})
        if existing:
            if request.method == 'POST':
                if kind=='plan' and existing.get('_initial_milestones'):
                    persist_new_plan(existing,send=False)
                feedback.record_link(case, records.find_one({'_id':rid}))
            if review: return redirect(review_return(),303)
            return redirect(nav_url('planning.detail', rid=rid), 303)
        if case['status'] == 'Closed':
            flash('Reopen this feedback before creating follow-up work.')
            return redirect(url_for('feedback.detail', fid=fid), 303)
        error = None
        values = {**(hierarchy.profile(g.user) or {}), 'title': case['title'],
                  'description': case['body'], 'problem': case['body'],
                  'raised_by': submitter_name(case), 'date_raised': (case.get('received_at') or case['created']).date().isoformat(),
                  **feedback_geography(case), 'status': 'Open'}
        if request.method == 'POST':
            values = request.form
            try:
                if request.form.get('source_revision') != str(case['revision']): abort(409)
                value = payload(kind, request.form, geography_source=feedback_geography(case) if kind == 'action' else None)
                if kind == 'action' and not (value.get('owner_id') or value.get('owner_email')):
                    raise ValueError('Assign an owner to review this feedback. A due date is also required.')
                if kind!='plan' and value.get('status') != 'Open':
                    raise ValueError('Create the follow-up as Open so its progress can be tracked.')
                value.update(source_feedback_id=fid, source_feedback_reference=case['reference'])
                record = references.prepare({'_id': rid, 'kind': kind, **value,
                    'revision': 1, 'archived': False, 'created': stamp(), 'updated': stamp(),
                    'created_by': str(g.user['_id']), 'comments': [],
                    'history': [event('Created from feedback', after=value, message='Source: '+case['reference'])],
                    'assignment_events': assignments.events(value, None, g.user)})
                # One record per submitted form, so users can create several of each type.
                if kind == 'plan':
                    record['_initial_milestones'] = initial_milestones(record,request.form)
                    persist_new_plan(record,send=False)
                else:
                    records.update_one({'_id': rid}, {'$setOnInsert': record}, upsert=True)
                saved = records.find_one({'_id': rid})
                feedback.record_link(case, saved)
                assignments.queue_record(rid, send=False)
                flash(CONVERSIONS[kind]+' created and linked. Feedback remains available for follow-up. No email was sent.')
                if review: return redirect(review_return(),303)
                return redirect(nav_url('planning.detail', rid=rid), 303)
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
        return render('form', title='Create '+CONVERSIONS[kind].lower()+' from feedback', kind=kind,
                      record=None, values=values, source_feedback=case, feedback_review=review, feedback_creation_token=creation_token, error=error,
                      plans=list(records.find({'kind': 'plan', 'archived': False}).sort('title', 1))), (400 if error else 200)

    def sync_ilr_actions(review):
        # The source review holds each prepared action until its insert and queueing finish.
        # A retry or reopening the review safely completes an interrupted creation.
        for action in review.get('pending_actions', []):
            records.update_one({'_id': action['_id']}, {'$setOnInsert': action}, upsert=True)
            assignments.queue_record(action['_id'], send=False)
            db.ilr_reviews.update_one({'_id': review['_id']}, {'$pull': {'pending_actions': {'_id': action['_id']}}})

    app.extensions['ilr'].sync_actions = sync_ilr_actions

    @bp.route('/planning/ilr/<rid>/recommendations/<recommendation_id>/create-action', methods=['GET', 'POST'])
    @editor
    def ilr_create_action(rid, recommendation_id):
        ilr = app.extensions['ilr']
        review = ilr.get(rid)
        recommendation = next((item for item in review['recommendations'] if item['id']==recommendation_id), None)
        if not recommendation: abort(404)
        destination = url_for('ilr.detail', rid=rid, _anchor='recommendation-'+recommendation_id)
        signer = URLSafeSerializer(current_app.secret_key, salt='ilr-recommendation-action')
        json_requested = request.accept_mimetypes.best=='application/json'
        def created_response():
            if json_requested:
                current = ilr.get(rid)
                return {'revision': current['revision'], 'recommendation_id': recommendation_id,
                        'actions_html': render_template('ilr_recommendation_actions.html', review=current,
                            card=recommendation, recommendation_actions=ilr.linked_actions(current)),
                        'creation_token': ilr.action_token(current, recommendation)}
            return redirect(destination, 303)
        if request.method=='POST':
            creation_token = request.form.get('ilr_creation_token', '')
            try:
                identity = signer.loads(creation_token)
                if (identity['review']!=rid or identity['recommendation']!=recommendation_id or
                        identity['by']!=str(g.user['_id'])): abort(400)
                action_id = identity['id']
            except (BadSignature, KeyError, TypeError): abort(400)
            if records.find_one({'_id': action_id, 'source_ilr_id': rid,
                                 'source_ilr_recommendation_id': recommendation_id}):
                return created_response()
            # This creates a child; it never overwrites the recommendation. Other
            # meeting edits may happen while it is being drafted. The source must
            # still exist, and ilr.update below protects the concurrent link write.
        else:
            action_id = uuid.uuid4().hex
            creation_token = signer.dumps({'id': action_id, 'review': rid, 'recommendation': recommendation_id,
                                           'by': str(g.user['_id']), 'revision': review['revision']})
        error = None
        values = {**(hierarchy.profile(g.user) or {}), 'title': recommendation['text'][:200],
                  'description': recommendation['text'], 'status': 'Open'}
        if request.method=='POST':
            values = request.form
            try:
                value = payload('action', request.form)
                if value['status']!='Open': raise ValueError('Create the action as Open so its progress can be tracked.')
                value.update(source_ilr_id=rid, source_ilr_reference=review['reference'],
                             source_ilr_recommendation_id=recommendation_id)
                note = text(request.form, 'comment', 'Comment')
                record = references.prepare({'_id': action_id, 'kind': 'action', **value,
                    'revision': 1, 'archived': False, 'created': stamp(), 'updated': stamp(),
                    'created_by': str(g.user['_id']),
                    'comments': [{'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'body': note}] if note else [],
                    'history': [event('Created from ILR recommendation', after=value, message=note)],
                    'assignment_events': assignments.events(value, None, g.user)})
                review = ilr.update(review, {'pending_actions': review.get('pending_actions', [])+[record]},
                    ilr.event('Action created from recommendation', record['reference']+' · '+record['title']))
                sync_ilr_actions(review)
                if not json_requested: flash('Action '+record['reference']+' created and linked to the recommendation.')
                return created_response()
            except (ValueError, HierarchyError) as exc:
                if json_requested: return {'error': str(exc)}, 400
                error = str(exc)
        return render('form', title='Create action from recommendation', kind='action', record=None, values=values,
                      source_ilr=review, ilr_creation_token=creation_token,
                      source_ilr_url=destination, error=error,
                      plans=list(records.find({'kind': 'plan', 'archived': False}).sort('title', 1))), (400 if error else 200)

    @bp.route('/planning/meetings/<mid>/create-action', methods=['GET', 'POST'])
    @editor
    def meeting_create_action(mid):
        meetings = app.extensions['meetings']
        meeting = meetings.get(mid)
        meetings.require_forum(meeting['forum_id'], write=True)
        destination = url_for('meetings.detail', mid=mid, _anchor='meeting-actions')
        signer = URLSafeSerializer(current_app.secret_key, salt='meeting-action')
        modal = request.args.get('modal') == '1'
        conflict_message = 'This meeting changed while you were editing. Your notes are still on this page. Copy any unfinished notes before refreshing the meeting.'

        def action_saved(action, identity):
            if not modal:
                flash('Action ' + action['reference'] + ' created in the shared Actions tracker.')
                return redirect(destination, 303)
            current = meetings.get(mid)
            return jsonify(message='Action ' + action['reference'] + ' created in the shared Actions tracker.',
                previous_revision=identity['revision'], revision=current['revision'],
                conflict=current['revision'] != identity['revision'] + 1,
                html=render_template('meeting_action_update.html', meeting=current, actions=meetings.actions([current]),
                    gaps=meetings.gaps(current), uk_datetime=lambda value: value.astimezone(ZoneInfo('Europe/London')).strftime('%d %b %Y, %H:%M %Z')))

        error = None
        creation_token = request.form.get('meeting_creation_token', '')
        if request.method == 'POST':
            try:
                identity = signer.loads(creation_token)
                if (identity['meeting'] != mid or identity['by'] != str(g.user['_id']) or
                        not re.fullmatch(r'[a-f0-9]{32}', identity['id'])):
                    abort(400)
                if modal and (type(identity.get('revision')) is not int or identity.get('item_id', '') != request.args.get('item_id', '')):
                    abort(400)
            except (BadSignature, KeyError, TypeError):
                abort(400)
            existing = records.find_one({'_id': identity['id'], 'source_meeting_id': mid, 'kind': 'action'})
            if existing:
                return action_saved(existing, identity)
        else:
            identity = {'id': uuid.uuid4().hex, 'meeting': mid, 'by': str(g.user['_id'])}
            if modal:
                try:
                    revision = int(request.args.get('meeting_revision', ''))
                except ValueError:
                    abort(400)
                if revision != meeting['revision']:
                    return jsonify(error=conflict_message, conflict=True), 409
                identity.update(revision=revision, item_id=request.args.get('item_id', ''))
            creation_token = signer.dumps(identity)
        if modal and identity['revision'] != meeting['revision']:
            return jsonify(error=conflict_message, conflict=True), 409
        item = next((item for item in meeting['agenda'] if item['id'] == request.args.get('item_id')), None)
        if request.args.get('item_id') and not item:
            abort(404)
        values = {**(hierarchy.profile(g.user) or {}), 'title': item['title'] if item else '',
                  'description': item['outcome'] if item else '', 'status': 'Open', 'forum_id': meeting['forum_id']}
        if request.method == 'POST':
            values = request.form
            try:
                meetings.editable(meeting)
                value = payload('action', request.form)
                if value['status'] != 'Open':
                    raise ValueError('Create the action as Open so its progress can be tracked.')
                if value['forum_id'] != meeting['forum_id']:
                    raise ValueError('Keep the meeting forum on its action.')
                if not any(value.get(key) for key in ('owner_id', 'owner_email', 'external_owner')):
                    raise ValueError('Assign an owner to this meeting action.')
                value.update(source_meeting_id=mid, source_meeting_reference=meeting['reference'])
                if item:
                    value['source_meeting_agenda_id'] = item['id']
                note = text(request.form, 'comment', 'Comment')
                action = references.prepare({'_id': identity['id'], 'kind': 'action', **value,
                    'revision': 1, 'archived': False, 'created': stamp(), 'updated': stamp(),
                    'created_by': str(g.user['_id']),
                    'comments': [{'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'body': note}] if note else [],
                    'history': [event('Created from meeting', after=value, message=note)],
                    'assignment_events': assignments.events(value, None, g.user)})
                meeting = meetings.update(meeting, identity['revision'] if modal else meeting['revision'],
                    {'pending_actions': meeting.get('pending_actions', []) + [action], 'actions_reviewed': False},
                    'Meeting action created', action['reference'] + ' · ' + action['title'])
                meetings.sync_actions(meeting)
                return action_saved(action, identity)
            except Conflict:
                if not modal:
                    raise
                return jsonify(error=conflict_message, conflict=True), 409
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
        return render('form', title='Create meeting action', kind='action', record=None, values=values,
            source_meeting=meeting, meeting_creation_token=creation_token, source_meeting_url=destination,
            plans=list(records.find({'kind': 'plan', 'archived': False}).sort('title', 1)), error=error), 400 if error else 200

    @bp.route('/planning/<kind>/new', methods=['GET', 'POST'])
    @editor
    def create(kind):
        if kind == 'milestone' and request.method == 'GET' and not request.args.get('plan_id'):
            return redirect(url_for('planning.listing', kind='plan'), 302)
        if kind not in KINDS:
            abort(404)
        if request.method == 'POST':
            try:
                value = payload(kind, request.form)
                note = text(request.form, 'comment', 'Comment') if kind in ('risk', 'action') else ''
                record = {'_id': uuid.uuid4().hex, 'kind': kind, **value, 'revision': 1, 'archived': False,
                          'created': stamp(), 'updated': stamp(), 'created_by': str(g.user['_id']),
                          'history': [event('Created', after=value, message=note)],
                          'comments': [{'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'body': note}] if note else [],
                          'assignment_events': assignments.events(value, None, g.user)}
                if kind == 'plan':
                    token = request.form.get('creation_token')
                    if token:
                        try:
                            identity = URLSafeSerializer(current_app.secret_key,salt='new-plan').loads(token)
                            if identity['user'] != str(g.user['_id']): abort(400)
                            record['_id'] = identity['id']
                        except (BadSignature, KeyError):
                            abort(400)
                    record['_initial_milestones'] = initial_milestones(record,request.form)
                    persist_new_plan(record)
                else:
                    record = references.prepare(record)
                    records.insert_one(record)
                    assignments.queue_record(record['_id'])
                flash(('Problem statement' if kind=='opportunity' else kind.capitalize()) + ' created.')
                return redirect(nav_url('planning.detail', rid=record['_id']), 303)
            except (ValueError, HierarchyError) as exc:
                return form_page(kind, error=str(exc)), 400
        return form_page(kind)

    @bp.post('/planning/problem/<rid>/status')
    @editor
    def problem_status(rid):
        source = get_record(rid, 'opportunity')
        status = request.form.get('status')
        if status not in ('Open', 'Hold', 'Reject'): abort(400)
        if source['archived'] or source.get('plan_id') or source.get('conversion_pending') or source.get('status') == 'Closed':
            abort(409)
        try:
            revision = number(request.form.get('revision'), 1, 2147483647)
        except ValueError:
            abort(400)
        if not records.update_one({'_id':rid, 'revision':revision, 'archived':False,
            'conversion_pending':{'$exists':False}, 'plan_id':{'$in':[None,'']}},
            {'$set':{'status':status,'updated':stamp()}, '$inc':{'revision':1},
             '$push':{'history':event('Status changed', before={'status':source.get('status')}, after={'status':status})}}).matched_count:
            abort(409)
        flash('Problem statement status updated to ' + status + '.')
        return redirect(url_for('planning.listing',kind='opportunity',
            wsm_area=request.form.get('wsm_area',''),ldg_area=request.form.get('ldg_area',''),status=request.form.get('filter_status','')),303)

    @bp.route('/planning/problem/<rid>/create-plan', methods=['GET','POST'])
    @editor
    def problem_to_plan(rid):
        source = get_record(rid, 'opportunity')
        if source.get('plan_id'):
            return redirect(nav_url('planning.detail', rid=source['plan_id']),303)
        if source['archived'] or source.get('status') in ('Closed', 'Reject'): abort(409)
        error = None
        model = lookups.find_one({'kind':'system_model','name':WSM_MODELS.get(source.get('wsm_area')), 'active':True})
        description = source.get('problem','')
        if source.get('evidence'): description += '\n\nFurther detail / evidence:\n' + source['evidence']
        values = {'title':source['title'], 'description':description, 'org_id':source.get('org_id',''),
                  'system_model_id':model['_id'] if model else '', 'source_revision':source['revision'],
                  'ldg_area':source.get('ldg_area',''),'location_detail':source.get('location_detail',''),'headcode_services':stored_services(source),**{k:source[k] for k in LOCATION_FIELDS if k in source}}
        if request.method=='POST':
            try:
                pending = source.get('conversion_pending')
                if not pending:
                    revision = number(request.form.get('source_revision'),1,2147483647)
                    value = payload('plan',request.form)
                    value['source_problem_id'] = rid
                    value['problem_context'] = {k:source.get(k) for k in ['wsm_area','ldg_area',*LOCATION_FIELDS,'headcodes','headcode_operator_id','headcode_services','source_organisation','raised_by','date_raised','problem','evidence','effort_score'] + [k for k,_ in IMPACT_FIELDS]}
                    pending = {'_id':'problem-plan-'+rid,'kind':'plan',**value,'revision':1,'archived':False,
                               'created':stamp(),'updated':stamp(),'created_by':str(g.user['_id']),
                               'history':[event('Created from problem statement',after={'source_problem_id':rid})],
                               'comments':[], 'assignment_events':assignments.events(value,None,g.user)}
                    pending['_initial_milestones'] = initial_milestones(pending,request.form)
                    if not records.update_one({'_id':rid,'revision':revision,'archived':False,
                        'conversion_pending':{'$exists':False},'plan_id':{'$in':[None,'']}},
                        {'$set':{'conversion_pending':pending},'$inc':{'revision':1}}).matched_count:
                        abort(409)
                # Deterministic ID and insert-only upsert make retries safe, including after a worker interruption.
                persist_new_plan(pending)
                records.update_one({'_id':rid,'conversion_pending._id':pending['_id']},
                    {'$set':{'plan_id':pending['_id'],'status':'Closed','updated':stamp()},
                     '$unset':{'conversion_pending':''},'$inc':{'revision':1},
                     '$push':{'history':event('Converted to plan',after={'plan_id':pending['_id'],'status':'Closed'})}})
                assignments.queue_record(pending['_id'])
                flash('Plan created. The linked problem statement is now closed.')
                return redirect(nav_url('planning.detail',rid=pending['_id']),303)
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
            values = request.form
        return render('form',title='Create plan from problem statement',kind='plan',record=None,
                      values=values,source_problem=source,plans=[],error=error), 400 if error else 200

    @bp.route('/planning/record/<rid>/edit', methods=['GET', 'POST'])
    @editor
    def edit(rid):
        old = get_record(rid)
        if old.get('minutes_meeting_id'): abort(409)
        if old['archived'] or old.get('conversion_pending') or (old['kind']=='opportunity' and old.get('plan_id')):
            abort(409)
        if request.method == 'POST':
            try:
                value = payload(old['kind'], request.form, old)
                revision = number(request.form.get('revision'), 1, 2147483647)
                comment = text(request.form, 'comment', 'Update note', maximum=5000)
                if value.get('status') != old.get('status') and not comment:
                    raise ValueError('Explain the status change in the update note.')
                audit_old = {**old, 'headcode_services':stored_services(old)}
                before = {key: audit_old.get(key) for key in value if audit_old.get(key) != value[key]}
                after = {key: value[key] for key in before}
                pushes = {'history': event('Updated', before, after, comment)}
                pending = assignments.events(value, old, g.user)
                if pending:
                    pushes['assignment_events'] = {'$each': pending}
                if comment:
                    pushes['comments'] = {'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'body': comment}
                if not records.update_one({'_id': rid, 'revision': revision, 'archived': False, 'conversion_pending': {'$exists':False}}, {'$set': {**value, 'updated': stamp()}, '$inc': {'revision': 1}, '$push': pushes}).matched_count:
                    abort(409)
                app.extensions['feedback'].reopen_for_action({**old, **value})
                # Linked records retain their own audit trail when plan classification changes.
                if old['kind'] == 'plan' and any(k in after for k in ('org_id', 'function_id', 'subfunction_id')):
                    membership = {k: value[k] for k in ('org_id','org','function_id','function','subfunction_id','subfunction')}
                    for child in records.find({'plan_id': rid, 'kind': {'$in': ['milestone', 'risk']}}):
                        records.update_one({'_id': child['_id'], 'revision': child['revision']}, {'$set': membership, '$inc': {'revision': 1}, '$push': {'history': event('Plan classification updated', after=membership)}})
                assignments.queue_record(rid)
                flash('Changes saved.')
                return redirect(nav_url('planning.detail', rid=rid), 303)
            except (ValueError, HierarchyError) as exc:
                return form_page(old['kind'], old, str(exc)), 400
        return form_page(old['kind'], old)

    @bp.route('/planning/record/<rid>/close', methods=['GET', 'POST'])
    @editor
    def close_record(rid):
        record = get_record(rid)
        if record.get('minutes_meeting_id'): abort(409)
        if record['kind'] not in ('risk', 'action'): abort(404)
        if record['archived']: abort(409)
        if is_closed(record):
            if request.method == 'POST': abort(409)
            return redirect(nav_url('planning.detail', rid=rid), 303)
        label = 'Close risk' if record['kind'] == 'risk' else 'Complete action'
        error, code = None, 200
        if request.method == 'POST':
            try:
                note = text(request.form, 'comment', 'Completion / closure comment', True)
                revision = number(request.form.get('revision'), 1, 2147483647)
                value = {'status': 'Closed', **closure_values(record['kind'], {'status': 'Closed'}, record, note)}
                when = value['closed_at']
                changed = records.update_one(
                    {'_id': rid, 'revision': revision, 'archived': False, 'status': {'$nin': list(CLOSED_STATUSES)}},
                    {'$set': {**value, 'updated': when}, '$inc': {'revision': 1}, '$push': {
                        'history': event('Risk closed' if record['kind'] == 'risk' else 'Action completed',
                                         before={'status': record.get('status')}, after={'status': 'Closed'}, message=note),
                        'comments': {'at': when, 'by': str(g.user['_id']), 'name': g.user['name'], 'body': note}}})
                if not changed.matched_count:
                    error, code = 'This record has changed. Reopen it before saving; your comment is shown below.', 409
                else:
                    flash('Risk closed.' if record['kind'] == 'risk' else 'Action completed.')
                    return redirect(nav_url('planning.detail', rid=rid), 303)
            except ValueError as exc:
                error, code = str(exc), 400
        return render('close', title=label, record=record, close_label=label, error=error), code

    @bp.get('/planning/record/<rid>')
    @protected
    def detail(rid):
        record = decorate(get_record(rid))
        linked_query={'plan_id':rid}
        if not record.get('archived'): linked_query['archived']=False
        linked = [decorate(r) for r in records.find(linked_query).sort('updated', -1)] if record['kind'] == 'plan' else []
        parent = records.find_one({'_id': record.get('plan_id')}) if record.get('plan_id') else None
        feedback_links = list(db.feedback_cases.find({'$or':[{'_id':{'$in':list(record.get('feedback_ids',[]))+([record['source_feedback_id']] if record.get('source_feedback_id') else [])}},{'linked_ids':rid}], 'deleted':{'$ne':True}}, {'reference':1})) if can_manage_feedback() else []
        source_ilr = db.ilr_reviews.find_one({'_id': record.get('source_ilr_id'), **app.extensions['ilr'].scope()},
                                           {'reference': 1}) if record.get('source_ilr_id') else None
        meeting_id = record.get('minutes_meeting_id') or record.get('source_meeting_id')
        source_meeting = db.meetings.find_one({'_id': meeting_id, **app.extensions['meetings'].scope()},
            {'reference': 1}) if meeting_id and can_manage_meetings() else None
        return render('detail', title=record['title'], record=record, linked=linked, parent=parent, linked_feedback=feedback_links,
                      source_ilr=source_ilr, source_meeting=source_meeting,
                      source_problem=records.find_one({'_id':record.get('source_problem_id'), 'kind':'opportunity'}) if record.get('source_problem_id') else None,
                      plan_timeline=build_timeline(record, linked, list(periods.find()), today()) if record['kind']=='plan' else None)

    @bp.route('/planning/record/<rid>/quick-add-milestone', methods=['GET', 'POST'])
    @editor
    def quick_add_milestone(rid):
        plan = get_record(rid, 'plan')
        if plan['archived']:
            abort(409)
        back_args = {}
        try:
            for key, low, high in [('period', 1, 13), ('year', 2000, 2100)]:
                if request.args.get(key):
                    back_args[key] = number(request.args[key], low, high)
        except ValueError:
            abort(400)
        back_url = url_for('planning.quick', rid=rid, section='milestone', **back_args)
        error = None
        if request.method == 'POST':
            try:
                form = request.form.copy()
                form['plan_id'] = rid  # Parent is fixed by the authorised route, never a posted value.
                value = payload('milestone', form)
                new_id = uuid.uuid4().hex
                records.insert_one(references.prepare({'_id': new_id, 'kind': 'milestone', **value,
                    'revision': 1, 'archived': False, 'created': stamp(), 'updated': stamp(),
                    'created_by': str(g.user['_id']), 'history': [event('Created', after=value)], 'comments': [],
                    'assignment_events': assignments.events(value, None, g.user)}))
                assignments.queue_record(new_id)
                if request.args.get('fragment') == '1':
                    return {'saved': True, 'return_url': back_url}
                flash('Milestone created.')
                return redirect(back_url, 303)
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
        kwargs = dict(title='Add milestone · ' + plan['title'], plan=plan, back_url=back_url,
                      form_url=url_for('planning.quick_add_milestone', rid=rid, **back_args), error=error, milestone=None, values=request.form)
        if request.args.get('fragment') == '1':
            return render_template('quick_milestone_form.html', **context(**kwargs)), 400 if error else 200
        return render('quick_add_milestone', **kwargs), 400 if error else 200

    @bp.route('/planning/record/<rid>/quick-edit-milestone', methods=['GET', 'POST'])
    @editor
    def quick_edit_milestone(rid):
        old = get_record(rid, 'milestone')
        plan = get_record(old['plan_id'], 'plan')
        if old['archived'] or plan['archived']:
            abort(409)
        back_args = {}
        try:
            for key, low, high in [('period', 1, 13), ('year', 2000, 2100)]:
                if request.args.get(key):
                    back_args[key] = number(request.args[key], low, high)
        except ValueError:
            abort(400)
        back_url = url_for('planning.quick', rid=plan['_id'], section='milestone', **back_args)
        error = None
        if request.method == 'POST':
            try:
                form = request.form.copy()
                form['plan_id'] = plan['_id']
                value = payload('milestone', form, old)
                note = text(form, 'comment', 'Update note')
                if value['status'] != old['status'] and not note:
                    raise ValueError('Explain the status change in the update note.')
                revision = number(form.get('revision'), 1, 2147483647)
                before = {k: old.get(k) for k in value if value[k] != old.get(k)}
                after = {k: value[k] for k in before}
                pushes = {'history': event('Updated', before, after, note)}
                pending = assignments.events(value, old, g.user)
                if pending:
                    pushes['assignment_events'] = {'$each': pending}
                if note:
                    pushes['comments'] = {'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'body': note}
                if not records.update_one({'_id': rid, 'revision': revision, 'archived': False},
                    {'$set': {**value, 'updated': stamp()}, '$inc': {'revision': 1}, '$push': pushes}).matched_count:
                    raise ValueError('This milestone has changed since you opened it. Cancel and reopen it before saving; your entries are shown below.')
                assignments.queue_record(rid)
                if request.args.get('fragment') == '1':
                    return {'saved': True, 'return_url': back_url}
                return redirect(back_url, 303)
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
        kwargs = dict(title='Edit milestone · ' + plan['title'], plan=plan, milestone=old,
                      values=request.form if request.method == 'POST' else old, back_url=back_url,
                      form_url=url_for('planning.quick_edit_milestone', rid=rid, **back_args), error=error)
        if request.args.get('fragment') == '1':
            return render_template('quick_milestone_form.html', **context(**kwargs)), 400 if error else 200
        return render('quick_add_milestone', **kwargs), 400 if error else 200

    @bp.get('/planning/record/<rid>/quick/<section>')
    @protected
    def quick(rid, section):
        record = decorate(get_record(rid))
        if section not in ('milestone', 'risk', 'action', 'notes', 'audit', 'details'):
            abort(404)
        if section in ('milestone', 'risk', 'action') and record['kind'] != 'plan':
            abort(404)
        query = {'plan_id': rid, 'kind': section, 'archived': False}
        year = request.args.get('year', '', type=str)
        period_number = request.args.get('period', '', type=str)
        if section == 'milestone' and (year or period_number):
            try:
                pq = {}
                if year:
                    pq['year'] = number(year, 2000, 2100)
                if period_number:
                    pq['number'] = number(period_number, 1, 13)
            except ValueError:
                abort(400)
            query['period_id'] = {'$in': [p['_id'] for p in periods.find(pq)]}
        items = [decorate(r) for r in records.find(query).sort([('period_id', 1), ('due_date', 1), ('title', 1)])] if section in ('milestone', 'risk', 'action') else []
        labels = {'milestone': 'Milestones', 'risk': 'Risks', 'action': 'Actions', 'notes': 'Notes', 'audit': 'Audit history', 'details': record['kind'].capitalize()}
        kwargs = dict(title=labels[section] + ' · ' + record['title'], record=record, items=items,
                      quick_section=section, quick_label=labels[section],
                      period_map={p['_id']: p for p in periods.find()})
        if request.args.get('fragment') == '1':
            return render_template('quick_view.html', **context(**kwargs))
        return render('quick', **kwargs)

    @bp.post('/planning/record/<rid>/comment')
    @editor
    def comment(rid):
        record = get_record(rid)
        try:
            body = text(request.form, 'body', 'Comment', True)
            revision = number(request.form.get('revision'), 1, 2147483647)
        except ValueError:
            abort(400)
        if not records.update_one({'_id': rid, 'revision': revision, 'archived': False}, {'$set': {'updated': stamp()}, '$inc': {'revision': 1},
                    '$push': {'comments': {'at': stamp(), 'by': str(g.user['_id']), 'name': g.user['name'], 'body': body}, 'history': event('Comment added',message=body)}}).matched_count:
            abort(409)
        if request.args.get('fragment') == '1':
            return {'saved': True, 'return_url': url_for('planning.quick', rid=rid, section='notes'), 'message': 'Comment added.'}
        return redirect(nav_url('planning.detail', rid=rid), 303)

    @bp.post('/planning/record/<rid>/archive')
    @protected(admin=True)
    def archive(rid):
        record = get_record(rid)
        if record.get('conversion_pending') or record.get('minutes_meeting_id'): abort(409)
        try:
            revision = number(request.form.get('revision'), 1, 2147483647)
        except ValueError:
            abort(400)
        if record['kind'] == 'plan' and not record['archived'] and records.count_documents({'plan_id': rid, 'archived': False}):
            flash('Archive the linked milestones, risks and actions first. This prevents orphaned work.')
            return redirect(nav_url('planning.detail', rid=rid), 303)
        if record['archived'] and record.get('plan_id') and get_record(record['plan_id'])['archived']:
            flash('Restore the parent plan first.')
            return redirect(nav_url('planning.detail', rid=rid), 303)
        if not records.update_one({'_id': rid, 'revision': revision}, {'$set': {'archived': not record['archived'], 'updated': stamp()}, '$inc': {'revision': 1}, '$push': {'history': event('Restored' if record['archived'] else 'Archived')}}).matched_count:
            abort(409)
        return redirect(nav_url('planning.detail', rid=rid), 303)

    @bp.get('/planning/<kind>/export')
    @protected
    def export(kind):
        if kind not in KINDS:
            abort(404)
        fields = ['_id', 'reference', 'title', 'org', 'function', 'subfunction', 'status', 'rag', 'owner_id', 'plan_id', 'period_id', 'due_date', 'updated'] + [k for k, _ in TEXT_FIELDS[kind]]
        if kind in ('risk', 'action'): fields += ['closed_at', 'closed_by', 'closure_comment']
        query = listing_query(kind,active_export=True)
        if kind=='action': fields += ['owner_name','owner_email','forum_id','forum_name']
        fields += ['system_model_id', 'system_model_name', 'source_problem_id','expected_completion_date','expected_completion_period','route_area','specific_location','headcodes_display','performance_region','map_latitude','map_longitude','map_location_id','map_location_source','headcode_operator_id','headcode_operator_name','headcodes_with_operators']
        if kind=='milestone': fields += list(SCHEDULE_FIELDS)
        if kind=='plan': fields += ['review_state','last_reviewed_date','review_due_date','overdue_milestones','missed_original_milestones','slipped_milestones','repeated_movement_milestones','max_periods_moved']
        if kind=='opportunity': fields += ['wsm_area','ldg_area','source_organisation','raised_by','date_raised','effort_score'] + [k for k,_ in IMPACT_FIELDS]
        rows = [fields]
        for record in records.find(query).sort('title', 1):
            data = decorate(record)
            rows.append([data.get(k, '') for k in fields])
        return csv_response(rows, f'east-coast-{kind}.csv')

    @bp.route('/planning/subscription-reports', methods=['GET','POST'])
    @protected
    def subscription_reports():
        error=None
        values=request.form if request.method=='POST' else {
            'system':'esip','from_date':(today()-timedelta(days=30)).isoformat(),'to_date':today().isoformat()}
        if request.method=='POST':
            try:
                system=request.form.get('system')
                if system not in SUBSCRIPTION_SYSTEMS: raise ValueError('Select e-SIP or edison.365.')
                first=date.fromisoformat(iso_date(request.form,'from_date','Start date'))
                last=date.fromisoformat(iso_date(request.form,'to_date','End date'))
                if last < first: raise ValueError('End date must be on or after start date.')
                start=datetime.combine(first,datetime.min.time(),ZoneInfo('Europe/London'))
                end=datetime.combine(last+timedelta(days=1),datetime.min.time(),ZoneInfo('Europe/London'))
                plans=list(records.find({'kind':'plan','subscribe_'+system:True}).sort('title',1))
                data=subscription_workbook(db,plans,system,start,end,decorate)
                return Response(data,mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                    headers={'Content-Disposition':f'attachment; filename="{system}-plans-{first}-{last}.xlsx"'})
            except (ValueError,OverflowError) as exc:
                error=str(exc)
        return render('subscription_reports',title='Reports',values=values,error=error),400 if error else 200

    def pbr_risk_choices(args):
        query = {'kind':'risk', 'archived':False}
        search = args.get('q','').strip()[:150]
        wider = args.get('more') == '1'
        if wider and len(search) < 2:
            return {'risks':[], 'more':False, 'message':'Search by title or reference to find risks across all business areas.'}
        if not wider:
            explicit = any(key in args for key in ('org_id','function_id'))
            business = {key:args.get(key,'') if explicit else g.user.get(key,'') or '' for key in ('org_id','function_id')}
            if not all(business.values()):
                return {'risks':[], 'more':False, 'message':'Choose a business and business area above to see its risks.'}
            query.update(business)
        if search:
            query['$or'] = [{'title':{'$regex':re.escape(search),'$options':'i'}}, {'reference':{'$regex':re.escape(search),'$options':'i'}}]
        found = list(records.find(query, {'title':1,'reference':1,'org':1,'function':1,'status':1}).sort([('title',1),('_id',1)]).limit(9))
        return {'risks':found[:8], 'more':len(found)>8,
                'message':('Showing the first eight matches. Refine your search to find others.' if len(found)>8 else
                           'No matching risks.' if not found else 'Select up to four risks.')}

    @bp.get('/planning/reports/risk-options')
    @protected
    def pbr_risks():
        if g.user['role'] != 'admin' and not (g.user['role']=='member' and g.user.get('pbr_access')):
            abort(403)
        return pbr_risk_choices(request.args)

    @bp.route('/planning/reports', methods=['GET', 'POST'])
    @protected
    def pbr():
        error = None
        if request.method == 'POST':
            if g.user['role'] != 'admin' and not (g.user['role'] == 'member' and g.user.get('pbr_access')):
                abort(403)
            try:
                org_id, function_id = request.form.get('org_id'), request.form.get('function_id')
                org = next((u for u in hierarchy.choices() if u['_id'] == org_id and u['kind'] == 'organisation'), None)
                fn = next((u for u in hierarchy.choices() if u['_id'] == function_id and u['kind'] == 'function' and u['parent'] == org_id), None)
                if not org or not fn:
                    raise ValueError('Select an organisation and one of its functions.')
                period_id = request.form.get('period_id', '')
                if not periods.find_one({'_id': period_id}):
                    raise ValueError('Select a reporting period.')
                summary = text(request.form, 'summary', 'High-level performance summary', True)
                def entries(prefix, label, maximum):
                    allowed = {f'{prefix}{i}' for i in range(1,maximum+1)}
                    if any(re.fullmatch(prefix+r'\d+',key) and key not in allowed and request.form.get(key,'').strip() for key in request.form):
                        raise ValueError(f'Enter no more than {maximum} {label.lower()} entries.')
                    return [text(request.form,f'{prefix}{i}',f'{label} {i}',maximum=1500) for i in range(1,maximum+1)]
                achievements = entries('achievement','Achieved activity',4)
                planned = entries('planned','Planned activity',2)
                feedback = entries('feedback','Feedback, question or challenge',2)
                selected = list(dict.fromkeys(request.form.getlist('risks')))
                typed_refs = [value.upper() for value in re.split(r'[,\s]+',text(request.form,'risk_references','Risk references',maximum=100)) if value]
                if typed_refs:
                    matched = {r['reference']:r['_id'] for r in records.find({'kind':'risk','archived':False,'reference':{'$in':typed_refs}}, {'reference':1})}
                    if any(value not in matched for value in typed_refs):
                        raise ValueError('Enter valid risk references, separated by commas.')
                    selected = list(dict.fromkeys(selected+[matched[value] for value in typed_refs]))
                if len(selected) > 4:
                    raise ValueError('Choose no more than four risks.')
                chosen = list(records.find({'_id':{'$in':selected},'kind':'risk','archived':False}))
                if len(chosen) != len(selected):
                    raise ValueError('One of the selected risks is unavailable. Remove it and choose another risk.')
                args = {'org_id': org_id, 'function_id': function_id, 'period_id': period_id}
                card, scoped = scorecard(args)
                pids = period_context(period_id)[2]
                snapshot = [{k:v for k,v in decorate(r,pids,card['rules']).items() if k not in ('history','comments')} for r in scoped]
                captured = {r['_id']:r for r in snapshot}
                for r in chosen:
                    if r['_id'] not in captured:
                        captured[r['_id']] = {k:v for k,v in decorate(r,pids,card['rules']).items() if k not in ('history','comments')}
                scope = f'{org_id}/{function_id}/{period_id}'
                counter = db.planning_counters.find_one_and_update({'_id': scope}, {'$inc': {'value': 1}}, upsert=True, return_document=ReturnDocument.AFTER)
                report = {'_id': uuid.uuid4().hex, 'scope': scope, 'org_id': org_id, 'function_id': function_id,
                    'org': org['name'], 'function': fn['name'], 'period_id': period_id, 'version': counter['value'],
                    'created': stamp(), 'author': g.user['name'], 'summary': summary, 'achievements': achievements, 'selected_risks': selected,
                    'format_version':2, 'planned_activities':planned, 'period_feedback':feedback,
                    'highlighted_risks':[captured[rid] for rid in selected], 'card':card, 'snapshot':snapshot}
                reports.insert_one(report)
                return redirect(url_for('planning.report', rid=report['_id']), 303)
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
        query = {k: request.args[k] for k in ('org_id','function_id','period_id') if request.args.get(k)}
        source = request.form if request.method=='POST' else request.args
        explicit = any(key in source for key in ('org_id','function_id'))
        business = {key:source.get(key,'') if explicit else g.user.get(key,'') or '' for key in ('org_id','function_id')}
        selected_ids = list(dict.fromkeys(request.form.getlist('risks')))
        selected_docs = {r['_id']:r for r in records.find({'_id':{'$in':selected_ids},'kind':'risk'}, {'title':1,'reference':1,'org':1,'function':1,'status':1})}
        selected_risks = [selected_docs.get(rid,{'_id':rid,'title':'Unavailable risk — remove this selection','reference':'','org':'','function':''}) for rid in selected_ids]
        return render('reports', title='Period business review', report_list=list(reports.find(query, {'snapshot': 0}).sort('created', -1).limit(100)),
                      pbr_business=business, risk_choices=pbr_risk_choices(business), selected_risks=selected_risks,
                      error=error), 400 if error else 200

    @bp.get('/planning/reports/<rid>')
    @protected
    def report(rid):
        report = reports.find_one({'_id': rid})
        if not report:
            abort(404)
        if request.args.get('format') == 'json':
            return Response(json.dumps(report, default=str, indent=2), mimetype='application/json', headers={'Content-Disposition': f'attachment; filename="pbr-{rid}.json"'})
        if request.args.get('format') == 'csv':
            rows = [['Record', 'Title', 'Status', 'RAG', 'Organisation', 'Function', 'Sub-function', 'System Performance Model']]
            ids = {r['_id'] for r in report['snapshot']}
            exported = report['snapshot'] + [r for r in report.get('highlighted_risks',[]) if r['_id'] not in ids]
            rows.extend([[r['kind'], r['title'], r.get('status',''), r.get('rag',''),r.get('org',''),r.get('function',''),r.get('subfunction',''),r.get('system_model_name','Unclassified')] for r in exported])
            return csv_response(rows, f'pbr-{rid}.csv')
        return render('report', title='Period business review', report=report, card=report['card'])

    @bp.route('/planning/settings/<section>', methods=['GET', 'POST'])
    @protected(admin=True)
    def config(section):
        if section not in ('rag', 'periods', 'forum', 'flag', 'link', 'system_model', 'people', 'email', 'overview', 'regions'):
            abort(404)
        if section == 'people' and request.method == 'GET':
            return app.extensions['user_management'].render()
        error = None
        if request.method == 'POST':
            try:
                form = request.form
                if section == 'rag':
                    values = {k: number(form.get(k), 0 if k.endswith('_pct') or k == 'grace_days' else 1,
                              100 if k.endswith('_pct') else 30 if k == 'grace_days' else 25 if k.endswith('_min') else 1000) for k in DEFAULT_RULES}
                    if values['risk_amber_min'] >= values['risk_red_min']:
                        raise ValueError('The risk Amber threshold must be lower than Red.')
                    rev = number(form.get('revision'), 1, 2147483647)
                    if not settings.update_one({'_id': 'rag', 'revision': rev}, {'$set': {'values': values}, '$inc': {'revision': 1}, '$push': {'history': event('RAG rules updated', after=values)}}).matched_count:
                        abort(409)
                elif section == 'regions':
                    values=[]
                    for i, region in enumerate(DEFAULT_REGIONS):
                        values.append({'key':region['key'], 'name':text(form,f'name_{i}','Region name',True,80),
                                       'boundaries':text(form,f'boundaries_{i}','Region boundaries',True,200)})
                    if len({r['name'].casefold() for r in values}) != len(values):
                        raise ValueError('Each Performance Region needs a different name.')
                    old=region_document(db)
                    if not settings.update_one({'_id':'performance-regions','revision':number(form.get('revision'),1,2147483647)},
                        {'$set':{'values':values},'$inc':{'revision':1},'$push':{'history':event('Performance Regions updated',before={'values':old['values']},after={'values':values})}}).matched_count:
                        abort(409)
                elif section == 'periods':
                    year, period_num = number(form.get('year'), 2000, 2100), number(form.get('number'), 1, 13)
                    start, end = iso_date(form, 'start', 'Start date'), iso_date(form, 'end', 'End date')
                    pid = f'{year}-P{period_num:02d}'
                    if start > end or periods.find_one({'_id': {'$ne': pid}, 'start': {'$lte': end}, 'end': {'$gte': start}}):
                        raise ValueError('Periods must not overlap; end must be on or after start.')
                    if not (f'{year-1}-04-01' <= start <= end <= f'{year}-03-31'):
                        raise ValueError('Period dates must fall within the specified financial year ending in March.')
                    old = periods.find_one({'_id': pid})
                    data = {'year': year, 'number': period_num, 'name': f'{year-1}/{str(year)[2:]} · P{period_num:02d}', 'start': start, 'end': end}
                    if old:
                        if not periods.update_one({'_id': pid, 'revision': number(form.get('revision'),1,2147483647)}, {'$set': data, '$inc': {'revision': 1}, '$push': {'history': event('Period updated', after=data)}}).matched_count:
                            abort(409)
                    else:
                        periods.insert_one({'_id': pid, **data, 'revision': 1, 'history': [event('Period created', after=data)]})
                elif section in LOOKUPS:
                    key = form.get('id')
                    data = {'name': text(form, 'name', 'Name', True, 150), 'kind': section, 'active': form.get('active') == 'yes'}
                    if section == 'forum':
                        old = lookups.find_one({'_id': key, 'kind': section}) if key else None
                        if key and not old:
                            abort(404)
                        data.update(forum_leadership(form, assignments, db.users, old))
                        data.update(nominated_managers(form, db.users, old))
                    if section == 'link':
                        data['url'] = clean_url(text(form, 'url', 'URL', True, 2000))
                    if key:
                        if not lookups.update_one({'_id': key, 'kind': section, 'revision': number(form.get('revision'),1,2147483647)}, {'$set': data, '$inc': {'revision':1}, '$push': {'history': event('Lookup updated', after=data)}}).matched_count:
                            abort(409)
                    else:
                        lookups.insert_one({'_id': uuid.uuid4().hex, **data, 'revision': 1, 'history': [event('Lookup created', after=data)]})
                    if section == 'forum':
                        g.pop('meeting_forum_access', None)
                elif section == 'people':
                    uid = form.get('id', '')
                    if not ObjectId.is_valid(uid):
                        abort(404)
                    target = db.users.find_one({'_id': ObjectId(uid)})
                    if not target:
                        abort(404)
                    role = form.get('role')
                    if role not in ('member', 'viewer', 'admin'):
                        raise ValueError('Choose a valid permission level.')
                    if (target.get('owner') and role != 'admin') or (not g.user.get('owner') and (role == 'admin' or target['role'] == 'admin')):
                        abort(403)
                    if role == 'admin' and target['status'] != 'active':
                        raise ValueError('Activate the account before granting administrator access.')
                    membership = hierarchy.path(form.get('org_id'), form.get('function_id'), form.get('subfunction_id'))
                    patch = {**membership, 'role': role, 'pbr_access': form.get('pbr_access') == 'yes', 'updated': stamp()}
                    if not db.users.update_one({'_id': target['_id'], 'version': number(form.get('revision'),1,2147483647)}, {'$set': patch, '$inc': {'version':1}, '$push': {'profile_history': event('Access / profile updated', after=patch)}}).matched_count:
                        abort(409)
                    flash('User updated. Their existing sessions have been signed out.')
                elif section == 'email':
                    key = form.get('id')
                    if key not in ('email-period','email-overdue'):
                        abort(400)
                    data = {'subject': text(form,'subject','Subject',True,200), 'body': text(form,'body','Message',True)}
                    if not settings.update_one({'_id': key, 'revision': number(form.get('revision'),1,2147483647)}, {'$set': data, '$inc': {'revision':1}, '$push': {'history': event('Email template updated',after=data)}}).matched_count:
                        abort(409)
                else:
                    abort(400)
                flash('Settings saved.')
                return redirect(url_for('planning.config', section=section, **({'id': uid} if section=='people' else {})), 303)
            except (ValueError, HierarchyError) as exc:
                error = str(exc)
        if section == 'people':
            return app.extensions['user_management'].render(error=error)
        chosen = None
        if section == 'periods' and request.args.get('id'):
            chosen = periods.find_one({'_id': request.args['id']})
        forum_key = request.form.get('id') if request.method == 'POST' else request.args.get('id')
        if section == 'forum' and forum_key:
            chosen = lookups.find_one({'_id': forum_key, 'kind': 'forum'})
            if not chosen:
                abort(404)
        stats = []
        if section == 'overview':
            for unit in hierarchy.all():
                if unit['kind'] == 'function':
                    stats.append({'name': unit['name'], 'org': next((u['name'] for u in hierarchy.all() if u['_id'] == unit['parent']), ''),
                        'users': db.users.count_documents({'function_id': unit['_id'], 'status': 'active'}),
                        **{k: records.count_documents({'kind': k, 'function_id': unit['_id'], 'archived':False}) for k in KINDS}})
        entries = list(lookups.find({'kind':section}).sort('name',1))
        manager_ids = {uid for entry in entries for uid in entry.get('meeting_manager_ids', [])} if section == 'forum' else set()
        manager_people = list(db.users.find({'$or': [{'status': 'active'}, {'_id': {'$in': [ObjectId(uid) for uid in manager_ids if ObjectId.is_valid(uid)]}}]},
            {'name': 1, 'email': 1, 'status': 1}).sort('name', 1)) if section == 'forum' else []
        return render('config', title='Settings', section=section, rule_doc=settings.find_one({'_id':'rag'}), rule_labels=RULE_LABELS,
                      entries=entries, chosen=chosen, manager_people=manager_people,
                      manager_names={str(p['_id']): p['name'] for p in manager_people},
                      values=request.form if request.method == 'POST' else chosen or {},
                      email_templates=list(settings.find({'_id': {'$in':['email-period','email-overdue']}})), stats=stats, error=error), 400 if error else 200

    @bp.route('/planning/notifications', methods=['GET', 'POST'])
    @protected(admin=True)
    def notifications():
        if request.method == 'POST':
            if not assignments.ready():
                flash('Emails remain pending. A verified sender and sending connection are not configured.')
            else:
                assignments.process_pending()
                flash('Processed up to three pending notifications. Accepted means accepted by the email provider, not confirmed delivered.')
            return redirect(url_for('planning.notifications'), 303)
        return render('notifications', title='Assignment notifications',
            mail=list(db.assignment_mail.find({}, {'payload':0}).sort('created',-1).limit(100)))

    @bp.get('/planning/reminders/<kind>')
    @protected(admin=True)
    def reminders(kind):
        if kind not in EMAIL_DEFAULTS:
            abort(404)
        template = settings.find_one({'_id': 'email-' + kind})
        recipients = []
        for person in db.users.find({'status':'active'}).sort('name',1):
            assigned = list(records.find({'owner_id': str(person['_id']), 'archived':False, 'kind':'action' if kind=='overdue' else 'milestone'}))
            assigned = [r for r in assigned if action_rag(r,today())=='Red'] if kind=='overdue' else [r for r in assigned if r['status']!='Complete']
            if assigned:
                body = template['body'] + '\n\n' + '\n'.join(r['title'] for r in assigned)
                recipients.append({'name':person['name'], 'email':person['email'], 'count':len(assigned),
                    'mailto':'mailto:'+person['email']+'?'+urlencode({'subject':template['subject'],'body':body})})
        return render('reminders', title='Reminder drafts', recipients=recipients, reminder_kind=kind)

    @bp.get('/planning/import-review/comments.csv')
    @protected(admin=True)
    def unmatched_import_comments():
        rows=[['Source comment ID','Milestone reference / source label','Source milestone ID','Comment','Status code']]
        for c in db.legacy_milestone_comments.find({'record_id':''}).sort('source_order',1):
            raw=c.get('raw',{})
            rows.append([c['_id'],raw.get('fpp_name',''),c.get('source_milestone_id',''),raw.get('fpp_milestonecomment',''),raw.get('fpp_milestonestatus','')])
        return csv_response(rows,'unmatched-milestone-comments.csv')

    @bp.get('/planning/import-review')
    @protected(admin=True)
    def import_review():
        batches=list(db.legacy_imports.find({}, {'source_files':0}).sort('created',-1).limit(20))
        ids=[issue.get('portal_id') for batch in batches for issue in batch.get('issues',[]) if issue.get('portal_id')]
        found={r['_id'] for r in records.find({'_id':{'$in':ids}},{'_id':1})}
        return render('import_review',title='Import review',import_batches=batches,
                      imported_record_ids=found,staged_records=list(db.legacy_import_staging.find().sort('reference',1)))

    app.register_blueprint(bp)
    app.extensions['planning'] = {'reconcile': reconcile, 'dashboard': dashboard}
