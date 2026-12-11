"""Reviewed feedback decisions, linked outcomes and confirmed closure responses."""
import re
import uuid
from datetime import datetime, timezone

from flask import abort, flash, g, redirect, request, url_for

import feedback_attachments
import feedback_mail
from scoring import CLOSED_STATUSES
from feedback import CONVERSIONS

CATEGORIES = {
    'B1':'Bikes', 'C1':'Customer Assistance Booked', 'C2':'Customer Assistance Unbooked',
    'C3':'Customer Volumes', 'C4':'Customer Behavior', 'D1':'Disruption Related',
    'F1':'Fleet Performance Related', 'F2':'Fleet Potential Performance Related',
    'F3':'Fleet Incorrect Allocation', 'F4':'Train Presentation',
    'I1':'Information (Customer Facing)', 'I2':'Information (Operational)',
    'L1':'Luggage On Train', 'L2':'Luggage Stations', 'N1':'NR Infrastructure', 'N2':'NR Regulation',
    'Op1':'Operating Process', 'Op2':'Staff Behavior', 'OC1':'Other Operator Issue', 'OC2':'Freight Issue',
    'R1':'Resource / Staffing Levels', 'S1':'Stations Platform Allocation',
    'S2':'Stations Platform Conflict', 'S3':'Stations Platform Man.',
    'TP1':'Train Crew Diagramming/Allocation', 'TP2':'Train Planning Diagramming/Timetable',
    'T1':'Ticket / Revenue Related',
}
OUTCOMES = {'action':'Create an action', 'risk':'Create a risk',
            'opportunity':'Create a problem statement', 'existing':'Managed through linked work',
            'none':'No additional work required'}


def register_review(bp, app, db, service, staff, page):
    app.context_processor(lambda: {'feedback_categories': CATEGORIES})
    drafts = db.feedback_reviews
    drafts.create_index([('feedback_id', 1), ('created', -1)])

    def draft_for(fid, identity):
        draft = drafts.find_one({'_id': identity, 'feedback_id': fid, 'by': str(g.user['_id'])})
        if not draft:
            abort(404)
        return draft

    service.review_draft = draft_for

    def open_review_action(fid):
        return db.planning_records.find_one({'_id':'feedback-review-'+fid, 'kind':'action',
            'status': {'$nin': list(CLOSED_STATUSES)}})

    def blocking_actions(case, draft):
        rows = service.outstanding_actions(case['_id'])
        completing = draft['next_status']=='Reviewed' and draft.get('complete_review')
        return [row for row in rows if not (completing and row['_id']=='feedback-review-'+case['_id'])]

    @bp.route('/planning/feedback/<fid>/investigate', methods=['GET', 'POST'], endpoint='review')
    @staff
    def review(fid):
        case = service.finish_events(service.get(fid))
        if case['status']=='Closed':
            flash('Reopen the feedback before recording another review.')
            return redirect(url_for('feedback.detail', fid=fid), 303)
        resume_id = request.form.get('resume_draft','') if request.method=='POST' else request.args.get('draft','')
        resumed = draft_for(fid,resume_id) if resume_id else {}
        values = request.form if request.method=='POST' else (resumed or {
            'category':case.get('feedback_category',''), 'outcome':'existing',
            'next_status':'Reviewed', 'disposition':request.args.get('disposition','open'),
            'note':case.get('investigation_findings',''), 'complete_review':'yes'})
        error = None
        if request.method=='POST':
            try:
                if request.form.get('revision')!=str(case['revision']): abort(409)
                identity = request.form.get('review_id','')
                if not re.fullmatch(r'[a-f0-9]{32}',identity): abort(400)
                creating = values.get('create_kind','')
                if creating and creating not in CONVERSIONS: abort(400)
                retained = resumed.get('attachments', [])
                if creating:
                    # Save unfinished answers before opening a new-work form.
                    # Classification/findings are required only when finishing the review.
                    uploaded = feedback_attachments.validate_uploads(request.files.getlist('attachments'))
                    if len(retained)+len(uploaded)>5 or sum(f['size'] for f in retained+uploaded)>feedback_attachments.MAX_TOTAL_BYTES:
                        raise ValueError('Keep response attachments within five files and 20 MB in total.')
                    draft = {'_id':identity, 'feedback_id':fid, 'by':str(g.user['_id']), 'created':datetime.now(timezone.utc),
                        'category':values.get('category','')[:100], 'outcome':values.get('outcome','existing'),
                        'next_status':'Reviewed', 'disposition':values.get('disposition','open'),
                        'note':values.get('note','')[:5000], 'response':values.get('response','')[:5000],
                        'complete_review':values.get('complete_review')=='yes', 'linking':True}
                    if not drafts.find_one({'_id':identity}):
                        draft['attachments'] = retained+feedback_attachments.save_uploads(db,fid,'review-'+identity,uploaded,draft['created'])
                        drafts.update_one({'_id':identity},{'$setOnInsert':draft},upsert=True)
                    draft_for(fid,identity)
                    return redirect(url_for('planning.feedback_create',fid=fid,kind=creating,review_id=identity),303)
                category, outcome = values.get('category'), values.get('outcome')
                next_status, disposition = values.get('next_status'), values.get('disposition','open')
                if category not in CATEGORIES: raise ValueError('Choose the feedback type.')
                if outcome not in OUTCOMES: raise ValueError('Choose a review outcome.')
                if next_status != 'Reviewed': raise ValueError('This form marks feedback Reviewed. Use the progress buttons for Investigating or Awaiting further information.')
                if disposition not in ('open','close'): raise ValueError('Choose whether to close the feedback or keep it open.')
                note = values.get('note','').strip()
                if not note or len(note)>5000: raise ValueError('Record review findings of up to 5,000 characters.')
                if outcome=='action' and disposition=='close': raise ValueError('Creating an action leaves work outstanding. Keep this feedback open until that action is complete.')
                if outcome=='existing' and not service.linked(fid): raise ValueError('Search and link existing work, use + Create new, or choose No additional work required.')
                response = values.get('response','').strip() if disposition=='close' and feedback_mail.opted_in(case) else ''
                if disposition=='close' and feedback_mail.opted_in(case) and (not response or len(response)>5000):
                    raise ValueError('Write a response to the submitter before closing this feedback (up to 5,000 characters).')
                uploaded = feedback_attachments.validate_uploads(request.files.getlist('attachments')) if response else []
                retained = retained if response else []
                if len(retained)+len(uploaded)>5 or sum(f['size'] for f in retained+uploaded)>feedback_attachments.MAX_TOTAL_BYTES:
                    raise ValueError('Keep response attachments within five files and 20 MB in total.')
                draft = {'_id':identity, 'feedback_id':fid, 'by':str(g.user['_id']), 'created':datetime.now(timezone.utc),
                    'category':category, 'outcome':outcome, 'next_status':next_status, 'disposition':disposition,
                    'note':note, 'response':response, 'complete_review':values.get('complete_review')=='yes'}
                if disposition=='close' and blocking_actions(case,draft):
                    raise ValueError('Complete the outstanding linked actions before closing: '+', '.join(
                        row.get('reference',row.get('title',row['_id'])) for row in blocking_actions(case,draft))+'.')
                if not drafts.find_one({'_id':identity}):
                    draft['attachments'] = retained+feedback_attachments.save_uploads(db,fid,'review-'+identity,uploaded,draft['created'])
                    drafts.update_one({'_id':identity},{'$setOnInsert':draft},upsert=True)
                draft = draft_for(fid,identity)
                if draft['outcome'] in ('action','risk','opportunity'):
                    return redirect(url_for('planning.feedback_create',fid=fid,kind=draft['outcome'],review_id=identity),303)
                return redirect(url_for('feedback.review_confirm',fid=fid,review_id=identity),303)
            except ValueError as exc:
                error = str(exc)
        return page('investigate',title='Review '+case['reference'],case=case,values=values,error=error,
            review_id=uuid.uuid4().hex, categories=CATEGORIES,outcomes=OUTCOMES,
            resume_draft=resume_id, retained_attachments=resumed.get('attachments',[]),
            linked=service.linked(fid), review_action=open_review_action(fid)), (400 if error else 200)

    @bp.route('/planning/feedback/<fid>/investigate/<review_id>', methods=['GET','POST'], endpoint='review_confirm')
    @staff
    def confirm(fid,review_id):
        case=service.get(fid)
        draft=draft_for(fid,review_id)
        if draft.get('linking'):
            return redirect(url_for('feedback.review',fid=fid,draft=review_id),303)
        if draft['next_status'] != 'Reviewed' or draft['outcome'] not in OUTCOMES:
            flash('This draft used the earlier investigation form. Save Investigating or Awaiting further information from Manage feedback, or choose Review feedback when ready.')
            return redirect(url_for('feedback.detail',fid=fid),303)
        selected = db.planning_records.find_one({'_id':'feedback-'+fid+'-'+draft['outcome'], 'source_feedback_id':fid}) if draft['outcome'] in ('action','risk','opportunity') else None
        if draft['outcome'] in ('action','risk','opportunity') and not selected:
            flash('Create the selected follow-up record before finishing the review.')
            return redirect(url_for('planning.feedback_create',fid=fid,kind=draft['outcome'],review_id=review_id),303)
        blockers=blocking_actions(case,draft)
        error=None
        if request.method=='POST':
            try:
                if request.form.get('confirm')!='yes': abort(400)
                mode=request.form.get('mode','portal')
                if draft['response'] and mode=='email' and not feedback_mail.ready(app.config):
                    raise ValueError('Email is unavailable. Save the response in Feedback or try again later.')
                if mode not in ('email','portal'): abort(400)
                if draft['response'] and not feedback_mail.opted_in(case): abort(409)
                if case.get('last_investigation_id')!=review_id:
                    if request.form.get('revision')!=str(case['revision']) or case['status']=='Closed': abort(409)
                    if draft['outcome']=='existing' and not service.linked(fid):
                        raise ValueError('No work is linked now. Change your answers and link the relevant records, or choose No additional work required.')
                    if draft['disposition']=='close' and blockers:
                        raise ValueError('Complete the outstanding linked actions before closing: '+', '.join(
                            row.get('reference',row.get('title',row['_id'])) for row in blockers)+'.')
                    if draft['next_status']=='Reviewed' and draft.get('complete_review'):
                        action=open_review_action(fid)
                        if action:
                            when=datetime.now(timezone.utc)
                            actor={'by':str(g.user['_id']),'name':g.user['name'],'at':when}
                            result=db.planning_records.update_one({'_id':action['_id'],'revision':action['revision'],
                                'status':{'$nin':list(CLOSED_STATUSES)}},{'$set':{'status':'Closed','updated':when,
                                'closed_at':when,'closed_by':str(g.user['_id']),'closure_comment':draft['note']},
                                '$inc':{'revision':1},'$push':{
                                'history':{**actor,'action':'Action completed through feedback review',
                                           'before':{'status':action['status']},'after':{'status':'Closed'},'message':draft['note']},
                                'comments':{**actor,'body':draft['note']}}})
                            if not result.matched_count: abort(409)
                    if draft['disposition']=='close' and service.outstanding_actions(fid):
                        raise ValueError('An action is still outstanding. Refresh and complete it before closing.')
                    target='Closed' if draft['disposition']=='close' else draft['next_status']
                    patch={'status':target,'feedback_category':draft['category'],'review_outcome':draft['outcome'],
                        'investigation_findings':draft['note'],'last_investigation_id':review_id,'new_details':False}
                    if draft['next_status']=='Reviewed': patch['reviewed_at']=datetime.now(timezone.utc)
                    if target=='Closed': patch['closed_at']=datetime.now(timezone.utc)
                    detail=(case['status']+' → '+target+'. Type: '+draft['category']+' - '+CATEGORIES[draft['category']]+
                            '. Outcome: '+OUTCOMES[draft['outcome']]+('. Linked record: '+selected['reference'] if selected else '')+'. '+draft['note'])
                    service.update(case,patch,service.event('Feedback review recorded',detail))
                    case=service.get(fid)
                    if target=='Closed' and service.outstanding_actions(fid):
                        service.update(case,{'status':'Investigating','last_investigation_id':''},service.event('Feedback reopened','Linked work changed during closure. Outstanding actions require follow-up.'))
                        raise ValueError('An outstanding action was linked during this review. Complete it before closing.')
                if draft['disposition']=='close' and case['status']!='Closed':
                    raise ValueError('This feedback is open again. Refresh and review its linked actions before closing or sending a closure response.')
                if draft['response']:
                    mid=fid+'-investigation-response-'+review_id
                    service.messages.update_one({'_id':mid},{'$setOnInsert':{
                        'feedback_id':fid,'kind':'reply','visibility':'draft','body':draft['response'],
                        'attachments':draft.get('attachments',[]),'name':g.user['name'],'by':str(g.user['_id']),
                        'created':datetime.now(timezone.utc),'delivery':'draft'}} ,upsert=True)
                    service.publish_reply(case, service.messages.find_one({'_id':mid}),mode)
                flash('Review saved. '+('Check the response delivery status below.' if draft['response'] else ''))
                return redirect(url_for('feedback.detail',fid=fid),303)
            except ValueError as exc:
                error=str(exc)
        return page('investigation_confirm',title='Confirm review',case=case,draft=draft,
            categories=CATEGORIES,outcomes=OUTCOMES,selected=selected,linked=service.linked(fid),blockers=blockers,
            review_action=open_review_action(fid),error=error), (400 if error else 200)
