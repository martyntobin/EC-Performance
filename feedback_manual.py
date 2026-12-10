"""Staff-recorded feedback received outside the public form."""
import secrets
import uuid
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from flask import abort, flash, g, redirect, request, url_for
from itsdangerous import BadSignature, URLSafeSerializer
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

from assignments import normalise_email
from feedback import now, required, response_due
from headcodes import form_rows, operator_metadata, service_payload
from performance_regions import region_labels
from problem_statements import LDG_AREAS
from rail_locations import location_payload
import feedback_attachments

SOURCES = ('Email', 'Phone', 'Meeting', 'In person', 'Other')


def register_manual(bp, app, db, service, staff, page):
    signer = URLSafeSerializer(app.secret_key, salt='manual-feedback')

    @bp.route('/planning/feedback/new', methods=['GET', 'POST'])
    @staff
    def manual():
        error = None
        token = request.form.get('entry_token','') if request.method=='POST' else signer.dumps({'id':uuid.uuid4().hex, 'by':str(g.user['_id'])})
        today = now().astimezone(ZoneInfo('Europe/London')).date()
        if request.method == 'POST':
            try:
                try:
                    identity = signer.loads(token)
                    if identity['by'] != str(g.user['_id']): abort(403)
                    fid = identity['id']
                except (BadSignature, KeyError, TypeError): abort(400)
                existing = service.cases.find_one({'_id':fid})
                if existing:
                    if existing.get('deleted'):
                        token = signer.dumps({'id':uuid.uuid4().hex, 'by':str(g.user['_id'])})
                        raise ValueError('The earlier entry was deleted. Check the details and save again as new feedback. Reselect any attachments.')
                    return redirect(url_for('feedback.detail',fid=fid),303)
                source = request.form.get('received_via')
                if source not in SOURCES: raise ValueError('Choose how the feedback was received.')
                try: received_date = datetime.strptime(request.form.get('received_date',''), '%Y-%m-%d').date()
                except ValueError: raise ValueError('Enter the date the feedback was received.')
                if received_date > today: raise ValueError('The received date cannot be in the future.')
                requested = request.form.get('response_requested') == 'yes'
                name, email = request.form.get('name','').strip(), request.form.get('email','').strip()
                if requested:
                    name = required(request.form, 'name', 'Name', 120)
                    email = required(request.form, 'email', 'Email address', 254)
                if len(name)>120 or len(email)>254: raise ValueError('Keep the name within 120 characters and email within 254 characters.')
                if email: email = normalise_email(email)
                region = request.form.get('ldg_area','')
                if region and region not in LDG_AREAS: raise ValueError('Choose a valid Performance Region.')
                data = {'name':name, 'email':email, 'response_requested':requested,
                    'title':required(request.form,'title','Subject',200), 'body':required(request.form,'body','Feedback',5000),
                    'organisation':'', 'ldg_area':region, 'received_via':source,
                    'received_at':datetime.combine(received_date,datetime.min.time(),tzinfo=ZoneInfo('Europe/London')),
                    **location_payload(request.form), **service_payload(request.form,{},db.org_units)}
                uploads = feedback_attachments.validate_uploads(request.files.getlist('attachments'))
                number = db.planning_counters.find_one_and_update({'_id':'feedback-reference'},
                    {'$inc':{'value':1}},upsert=True,return_document=ReturnDocument.AFTER)['value']
                timestamp = now()
                case = {'_id':fid, 'reference':f'F{number:04d}', **data, 'status':'Received',
                    'created':timestamp, 'updated':timestamp, 'revision':1, 'assigned_to':'',
                    'manual_entry':True, 'recorded_by':str(g.user['_id']), 'recorded_by_name':g.user['name'],
                    'response_due_date':response_due(data), 'notifications':[], 'linked_ids':[],
                    'access_version':secrets.token_hex(16), 'access_expires':timestamp+timedelta(days=180),
                    'attachments':feedback_attachments.save_uploads(db,fid,'submission',uploads,timestamp),
                    'history':[service.event('Feedback recorded manually', 'Received via '+source+' on '+received_date.isoformat()+'. No acknowledgement email sent.')]}
                try: service.cases.insert_one(case)
                except DuplicateKeyError: pass
                flash('Feedback recorded. No acknowledgement email was sent.')
                return redirect(url_for('feedback.detail',fid=fid),303)
            except ValueError as exc:
                error = str(exc)
        return page('manual',title='Record feedback',values=request.form,entry_token=token,
            sources=SOURCES,today=today.isoformat(),error=error,region_labels=region_labels(db),
            headcode_form_rows=form_rows,headcode_operators=[operator_metadata(u) for u in db.org_units.find(
                {'kind':'organisation','active':True},{'name':1,'active':1}).sort('name',1)],
            location_search_url=url_for('planning.rail_location_search')), (400 if error else 200)
