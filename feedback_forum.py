"""Default forum for feedback reviews, including reviews created before it existed."""
from datetime import datetime, timezone


def ensure_feedback_forum(db):
    existing = db.planning_lookups.find_one(
        {'kind': 'forum', 'name': {'$regex': r'^\s*Feedback\s*$', '$options': 'i'}},
        sort=[('active', -1), ('_id', 1)])
    if existing:
        return existing
    value = {'name': 'Feedback', 'kind': 'forum', 'active': True}
    db.planning_lookups.update_one({'_id': 'forum-feedback'}, {'$setOnInsert': {
        **value, 'revision': 1, 'history': [{
            'at': datetime.now(timezone.utc), 'by': 'system', 'name': 'System',
            'action': 'Lookup created', 'before': {}, 'after': value,
            'message': 'Default forum for feedback review actions.'}]}}, upsert=True)
    return db.planning_lookups.find_one({'_id': 'forum-feedback'})


def backfill_feedback_forum(db):
    """Assign only unfiled automatic reviews. Never notify or change their deadlines."""
    forum = ensure_feedback_forum(db)
    criteria = {'kind': 'action', 'feedback_review': True, 'forum_id': {'$in': ['', None]}}
    for action in db.planning_records.find(criteria, {'revision': 1, 'forum_id': 1}):
        when = datetime.now(timezone.utc)
        db.planning_records.update_one(
            {**criteria, '_id': action['_id'], 'revision': action['revision']},
            {'$set': {'forum_id': forum['_id'], 'updated': when}, '$inc': {'revision': 1},
             '$push': {'history': {
                 'at': when, 'by': 'system', 'name': 'System', 'action': 'Forum assigned',
                 'before': {'forum_id': action.get('forum_id', '')},
                 'after': {'forum_id': forum['_id']},
                 'message': 'Assigned the feedback review action to the Feedback forum.'}}})
