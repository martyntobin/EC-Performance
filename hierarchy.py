"""Administrator-managed organisation, function and sub-function reference data."""
from datetime import datetime, timezone
import uuid

from pymongo.errors import DuplicateKeyError

KINDS = ('organisation', 'function', 'subfunction')
# National Rail operator directory and ORR operator/licence lists, checked 4 Dec 2026.
# Includes operating brands so users can select the name they work under.
OPERATORS = (
    'Avanti West Coast', 'c2c', 'Caledonian Sleeper', 'Chiltern Railways',
    'CrossCountry', 'East Midlands Railway', 'Elizabeth line', 'Gatwick Express',
    'Grand Central', 'Great Northern', 'GWR', 'Greater Anglia', 'Heathrow Express',
    'Hull Trains', 'LNER', 'London Northwestern Railway', 'London Overground',
    'Lumo', 'Merseyrail', 'Northern', 'ScotRail', 'South Western Railway',
    'Southeastern', 'Southern', 'Stansted Express', 'Thameslink',
    'TransPennine Express', 'Transport for Wales', 'West Midlands Railway',
    'Eurostar', 'London Underground', 'Govia Thameslink Railway', 'West Midlands Trains',
    'Colas Rail', 'DB Cargo UK', 'DC Rail', 'Direct Rail Services', 'Freightliner',
    'GB Railfreight', 'Heavy Haul Rail', 'Rail Operations Group', 'Varamis Rail',
    'Locomotive Services', 'West Coast Railways', 'RailAdventure', 'Loram UK',
    'Hanson & Hall', 'Legge Infrastructure Services',
)
LABELS = {'organisation': 'Organisation', 'function': 'Function', 'subfunction': 'Sub-function'}


class HierarchyError(ValueError):
    pass


class Hierarchy:
    def __init__(self, database):
        self.units = database.org_units
        self.units.create_index([('kind', 1), ('parent', 1), ('name_key', 1)], unique=True)
        self.units.create_index([('kind', 1), ('active', 1)])
        # Stable IDs make the initial migration safe to repeat on every deployment.
        for key, name in [('lner', 'LNER'), ('network-rail', 'Network Rail'), ('other', 'Other organisation')]:
            self.units.update_one({'_id': 'org-' + key}, {'$setOnInsert': {
                'kind': 'organisation', 'parent': '', 'name': name,
                'name_key': name.casefold(), 'active': True, 'revision': 1,
                'history': [],
            }}, upsert=True)

        for name in OPERATORS:
            key = 'org-' + name.lower().replace(' & ', '-').replace(' ', '-')
            # Respect manually added, renamed and archived entries; never replace IDs.
            if self.units.find_one({'_id': key}) or self.units.find_one({'kind': 'organisation', 'parent': '', 'name_key': name.casefold()}):
                continue
            try:
                self.units.update_one({'_id': key}, {'$setOnInsert': {
                    'kind': 'organisation', 'parent': '', 'name': name, 'name_key': name.casefold(),
                    'active': True, 'revision': 1, 'history': []}}, upsert=True)
            except DuplicateKeyError:
                pass  # Another worker seeded or an administrator added this name.

    def all(self):
        return list(self.units.find().sort([('kind', 1), ('name_key', 1)]))

    def choices(self):
        all_units = self.all()
        enabled = {}
        for kind in KINDS:
            for unit in all_units:
                if unit['kind'] == kind and unit['active'] and (kind == 'organisation' or unit['parent'] in enabled):
                    enabled[unit['_id']] = unit
        return list(enabled.values())

    def ready(self):
        return any(u['kind'] == 'subfunction' for u in self.choices())

    def path(self, org_id, function_id, subfunction_id, active=True, units=None):
        chosen = [(units.get(value) if units is not None else self.units.find_one({'_id': value}))
                  for value in (org_id, function_id, subfunction_id)]
        if any(u is None or u['kind'] != kind or (active and not u['active']) for u, kind in zip(chosen, KINDS)):
            raise HierarchyError('Select an organisation, function and sub-function from the available lists.')
        org, function, subfunction = chosen
        if function['parent'] != org['_id'] or subfunction['parent'] != function['_id']:
            raise HierarchyError('Choose a function and sub-function belonging to the selected organisation.')
        return {'org_id': org['_id'], 'function_id': function['_id'], 'subfunction_id': subfunction['_id'],
                'org': org['name'], 'function': function['name'], 'subfunction': subfunction['name']}

    def profile(self, user, units=None):
        try:
            return self.path(user.get('org_id', ''), user.get('function_id', ''), user.get('subfunction_id', ''), active=False, units=units)
        except HierarchyError:
            return None

    def save(self, form, actor):
        action = form.get('action')
        stamp = datetime.now(timezone.utc)
        if action == 'create':
            kind, name, parent = form.get('kind'), form.get('name', '').strip(), form.get('parent', '')
            if kind not in KINDS or not 1 <= len(name) <= 100:
                raise HierarchyError('Choose a list and enter a name of 1 to 100 characters.')
            if kind == 'organisation':
                parent = ''
            else:
                expected = KINDS[KINDS.index(kind) - 1]
                if not any(u['_id'] == parent and u['kind'] == expected for u in self.choices()):
                    raise HierarchyError('Choose an active parent for this entry.')
            try:
                self.units.insert_one({'_id': uuid.uuid4().hex, 'kind': kind, 'name': name, 'name_key': name.casefold(),
                    'parent': parent, 'active': True, 'revision': 1,
                    'history': [{'at': stamp, 'by': actor, 'action': 'created', 'name': name}]})
            except DuplicateKeyError:
                raise HierarchyError('That name already exists in this list. You can reactivate the existing entry.')
            return 'List entry created.'
        unit = self.units.find_one({'_id': form.get('id', '')})
        if not unit:
            raise HierarchyError('This entry is no longer available.')
        try:
            revision = int(form.get('revision', ''))
        except (ValueError, TypeError):
            raise HierarchyError('Refresh settings before saving this entry.')
        patch = {}
        if action == 'rename':
            name = form.get('name', '').strip()
            if not 1 <= len(name) <= 100:
                raise HierarchyError('Enter a name of 1 to 100 characters.')
            patch = {'name': name, 'name_key': name.casefold()}
        elif action in ('archive', 'restore'):
            patch = {'active': action == 'restore'}
            if action == 'restore' and unit['parent'] and not any(u['_id'] == unit['parent'] for u in self.choices()):
                raise HierarchyError('Reactivate the parent entry first.')
        else:
            raise HierarchyError('Choose a valid settings action.')
        try:
            result = self.units.update_one({'_id': unit['_id'], 'revision': revision}, {
                '$set': patch, '$inc': {'revision': 1}, '$push': {'history': {
                    'at': stamp, 'by': actor, 'action': action, 'before': {'name': unit['name'], 'active': unit['active']}, 'after': patch}}})
        except DuplicateKeyError:
            raise HierarchyError('That name already exists in this list.')
        if not result.modified_count:
            raise HierarchyError('Another administrator changed this entry. Refresh settings and try again.')
        return 'List entry updated.'
