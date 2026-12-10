"""Bounded feedback uploads stored privately in MongoDB, never in the web root."""
import hashlib
import base64
import io
from pathlib import PurePosixPath
import zipfile
import zlib

from bson.binary import Binary
from flask import abort, send_file
from werkzeug.utils import secure_filename

MAX_FILES = 5
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_REQUEST_BYTES = MAX_TOTAL_BYTES + 128 * 1024
EXTENSIONS = {'pdf', 'docx', 'xlsx', 'pptx', 'txt', 'csv', 'jpg', 'jpeg', 'png', 'gif', 'webp', 'heic', 'heif', 'avif'}
ACCEPT = ','.join('.'+extension for extension in sorted(EXTENSIONS))
HELP = 'Up to 5 files, 10 MB each and 20 MB total. Pictures, PDF, Word (.docx), Excel (.xlsx), PowerPoint (.pptx), text and CSV.'


def office_document(data, extension):
    main, content_type = {
        'docx': ('word/document.xml', 'wordprocessingml.document.main+xml'),
        'xlsx': ('xl/workbook.xml', 'spreadsheetml.sheet.main+xml'),
        'pptx': ('ppt/presentation.xml', 'presentationml.presentation.main+xml'),
    }[extension]
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 5000 or sum(item.file_size for item in entries) > 50 * 1024 * 1024:
                return False
            names = {item.filename for item in entries}
            if len(names) != len(entries) or main not in names or '[Content_Types].xml' not in names:
                return False
            for item in entries:
                name = item.filename.lower().replace('\\', '/')
                if (item.flag_bits & 1 or 'vbaproject' in name or '/embeddings/' in name or '/activex/' in name
                        or name.endswith(('.exe', '.dll', '.js', '.vbs', '.bat', '.cmd'))
                        or item.file_size > max(1024 * 1024, item.compress_size * 200)):
                    return False
            if archive.getinfo('[Content_Types].xml').file_size > 128 * 1024:
                return False
            types = archive.read('[Content_Types].xml').lower()
            return content_type.encode() in types and b'macroenabled' not in types and b'vbaproject' not in types
    except (zipfile.BadZipFile, KeyError, ValueError, RuntimeError, NotImplementedError, OSError, EOFError, zlib.error):
        return False


def matches_type(data, extension):
    if extension in ('docx', 'xlsx', 'pptx'):
        return office_document(data, extension)
    if extension == 'pdf':
        return data.startswith(b'%PDF-') and b'%%EOF' in data[-4096:]
    if extension in ('jpg', 'jpeg'):
        return data.startswith(b'\xff\xd8\xff')
    if extension == 'png':
        return data.startswith(b'\x89PNG\r\n\x1a\n')
    if extension == 'gif':
        return data.startswith((b'GIF87a', b'GIF89a'))
    if extension == 'webp':
        return data[:4] == b'RIFF' and data[8:12] == b'WEBP'
    if extension in ('heic', 'heif', 'avif'):
        brands = (b'avif', b'avis') if extension == 'avif' else (b'heic', b'heix', b'hevc', b'hevx', b'mif1', b'msf1')
        return data[4:8] == b'ftyp' and any(brand in data[8:128] for brand in brands)
    if extension in ('txt', 'csv'):
        try:
            text = data.decode('utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig')
            return not any(ord(char) < 32 and char not in '\t\r\n' for char in text)
        except UnicodeError:
            return False
    return False


def validate_uploads(files):
    uploads = [upload for upload in files if upload.filename]
    if len(uploads) > MAX_FILES:
        raise ValueError('Attach no more than 5 files at a time.')
    total = 0
    result = []
    for upload in uploads:
        original = PurePosixPath(upload.filename.replace('\\', '/')).name
        name = secure_filename(original)
        extension = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        if extension not in EXTENSIONS:
            raise ValueError('This file type is not supported. '+HELP)
        if len(name) > 180:
            name = name[:160]+'.'+extension
        data = upload.stream.read(MAX_FILE_BYTES+1)
        if not data:
            raise ValueError('The attachment '+name+' is empty. Choose a file with content.')
        if len(data) > MAX_FILE_BYTES:
            raise ValueError('The attachment '+name+' exceeds 10 MB. Choose a smaller file.')
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ValueError('Your attachments exceed 20 MB in total. Choose fewer or smaller files.')
        if not matches_type(data, extension):
            raise ValueError('The attachment '+name+' does not match a supported file format. Use a standard image, PDF or document without macros or embedded files.')
        result.append({'name': name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest(), 'data': data})
    return result


def save_uploads(db, fid, scope, uploads, created):
    """Save every blob before publishing parent metadata; retries reuse the same IDs."""
    metadata = []
    for index, upload in enumerate(uploads):
        identity = hashlib.sha256(f"{fid}/{scope}/{index}/{upload['name']}/{upload['sha256']}".encode()).hexdigest()
        item = {key: upload[key] for key in ('name', 'size', 'sha256')}
        db.feedback_attachments.update_one({'_id': identity}, {'$setOnInsert': {
            **item, 'feedback_id': fid, 'scope': scope, 'created': created, 'data': Binary(upload['data'])}}, upsert=True)
        metadata.append({'id': identity, 'name': item['name'], 'size': item['size']})
    return metadata


def email_files(db, fid, metadata):
    result = []
    for item in metadata:
        stored = db.feedback_attachments.find_one({'_id': item['id'], 'feedback_id': fid})
        if not stored:
            raise ValueError('An attachment is unavailable. Prepare the response again before sending.')
        result.append({'filename': stored['name'], 'content': base64.b64encode(stored['data']).decode('ascii')})
    return result


def download(db, case, identity, staff=False):
    # Check committed case/message references before reading the blob. Staged
    # uploads from failed requests cannot be downloaded, even by knowing an ID.
    permitted = any(item['id'] == identity for item in case.get('attachments', []))
    if not permitted:
        query = {'feedback_id': case['_id'], 'attachments.id': identity}
        if not staff:
            query['visibility'] = 'public'
        permitted = db.feedback_messages.find_one(query, {'_id': 1}) is not None
    if not permitted and staff:
        permitted = db.feedback_reviews.find_one({'feedback_id': case['_id'], 'attachments.id': identity}, {'_id': 1}) is not None
    if not permitted:
        abort(404)
    item = db.feedback_attachments.find_one({'_id': identity, 'feedback_id': case['_id']})
    if not item:
        abort(404)
    # Never render untrusted documents in the portal's origin.
    response = send_file(io.BytesIO(item['data']), mimetype='application/octet-stream',
                         as_attachment=True, download_name=item['name'], conditional=False, max_age=0)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['X-Robots-Tag'] = 'noindex, nofollow'
    return response
