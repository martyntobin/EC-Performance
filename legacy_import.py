"""Prepare a lossless, repeatable FPP migration; no database writes or mail delivery.

Callers must review issues and insert only IDs that do not already exist. Source
rows stay with each record, including fields the current portal does not expose.
Financial years in these exports are START years; portal calendar IDs use END years.
"""
import hashlib
import json
import re
from collections import Counter
from datetime import date
from urllib.parse import urlsplit

from assignments import normalise_email
from scoring import MILESTONE_STATUSES, OVERDUE


def canonical(value):
    return re.sub(r'[^a-z0-9]', '', (value or '').casefold())


def unique_index(rows, key):
    result = {}
    for row in rows:
        identity = row.get(key, '').strip()
        if not identity or identity in result:
            raise ValueError(f'Missing or duplicate {key}: {identity}')
        result[identity] = row
    return result


def source_hash(row):
    return hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def record_id(kind, source_id):
    return f'legacy-fpp-{kind}-{source_id}'


def period_id(year, number, calendar):
    identity = f'{int(year) + 1}-P{int(number):02d}'
    if identity not in calendar:
        raise ValueError(f'Period {year}/{int(year)+1} P{number} is not in the calendar')
    return identity


def source_date(value):
    return date.fromisoformat(value.strip()[:10]).isoformat() if value.strip() else ''


def supporting_url(value):
    value = value.strip()
    if value.startswith('www.'):
        value = 'https://' + value
    parsed = urlsplit(value)
    if value and (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
                  or any(c.isspace() for c in value)):
        return ''
    return value


def contact_name(record, role):
    """Imported names are valid only while the assigned email still matches."""
    address = record.get(role + '_email', '')
    source = record.get('legacy_source', {}).get('contacts', {}).get(role, {})
    if address and address.casefold() == source.get('email', '').casefold():
        return source.get('name') or address
    if role == 'owner':
        return address or record.get('external_owner', '')
    return address


class ImportBuilder:
    def __init__(self, *, users, businesses, functions, subfunctions, forums,
                 units, lookups, live_users, periods, batch_id, at, model_map=None):
        self.users = unique_index(users, 'fpp_userlistid')
        self.businesses = unique_index(businesses, 'fpp_businessesid')
        self.functions = unique_index(functions, 'fpp_businessareamanagementid')
        self.subfunctions = unique_index(subfunctions, 'fpp_subbusinessareamanagementid')
        self.forums = unique_index(forums, 'fpp_forumsid')
        self.units, self.lookups = units, lookups
        self.live_users = {u['email'].casefold(): u for u in live_users}
        self.calendar = {p['_id']: p for p in periods}
        self.model_map = model_map or {}
        self.batch_id, self.at = batch_id, at
        self.issues, self.records, self.staged = [], [], []

    def issue(self, row, kind, field, reason):
        self.issues.append({'kind': kind, 'reference': row.get(f'fpp_{kind}reference', ''),
                            'source_id': row.get(f'fpp_{kind}id', ''), 'field': field, 'reason': reason})

    def lookup(self, collection, kind, name, parent=None):
        matches = [u for u in collection if u['kind'] == kind and canonical(u['name']) == canonical(name)
                   and (parent is None or u.get('parent') == parent)]
        return matches[0] if len(matches) == 1 else None

    def membership(self, row, kind):
        result = {key: '' for key in ('org_id', 'org', 'function_id', 'function', 'subfunction_id', 'subfunction')}
        business = self.businesses.get(row.get('fpp_business'), {})
        org_name = {'NR': 'Network Rail'}.get(business.get('fpp_name'), business.get('fpp_name', ''))
        org = self.lookup(self.units, 'organisation', org_name)
        if org:
            result.update(org_id=org['_id'], org=org['name'])
        elif row.get('fpp_business'):
            self.issue(row, kind, 'organisation', 'Organisation lookup could not be matched')
        function = self.functions.get(row.get('fpp_businessarea'), {})
        function_name = function.get('fpp_businessarea') or row.get('fpp_businessareatxt', '')
        fn = self.lookup(self.units, 'function', function_name, result['org_id'])
        if fn:
            result.update(function_id=fn['_id'], function=fn['name'])
        elif function_name:
            result['function'] = function_name
            self.issue(row, kind, 'function', 'Function lookup could not be matched under the organisation')
        sub = self.subfunctions.get(row.get('fpp_subbusinessarea'), {})
        sub_name = sub.get('fpp_subbusinessarea') or row.get('fpp_subbusinessareatxt', '')
        if sub_name:
            result['subfunction'] = sub_name
            if sub and sub.get('fpp_businessarea') != row.get('fpp_businessarea'):
                self.issue(row, kind, 'subfunction', 'Source sub-function belongs to a different function; original label retained')
            else:
                matched = self.lookup(self.units, 'subfunction', sub_name, result['function_id'])
                if matched:
                    result.update(subfunction_id=matched['_id'], subfunction=matched['name'])
                else:
                    self.issue(row, kind, 'subfunction', 'Sub-function lookup could not be matched under the function')
        return result

    def contact(self, source_id='', email='', name=''):
        person = self.users.get(source_id, {})
        email = person.get('fpp_email') or email
        name = person.get('fpp_title') or name
        address = normalise_email(email) if email.strip() else ''
        live = self.live_users.get(address, {})
        uid = str(live['_id']) if live.get('status') == 'active' else ''
        return {'id': uid, 'name': live.get('name') or name.strip(), 'email': address,
                'source_user_id': source_id,
                'source_aad_id': person.get('fpp_name.azureactivedirectoryobjectid', '')}

    def assign(self, record, role, contact):
        record[role + '_id'], record[role + '_email'] = contact['id'], contact['email']
        record['legacy_source']['contacts'][role] = contact

    def base(self, row, kind, title):
        sid = row[f'fpp_{kind}id']
        return {'_id': record_id(kind, sid), 'kind': kind, 'title': title.strip(),
                'description': '', 'revision': 1, 'archived': row.get('statecode') == '1',
                'created': self.at, 'updated': self.at, 'created_by': 'legacy-import',
                'comments': [], 'history': [], 'assignment_events': [],
                'legacy_reference': row.get(f'fpp_{kind}reference', ''),
                'legacy_source': {'system': 'FPP Dataverse', 'batch_id': self.batch_id,
                                  'id': sid, 'row_sha256': source_hash(row), 'raw': dict(row), 'contacts': {}},
                **self.membership(row, kind)}

    def finish(self, record, row):
        kind = record['kind']
        snapshot = {key: record[key] for key in (
            'title', 'org', 'function', 'subfunction', 'status', 'period_id', 'original_period_id',
            'plan_id', 'due_date', 'from_date', 'to_date', 'accountable_email', 'responsible_email',
            'lead_email', 'owner_email', 'archived') if key in record}
        note = (f"Imported from the previous planning system ({record['legacy_reference']}). "
                'Import time is not the original creation or last review date. Source values are retained. '
                'Earlier change dates and reasons were not supplied.')
        record['history'] = [{'at': self.at, 'by': 'system', 'name': 'Legacy import',
                              'action': 'Imported from previous planning system', 'before': {},
                              'after': snapshot, 'message': note}]
        comment = row.get('fpp_latestcomment') or row.get('fpp_latestnotes')
        if comment:
            record['comments'].append({'at': self.at, 'by': 'system',
                                      'name': 'Imported note — original author/date unavailable', 'body': comment})
        self.records.append(record)
        return record

    def stage(self, row, kind, reason):
        self.issue(row, kind, 'record', reason)
        self.staged.append({'_id': record_id(kind, row[f'fpp_{kind}id']), 'kind': kind,
                            'reference': row.get(f'fpp_{kind}reference', ''), 'batch_id': self.batch_id,
                            'reason': reason, 'raw': dict(row), 'imported_at': self.at})

    def plan(self, row):
        p = self.base(row, 'plan', row['fpp_plantitle'])
        p.update(description=row.get('fpp_description', ''), sketch_url=supporting_url(row.get('fpp_sketch', '')),
                 flags=[], subscribe_esip=False, subscribe_edison365=False,
                 ldg_area='', location_detail='', headcodes=[])
        if row.get('fpp_sketch') and not p['sketch_url']:
            self.issue(row, 'plan', 'sketch_url', 'Unsupported document link retained in source data, without an active link')
        p['archived'] = p['archived'] or row.get('fpp_planclosed', '').lower() == 'true'
        for role, key in [('accountable', 'fpp_accountableuser'), ('responsible', 'fpp_responsibleuser'),
                          ('lead', 'fpp_performanceleaduser')]:
            self.assign(p, role, self.contact(row.get(key, '')))
        model = row.get('fpp_systemperformancemodelcategory', '')
        p['system_model_id'] = self.model_map.get(model, '')
        if model and not p['system_model_id']:
            self.issue(row, 'plan', 'system_model', 'Source System Performance Model ID has no supplied label mapping')
        # Plan dates are now derived from milestones; preserve source dates separately.
        for key in ('start', 'end'):
            year, number = row.get(f'fpp_{key}year'), row.get(f'fpp_{key}period')
            if year or number:
                try:
                    if not (2000 <= int(year) <= 2100 and 1 <= int(number) <= 13):
                        raise ValueError('Invalid source period')
                    p['legacy_source'][key + '_period_id'] = f'{int(year)+1}-P{int(number):02d}'
                except (ValueError, TypeError):
                    self.issue(row, 'plan', key + '_period', 'Source plan period is invalid or outside the configured calendar; retained without altering milestone dates')
        return self.finish(p, row)

    def milestone(self, row, plans):
        parent = plans.get(row.get('fpp_plan'))
        if not parent:
            self.stage(row, 'milestone', 'No matching source plan ID; no plan invented or guessed from the title')
            return
        try:
            current = period_id(row['fpp_year'], row['fpp_period'], self.calendar)
            original = period_id(row['fpp_originalyear'], row['fpp_originalperiod'], self.calendar)
            status = dict(enumerate((*MILESTONE_STATUSES, OVERDUE)))[int(row['fpp_milestonestatus'])]
        except (ValueError, KeyError, TypeError) as exc:
            self.stage(row, 'milestone', str(exc))
            return
        m = self.base(row, 'milestone', row['fpp_milestone'])
        m.update(plan_id=parent['_id'], archived=parent['archived'] or m['archived'],
                 period_id=current, original_period_id=original, baseline_source='legacy_original_period',
                 status=status, external_owner='')
        self.assign(m, 'owner', self.contact(row.get('fpp_milestoneowner', '')))
        return self.finish(m, row)

    def forum(self, source_id):
        source = self.forums.get(source_id, {})
        found = self.lookup(self.lookups, 'forum', source.get('fpp_name', ''))
        return found['_id'] if found else ''

    def linked_plan(self, row, kind, plans):
        sid = row.get('fpp_plan', '')
        parent = plans.get(sid)
        if sid and not parent:
            self.issue(row, kind, 'plan_id', 'Source plan ID is absent from the plans export; retained as an unlinked record')
        return parent['_id'] if parent else ''

    def action(self, row, plans):
        try:
            due = source_date(row['fpp_expectedcompletiondate'])
            if not due: raise ValueError('Missing action due date')
            status = {'1': 'Open', '2': 'Closed', '3': 'Open'}[row['fpp_actionstatus']]
        except (ValueError, KeyError) as exc:
            self.stage(row, 'action', str(exc))
            return
        description = row['fpp_actiondescription'].strip()
        title = description if len(description) <= 200 else description[:197].rstrip() + '…'
        a = self.base(row, 'action', title)
        a.update(description=description, due_date=due, status=status, external_owner='',
                 actual_completion_date=source_date(row.get('fpp_actualcompletiondate', '')),
                 plan_id=self.linked_plan(row, 'action', plans), forum_id=self.forum(row.get('fpp_managedforum')))
        self.assign(a, 'owner', self.contact(row.get('fpp_actionowneruser', ''),
                     row.get('fpp_actionowneremail', ''), row.get('fpp_actionowner', '')))
        if not a['owner_email']: a['external_owner'] = row.get('fpp_actionowner', '')
        if row.get('fpp_managedforum') and not a['forum_id']:
            self.issue(row, 'action', 'forum_id', 'Forum lookup could not be matched')
        return self.finish(a, row)

    def risk(self, row, plans):
        try:
            start, end = source_date(row['cr4e6_fromdate']), source_date(row['cr4e6_todate'])
            if not start or not end or end < start: raise ValueError('Missing or reversed risk dates')
            scores = {key: int(row['fpp_' + key.replace('_', '')]) for key in (
                'inherent_impact', 'inherent_likelihood', 'residual_impact', 'residual_likelihood')}
            if any(not 1 <= v <= 5 for v in scores.values()): raise ValueError('Risk scores must be 1–5')
            status = {'1': 'Open', '2': 'Closed'}[row['fpp_riskstatus']]
        except (ValueError, KeyError) as exc:
            self.stage(row, 'risk', 'Invalid risk dates or missing/invalid assessment: ' + str(exc))
            return
        description = row['fpp_risk'].strip()
        title = description if len(description) <= 200 else description[:197].rstrip() + '…'
        r = self.base(row, 'risk', title)
        r.update(description=description, from_date=start, to_date=end, status=status, **scores,
                 control=row.get('fpp_control', ''), regions='', external_owner='',
                 plan_id=self.linked_plan(row, 'risk', plans), forum_id=self.forum(row.get('fpp_escalationforum')),
                 next_review_date=source_date(row.get('fpp_nextreviewdate', '')),
                 escalation_required=row.get('fpp_escalationrequired', '').lower() == 'true',
                 ldg_area='', location_detail='', headcodes=[], additional_owners=[])
        self.assign(r, 'owner', self.contact(row.get('fpp_riskowneruser', ''),
                    row.get('fpp_riskowneremail', ''), row.get('fpp_riskowner', '')))
        if not r['owner_email']: r['external_owner'] = row.get('fpp_riskowner', '')
        if row.get('fpp_riskowner2'):
            r['additional_owners'] = [self.contact(row['fpp_riskowner2'])]
        if row.get('fpp_escalationforum') and not r['forum_id']:
            self.issue(row, 'risk', 'forum_id', 'Escalation forum lookup could not be matched')
        return self.finish(r, row)

    def build(self, plans, milestones, actions=(), risks=()):
        for kind, rows in [('plan', plans), ('milestone', milestones), ('action', actions), ('risk', risks)]:
            unique_index(rows, f'fpp_{kind}id')
        mapped = {row['fpp_planid']: self.plan(row) for row in plans}
        for row in milestones: self.milestone(row, mapped)
        for row in actions: self.action(row, mapped)
        for row in risks: self.risk(row, mapped)
        return {'records': self.records, 'staged': self.staged, 'issues': self.issues,
                'counts': dict(Counter(r['kind'] for r in self.records)),
                'staged_counts': dict(Counter(r['kind'] for r in self.staged))}
