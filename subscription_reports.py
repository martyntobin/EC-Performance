"""Excel summaries and recorded changes for shared plan subscriptions."""
from io import BytesIO
from datetime import timedelta
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment
from openpyxl.utils import get_column_letter
from audit_display import format_history
from legacy_import import contact_name
from scoring import is_closed

SYSTEMS = {'esip':'e-SIP','edison365':'edison.365'}


def workbook(db, plans, system, start, end, decorate):
    book=Workbook()
    summary=book.active
    summary.title='Plan summary'
    changes=book.create_sheet('Changes')
    subtitle=f"{SYSTEMS[system]} · Changes from {start.date().isoformat()} to {(end.date()-timedelta(days=1)).isoformat()} inclusive (UK time)"
    summary.append([SYSTEMS[system]+' — subscribed plan summary'])
    summary.append(['Current snapshot of all currently subscribed plans, including archived plans.'])
    summary.append([subtitle])
    summary.append(['Plan ID','Plan','Description','Organisation','Function','Sub-function','System Performance Model',
                    'Accountable','Responsible','Performance lead','RAG','Expected completion year and period',
                    'Period end date','Milestones','Outstanding milestones','Risks','Open actions','Archived','Updated (UTC)','Review state','Last reviewed','Review due','Missed original milestones','Slipped milestones','Repeated movement milestones','Latest progress','Next step','Blocker / decision needed','Route area','Specific location','Headcodes','Plan reference'])
    changes.append([SYSTEMS[system]+' — recorded changes'])
    changes.append(['All recorded changes in the selected dates for currently subscribed plans and their linked records.'])
    changes.append([subtitle])
    changes.append(['Plan ID','Plan','Record ID','Record','When (UK)','Changed by','Change source','Event',
                    'Field','Before','After','Reason / note','Plan reference','Record reference'])
    people={str(p['_id']):p.get('name','Unknown person') for p in db.users.find({}, {'name':1})}
    for plan in plans:
        p=decorate(plan)
        linked=list(db.planning_records.find({'plan_id':p['_id'],'archived':False}))
        milestones=[r for r in linked if r['kind']=='milestone']
        def owner(role):
            return people.get(str(p.get(role+'_id')),contact_name(p,role) or 'Unassigned')
        summary.append([p['_id'],p['title'],p.get('description',''),p.get('org',''),p.get('function',''),
            p.get('subfunction',''),p.get('system_model_name',''),owner('accountable'),owner('responsible'),
            owner('lead'),p.get('rag'),p.get('expected_completion_period'),p.get('expected_completion_date'),
            len(milestones),sum(m.get('status')!='Complete' for m in milestones),
            sum(r['kind']=='risk' for r in linked),sum(r['kind']=='action' and not is_closed(r) for r in linked),
            'Yes' if p.get('archived') else 'No',p.get('updated').isoformat() if p.get('updated') else '',p.get('review_state'),p.get('last_reviewed_date'),p.get('review_due_date'),p.get('missed_original_milestones'),p.get('slipped_milestones'),p.get('repeated_movement_milestones'),p.get('progress_summary',''),p.get('next_step',''),p.get('blocker',''),p.get('route_area',''),p.get('specific_location',''),p.get('headcodes_display',''),p.get('reference','')])
        for event in format_history(plan,db):
            if not start.timestamp() <= event['sort_at'] < end.timestamp(): continue
            if not event['changes'] and not event['message'] and event.get('action')=='Updated': continue
            for change in event['changes'] or [dict(label='',before='',after='')]:
                changes.append([p['_id'],p['title'],event['record_id'],event['record_label'],event['at'],
                    event['name'],event['actor_type'],event['summary'],change['label'],
                    '' if event['created'] else change['before'],change['after'],event['message'],p.get('reference',''),event.get('record_reference','')])
    for sheet in book:
        sheet.freeze_panes='C5'
        sheet.auto_filter.ref=f'A4:{get_column_letter(sheet.max_column)}{sheet.max_row}'
        sheet.sheet_view.showGridLines=False
        for row in sheet:
            for cell in row:
                # All text is literal, including user input beginning with "=".
                if isinstance(cell.value,str):
                    cell.data_type='s'
                cell.alignment=Alignment(vertical='top',wrap_text=True)
                if cell.row in (1,4):
                    cell.font=Font(bold=True,color='FFFFFF')
                    cell.fill=PatternFill('solid',fgColor='173F58')
                elif cell.row>4 and cell.row%2:
                    cell.fill=PatternFill('solid',fgColor='F1F6F7')
        for col in range(1,sheet.max_column+1):
            sheet.column_dimensions[get_column_letter(col)].width=25
        sheet.column_dimensions['B'].width=40
        if sheet==changes:
            for col in ('D','H','J','K','L'): sheet.column_dimensions[col].width=45
        else: sheet.column_dimensions['C'].width=55
    output=BytesIO()
    book.save(output)
    return output.getvalue()
