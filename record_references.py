"""Permanent public references; internal IDs remain the relationship keys."""
from pymongo import ReturnDocument

PREFIXES = {'plan': 'P', 'milestone': 'M', 'action': 'A', 'risk': 'R', 'opportunity': 'PS'}


class RecordReferences:
    def __init__(self, db):
        self.records = db.planning_records
        self.counters = db.planning_counters

    def create_index(self):
        self.records.create_index('reference', unique=True, name='unique_record_reference',
                                  partialFilterExpression={'reference': {'$type': 'string'}})

    def allocate(self, kind):
        counter = self.counters.find_one_and_update(
            {'_id': 'record-ref-' + kind}, {'$inc': {'value': 1}},
            upsert=True, return_document=ReturnDocument.AFTER)
        number = counter['value']
        return {'reference': f'{PREFIXES[kind]}{number:04d}', 'reference_number': number}

    def prepare(self, record):
        """Use the saved reference on retry; new records receive one before insertion."""
        saved = self.records.find_one({'_id': record['_id']}, {'reference': 1, 'reference_number': 1})
        fields = ({k: saved[k] for k in ('reference', 'reference_number') if k in saved}
                  if saved and saved.get('reference') else self.allocate(record['kind']))
        return {**record, **fields}

    def ensure(self, record):
        """Handle records inserted by an older worker during a rolling deployment.

        A competing reader may reserve an unused number, but cannot replace a
        reference. Gaps are intentional: references are never reused.
        """
        if not record or record.get('reference') or record.get('kind') not in PREFIXES:
            return record
        saved = self.records.find_one({'_id': record['_id']}, {'reference': 1, 'reference_number': 1})
        if not saved:
            return record  # A historical snapshot is not a live record to mutate.
        if not saved.get('reference'):
            fields = self.allocate(record['kind'])
            self.records.update_one({'_id': record['_id'], 'reference': {'$in': [None, '']}}, {'$set': fields})
            saved = self.records.find_one({'_id': record['_id']}, {'reference': 1, 'reference_number': 1}) or {}
        return {**record, **{k: saved[k] for k in ('reference', 'reference_number') if k in saved}}
