"""Bounded meeting documents stored separately from the governance record."""
import hashlib
import io
from math import ceil

from bson.binary import Binary
from flask import abort, send_file

from feedback_attachments import ACCEPT, HELP, MAX_REQUEST_BYTES, validate_uploads

MAX_MEETING_FILES = 50


def file_size(size):
    return f'{size / (1024 * 1024):.1f} MB' if size >= 1024 * 1024 else f'{max(1, ceil(size / 1024))} KB'


def save_documents(db, mid, batch, uploads, created, actor):
    """Stage blobs first; only metadata committed on the meeting grants download access."""
    result = []
    for index, upload in enumerate(uploads):
        identity = hashlib.sha256(f"{mid}/{batch}/{index}/{upload['name']}/{upload['sha256']}".encode()).hexdigest()
        db.meeting_attachments.update_one({'_id': identity}, {'$setOnInsert': {
            'meeting_id': mid, 'upload_id': batch, 'name': upload['name'], 'size': upload['size'],
            'sha256': upload['sha256'], 'created': created, 'uploaded_by': str(actor['_id']),
            'data': Binary(upload['data'])}}, upsert=True)
        result.append({'id': identity, 'upload_id': batch, 'name': upload['name'], 'size': upload['size'],
            'uploaded_at': created, 'uploaded_by_name': actor['name']})
    return result


def download_document(db, meeting, identity):
    if not any(item['id'] == identity for item in meeting.get('attachments', [])):
        abort(404)
    item = db.meeting_attachments.find_one({'_id': identity, 'meeting_id': meeting['_id']})
    if not item:
        abort(404)
    response = send_file(io.BytesIO(item['data']), mimetype='application/octet-stream',
        as_attachment=True, download_name=item['name'], conditional=False, max_age=0)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response
