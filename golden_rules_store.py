"""Shared Golden Rules state: immutable report bodies and revisioned snapshots.

A single compare-and-swap pointer makes an entire save visible atomically. Staged
bodies/snapshots never replace the shared state unless that pointer advances.
"""
import hashlib
import json
import math
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from pymongo import ReturnDocument
from pymongo.errors import DuplicateKeyError

FORMAT = 'ec-golden-rules-workspace'
COMPONENTS = {'drivers','managers','cx','tri','mom','azuma','ic225','restrictions','esr','weather','t3','canc','tsdb'}
RAGS = {'Green','Amber','Red','Not assessed'}
CATEGORIES = {'resources','fleet','infrastructure','results','tsrdb','all'}
MAX_REQUEST = 32 * 1024 * 1024
MAX_BODY = 8 * 1024 * 1024
MAX_METADATA = 4 * 1024 * 1024
MAX_REPORTS = 80

class InvalidWorkspace(ValueError):
    pass

class WorkspaceConflict(Exception):
    pass


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)


def valid_day(value):
    try:
        return isinstance(value, str) and len(value) == 10 and date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def checked_tree(value, depth=0):
    if depth > 24:
        raise InvalidWorkspace('The workspace contains overly nested data.')
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or len(key) > 200 or key in ('__proto__', 'constructor', 'prototype'):
                raise InvalidWorkspace('The workspace contains an invalid field name.')
            checked_tree(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 20000:
            raise InvalidWorkspace('A workspace list is too large.')
        for item in value:
            checked_tree(item, depth + 1)
    elif isinstance(value, float) and not math.isfinite(value):
        raise InvalidWorkspace('Numeric values must be finite.')
    elif value is not None and not isinstance(value, (str, int, float, bool)):
        raise InvalidWorkspace('The workspace contains an unsupported value.')


def number(value, low=0, high=100000):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high and (not isinstance(value,float) or math.isfinite(value))


def preferences(workspace):
    reports, vis = workspace.get('reports', {}), workspace.get('vis', {})
    start = reports.get('startDate')
    if not valid_day(start):
        raise InvalidWorkspace('Choose a valid review date.')
    category, view = reports.get('category', 'resources'), vis.get('view', 'compare')
    if not isinstance(category,str) or category not in CATEGORIES or not isinstance(view,str) or view not in ('compare', 'vis'):
        raise InvalidWorkspace('The workspace view is invalid.')
    return {'startDate':start, 'category':category, 'view':view}


def validate_workspace(value):
    if not isinstance(value, dict) or value.get('format') != FORMAT or value.get('version') != 1:
        raise InvalidWorkspace('Choose a valid Golden Rules workspace.')
    checked_tree(value)
    reports, vis = value.get('reports'), value.get('vis')
    if not isinstance(reports, dict) or reports.get('version') != 2 or not isinstance(vis, dict) or vis.get('version') != 1:
        raise InvalidWorkspace('The workspace version is invalid.')
    prefs = preferences(value)
    rows = reports.get('reports')
    if not isinstance(rows, list) or len(rows) > MAX_REPORTS:
        raise InvalidWorkspace('A workspace supports up to 80 reports. Export or remove older reports first.')
    ids, clean = set(), []
    source_keys = {'name','subject','sentAt','kind','momRows','nrRestrictionFields','tsrdbSnapshot'}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get('rawText'), str) or len(row['rawText']) >= 1500000:
            raise InvalidWorkspace('A report is invalid or too large.')
        rid, source = row.get('id'), row.get('source')
        if not isinstance(rid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,100}', rid) or rid in ids:
            raise InvalidWorkspace('Report identifiers must be unique.')
        if not isinstance(source, dict) or source.get('kind', 'lner') not in ('lner','nr','tsrdb'):
            raise InvalidWorkspace('A report source is invalid.')
        for key in ('name','subject','sentAt'):
            if key in source and (not isinstance(source[key], str) or len(source[key]) > 1000):
                raise InvalidWorkspace('A report source label is invalid.')
        for key, limit in (('momRows', 2000), ('nrRestrictionFields', 10000)):
            if key in source and (not isinstance(source[key], list) or len(source[key]) > limit):
                raise InvalidWorkspace('A report source table is invalid.')
        if source.get('kind') == 'tsrdb':
            snapshot = source.get('tsrdbSnapshot')
            if not isinstance(snapshot, dict) or not valid_day(snapshot.get('date')) or not isinstance(snapshot.get('rows'), list) or not 1 <= len(snapshot['rows']) <= 500:
                raise InvalidWorkspace('An ESR snapshot is invalid.')
        body = {'rawText':row['rawText'], 'source':{k:v for k,v in source.items() if k in source_keys}}
        if len(encoded(body).encode()) > MAX_BODY:
            raise InvalidWorkspace('A report and its source metadata exceed 8 MB.')
        ids.add(rid)
        clean.append({'id':rid, **body})
    chosen = reports.get('chosen', {})
    if not isinstance(chosen, dict) or len(chosen) > 400 or any(not isinstance(k,str) or len(k)>100 or not isinstance(v,str) or v not in ids for k,v in chosen.items()):
        raise InvalidWorkspace('The selected report versions are invalid.')
    rules, reviews, performance, sessions = [vis.get(k, {}) for k in ('rules','reviews','performance','sessions')]
    if not all(isinstance(x, dict) for x in (rules,reviews,performance,sessions)):
        raise InvalidWorkspace('Rules, reviews and performance must be objects.')
    clean_rules = {}
    for cid, rule in rules.items():
        if cid == 'overall':
            choices = {'greenWithAmber':{'Green','Amber'},'greenWithRed':{'Amber','Red'},'amberWithRed':{'Amber','Red'}}
            if not isinstance(rule,dict) or any(key not in choices or not isinstance(val,str) or val not in choices[key] for key,val in rule.items()):
                raise InvalidWorkspace('An overall weekly combination rule is invalid.')
            clean_rules[cid] = rule
            continue
        if cid not in COMPONENTS:
            continue
        if not isinstance(rule, dict):
            raise InvalidWorkspace('A scoring rule is invalid.')
        for key, val in rule.items():
            if key in ('locations','classes'):
                if not isinstance(val,list) or not 1 <= len(val) <= 80 or any(not isinstance(x,str) or not x.strip() or len(x)>100 for x in val):
                    raise InvalidWorkspace('Rule locations or classes are invalid.')
            elif key in ('coldAmber','coldRed'):
                if not number(val, -50, 50):
                    raise InvalidWorkspace('Weather temperature thresholds are invalid.')
            elif key in ('greenMax','amberMax','tolerance','target','windAmber','windRed','scotlandWeight'):
                if not number(val, 0, 100 if key in ('target','tolerance','scotlandWeight') else 9999):
                    raise InvalidWorkspace('A scoring threshold is invalid.')
            else:
                raise InvalidWorkspace('An unsupported scoring rule field was supplied.')
        if rule.get('greenMax', 0) > rule.get('amberMax', 9999):
            raise InvalidWorkspace('Amber maximum must be at least the Green maximum.')
        if cid == 'weather' and (rule.get('windAmber',0)>rule.get('windRed',9999) or rule.get('coldRed',-50)>rule.get('coldAmber',50)):
            raise InvalidWorkspace('Red weather triggers must be more severe than Amber triggers.')
        clean_rules[cid] = rule
    clean_reviews = {}
    for key, entry in reviews.items():
        cid, _, day = key.partition('|')
        if cid not in COMPONENTS:
            continue
        if not valid_day(day) or not isinstance(entry,dict) or not isinstance(entry.get('rag'),str) or entry.get('rag') not in RAGS or not isinstance(entry.get('reason'),str) or not entry['reason'].strip() or len(entry['reason'])>180 or not isinstance(entry.get('basis'),str) or len(entry['basis'])>100:
            raise InvalidWorkspace('A reviewed daily score is invalid.')
        clean_reviews[key] = {k:entry[k] for k in ('rag','reason','basis')}
    clean_performance = {}
    for day, metrics in performance.items():
        if not valid_day(day) or not isinstance(metrics,dict):
            raise InvalidWorkspace('A manual performance date is invalid.')
        items = {}
        for cid, entry in metrics.items():
            if cid not in ('t3','canc','tsdb') or not isinstance(entry,dict) or not number(entry.get('value'),0,100000 if cid=='tsdb' else 100):
                raise InvalidWorkspace('A manual performance value is invalid.')
            val = entry['value']
            if cid=='tsdb':
                if int(val)!=val:
                    raise InvalidWorkspace('TSDB amendments must be whole numbers.')
                item = {'value':val, 'assumed':bool(entry.get('assumed',False))}
            else:
                if not number(entry.get('target'),0,100):
                    raise InvalidWorkspace('A manual KPI target is invalid.')
                item = {'value':val,'target':entry['target']}
            item['enteredAt'] = str(entry.get('enteredAt',''))[:40]
            items[cid] = item
        clean_performance[day] = items
    if any(not valid_day(day) or not isinstance(entry,dict) for day,entry in sessions.items()):
        raise InvalidWorkspace('A saved meeting date is invalid.')
    metadata = {'chosen':chosen,'rules':clean_rules,'reviews':clean_reviews,'performance':clean_performance,'sessions':sessions}
    if len(encoded(metadata).encode()) > MAX_METADATA:
        raise InvalidWorkspace('Workspace assessment metadata exceeds 4 MB. Export an archive before adding more history.')
    return clean, metadata, prefs


class GoldenRulesStore:
    def __init__(self, db):
        self.heads = db.golden_rules_workspaces
        self.bodies = db.golden_rules_report_bodies
        self.versions = db.golden_rules_versions
        self.prefs = db.golden_rules_preferences

    def user_preferences(self, uid):
        saved = self.prefs.find_one({'_id':str(uid)})
        return {k:saved[k] for k in ('startDate','category','view')} if saved else {
            'startDate':(datetime.now(ZoneInfo('Europe/London')).date()-timedelta(days=6)).isoformat(), 'category':'resources','view':'compare'}

    def save_preferences(self, uid, prefs):
        checked = preferences({'reports':prefs,'vis':prefs})
        self.prefs.update_one({'_id':str(uid)}, {'$set':{**checked,'updated_at':datetime.now(timezone.utc)}}, upsert=True)
        return checked

    def head(self):
        return self.heads.find_one({'_id':'shared'}) or {'revision':0,'recent_versions':[]}

    def state(self, uid, *, version=None):
        head = self.head()
        snapshot = version or (self.versions.find_one({'_id':head.get('version_id')}) if head.get('version_id') else None)
        if head.get('version_id') and snapshot is None:
            raise RuntimeError('The shared workspace snapshot is missing.')
        refs = snapshot.get('reports',[]) if snapshot else []
        bodies = {d['_id']:d for d in self.bodies.find({'_id':{'$in':[r['body_id'] for r in refs]}})} if refs else {}
        reports = []
        for ref in refs:
            if ref['body_id'] not in bodies:
                raise RuntimeError('A shared report body is missing.')
            reports.append({'id':ref['id'],**json.loads(bodies[ref['body_id']]['payload'])})
        metadata = json.loads(snapshot['metadata']) if snapshot else {'chosen':{},'rules':{},'reviews':{},'performance':{},'sessions':{}}
        prefs = self.user_preferences(uid)
        backup = {'format':FORMAT,'version':1,'reports':{'version':2,'reports':reports,'chosen':metadata['chosen'],'startDate':prefs['startDate'],'category':prefs['category']},
                  'vis':{'version':1,'view':prefs['view'],**{k:metadata[k] for k in ('rules','reviews','performance','sessions')}}}
        return {'workspace':backup,'revision':snapshot['revision'] if snapshot else 0,
                'savedBy':snapshot.get('by_name','') if snapshot else '', 'savedAt':snapshot['at'].isoformat() if snapshot else None}

    def save(self, uid, name, value, base_revision, mutation_id):
        if not isinstance(base_revision,int) or isinstance(base_revision,bool) or base_revision<0 or not isinstance(mutation_id,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,100}',mutation_id):
            raise InvalidWorkspace('The save revision or request identifier is invalid.')
        rows, metadata, prefs = validate_workspace(value)
        head = self.head()
        existing = self.versions.find_one({'_id':mutation_id})
        # Older open browser tabs do not know the newer scoring fields. Keep
        # those saved choices when omitted; current clients send them explicitly.
        incoming_rules = metadata['rules']
        weather = incoming_rules.get('weather')
        if 'overall' not in incoming_rules or isinstance(weather,dict) and 'scotlandWeight' not in weather:
            previous = existing or (self.versions.find_one({'_id':head['version_id']}) if head.get('version_id') else None)
            previous_rules = json.loads(previous['metadata']).get('rules',{}) if previous else {}
            if 'overall' not in incoming_rules and 'overall' in previous_rules:
                incoming_rules['overall'] = previous_rules['overall']
            if isinstance(weather,dict) and 'scotlandWeight' not in weather and 'scotlandWeight' in previous_rules.get('weather',{}):
                weather['scotlandWeight'] = previous_rules['weather']['scotlandWeight']
        refs = []
        payloads = []
        for row in rows:
            payload = encoded({k:row[k] for k in ('rawText','source')})
            body_id = hashlib.sha256(payload.encode()).hexdigest()
            refs.append({'id':row['id'],'body_id':body_id})
            payloads.append((body_id,payload))
        metadata_text = encoded(metadata)
        signature = hashlib.sha256(encoded({'reports':refs,'metadata':metadata}).encode()).hexdigest()
        if existing and (existing['signature']!=signature or existing['by']!=str(uid) or existing['base_revision']!=base_revision):
            raise InvalidWorkspace('This request identifier was already used for different changes.')
        if mutation_id in head.get('recent_versions',[]) and existing:
            self.save_preferences(uid,prefs)
            return self.state(uid, version=existing)
        if head['revision']!=base_revision:
            raise WorkspaceConflict()
        now = datetime.now(timezone.utc)
        for body_id,payload in payloads:
            self.bodies.update_one({'_id':body_id},{'$setOnInsert':{'payload':payload,'created_at':now}},upsert=True)
        snapshot = {'_id':mutation_id,'base_revision':base_revision,'revision':base_revision+1,'reports':refs,'metadata':metadata_text,
                    'signature':signature,'by':str(uid),'by_name':str(name)[:150],'at':now}
        if not existing:
            try:
                self.versions.insert_one(snapshot)
            except DuplicateKeyError:
                other = self.versions.find_one({'_id':mutation_id})
                if not other or other['signature']!=signature or other['by']!=str(uid):
                    raise InvalidWorkspace('This request identifier was already used.')
        try:
            advanced = self.heads.find_one_and_update({'_id':'shared','revision':base_revision},
                {'$set':{'version_id':mutation_id,'revision':base_revision+1,'updated_at':now,'by':str(uid),'by_name':str(name)[:150]},
                 '$push':{'recent_versions':{'$each':[mutation_id],'$slice':-30}}},
                upsert=base_revision==0,return_document=ReturnDocument.AFTER)
        except DuplicateKeyError:
            advanced = None
        if not advanced:
            # A duplicate in-flight retry might already have committed this request.
            if mutation_id not in self.head().get('recent_versions',[]):
                raise WorkspaceConflict()
        self.save_preferences(uid,prefs)
        return self.state(uid,version=self.versions.find_one({'_id':mutation_id}))

    def history(self):
        head = self.head()
        return [{ 'id':d['_id'],'revision':d['revision'],'savedBy':d['by_name'],'savedAt':d['at'].isoformat(),'reports':len(d['reports']) }
                for d in self.versions.find({'_id':{'$in':head.get('recent_versions',[])}}).sort('revision',-1)]
