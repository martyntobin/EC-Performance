from milestone_schedule import schedule_report, plan_completion, FIELDS as SCHEDULE_FIELDS
"""Read-only Power BI feed. Only explicitly selected reporting fields leave the app."""
from delivery import plan_delivery, milestone_delivery
from route_overview import geography
from headcodes import decorate_services
from performance_regions import region_labels
import hashlib
import hmac
import secrets
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from flask import Blueprint, Response, abort, g, jsonify, render_template, request
from scoring import DEFAULT_RULES, MILESTONE_RAG, OVERDUE, action_rag, individual_plan, overdue_milestone, risk_rag

FIELDS = ('_id', 'kind', 'title', 'plan_id', 'org_id', 'org', 'function_id', 'function', 'subfunction_id', 'subfunction', 'status', 'rag', 'period_id', 'due_date', 'from_date', 'to_date', 'system_model_id', 'system_model_name', 'forum_id', 'forum_name', 'inherent_score', 'residual_score', 'updated', 'revision', 'source_problem_id', 'wsm_area', 'ldg_area', 'source_organisation', 'raised_by', 'date_raised', 'right_time_impact', 't3_impact', 'cancellations_impact', 'customer_impact', 'reputation_impact', 'effort_score')
FIELDS += ('subscribe_esip','subscribe_edison365','review_state','last_reviewed_date','review_due_date','review_due','needs_attention','overdue_milestones','missed_original_milestones','slipped_milestones','repeated_movement_milestones','max_periods_moved')
FIELDS += SCHEDULE_FIELDS + ('expected_completion_date','expected_completion_period','route_area','specific_location','headcodes_display','performance_region','map_latitude','map_longitude','map_location_id','map_location_source','headcode_operator_id','headcode_operator_name')
FIELDS += ('legacy_reference','actual_completion_date','next_review_date','escalation_required')
FIELDS += ('reference','reference_number','plan_reference','source_problem_reference','closed_at','closed_by')
FIELDS += ('headcode_services','headcodes_with_operators')


def reporting_data(db):
    now = datetime.now(timezone.utc)
    day = now.astimezone(ZoneInfo('Europe/London')).date()
    periods = list(db.planning_periods.find().sort('start', 1))
    pmap = {p['_id']: p for p in periods}
    current = next((p for p in periods if p['start'] <= day.isoformat() <= p['end']), None)
    previous = next((p for p in reversed(periods) if current and p['end'] < current['start']), None)
    pids = {p['_id'] for p in (current, previous) if p}
    rules = {**DEFAULT_RULES, **(db.planning_settings.find_one({'_id':'rag'}) or {}).get('values', {})}
    lookups = {r['_id']: r for r in db.planning_lookups.find()}
    units = {r['_id']: r for r in db.org_units.find()}
    records = list(db.planning_records.find({'archived':False}))
    plans = {r['_id']:r for r in records if r['kind']=='plan'}
    references = {r['_id']:r.get('reference') for r in db.planning_records.find({}, {'reference':1})}
    for r in records:
        if r['kind']=='milestone' and overdue_milestone(r, pmap.get(r.get('period_id')), day, rules['grace_days']):
            r['status'] = OVERDUE  # Calculate without changing operational records.
    region_names=region_labels(db)
    rows = []
    for r in records:
        kind = r['kind']
        r['plan_reference'] = references.get(r.get('plan_id'))
        r['source_problem_reference'] = references.get(r.get('source_problem_id'))
        r.update(geography(r,plans.get(r.get('plan_id')) if kind not in ('plan','opportunity') else None))
        r['performance_region']=region_names.get(r['route_area'],r['route_area'])
        r.update(decorate_services(r,units))
        source = r if kind=='plan' else plans.get(r.get('plan_id'), {})
        r['system_model_id'] = source.get('system_model_id','')
        r['system_model_name'] = lookups.get(r['system_model_id'],{}).get('name','Unclassified')
        r['forum_name'] = lookups.get(r.get('forum_id'),{}).get('name','')
        for key in ('org','function','subfunction'):
            r[key] = units.get(r.get(key+'_id'),{}).get('name', r.get(key,''))
        if kind=='plan':
            r.update(plan_completion([m for m in records if m['kind']=='milestone' and m.get('plan_id')==r['_id']],periods))
            r['due_date']=r['expected_completion_date']
            r.update(plan_delivery(r,[m for m in records if m.get('plan_id')==r['_id']],periods,day,rules))
        elif kind=='milestone':
            r.update(milestone_delivery(r,periods,day,rules['grace_days']))
        elif kind=='risk':
            r['inherent_score'] = r['inherent_impact'] * r['inherent_likelihood']
            r['residual_score'] = r['residual_impact'] * r['residual_likelihood']
            r['rag'] = risk_rag(r['residual_impact'],r['residual_likelihood'],rules)
        elif kind=='action':
            r['rag'] = action_rag(r,day)
            if r['rag']=='Red': r['status']='Late'
        row = {k:r.get(k) for k in FIELDS}
        if kind=='opportunity': row['kind']='problem_statement'
        for key, value in row.items():
            if isinstance(value,datetime): row[key]=value.isoformat()
        rows.append(row)
    return {'schema_version':1,'generated_at_utc':now.isoformat(),'as_of_date':day.isoformat(),
        'current_period_id':current['_id'] if current else None,'records':rows,
        'periods':[{k:p.get(k) for k in ('_id','name','year','number','start','end')} for p in periods],
        'system_models':[{k:r.get(k) for k in ('_id','name','active')} for r in lookups.values() if r['kind']=='system_model'],
        'rules':rules, 'record_columns':list(FIELDS)}


def register_reporting(app, db, protected):
    bp = Blueprint('reporting',__name__)

    @bp.route('/planning/powerbi',methods=['GET','POST'])
    @protected(admin=True)
    def settings():
        key = None
        if request.method=='POST':
            action = request.form.get('action')
            if action not in ('generate','revoke'): abort(400)
            key = secrets.token_urlsafe(48) if action=='generate' else None
            db.planning_settings.update_one({'_id':'powerbi'}, {'$set':{
                'key_hash':hashlib.sha256(key.encode()).hexdigest() if key else None,
                'updated':datetime.now(timezone.utc),'updated_by':str(g.user['_id'])}},upsert=True)
        enabled = bool((db.planning_settings.find_one({'_id':'powerbi'}) or {}).get('key_hash'))
        return render_template('powerbi.html',key=key,enabled=enabled)

    @bp.get('/reporting/v1/data')
    def data():
        if not request.is_secure: return jsonify(error='HTTPS required'),403
        auth = request.authorization
        saved = (db.planning_settings.find_one({'_id':'powerbi'}) or {}).get('key_hash')
        supplied = auth.password if auth and auth.type=='basic' and auth.username=='powerbi' else ''
        if not saved or not supplied or not hmac.compare_digest(saved, hashlib.sha256(supplied.encode()).hexdigest()):
            return Response('Reporting credentials required',401,headers={'WWW-Authenticate':'Basic realm="Performance Planning Reporting"'})
        return jsonify(reporting_data(db))

    app.register_blueprint(bp)
