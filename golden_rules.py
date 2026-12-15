"""Shared Golden Rules application using approved toolkit accounts."""
from pathlib import Path
from flask import Blueprint, abort, current_app, g, redirect, request, send_from_directory, url_for, jsonify, make_response
from flask_wtf.csrf import generate_csrf
from markupsafe import escape
from pymongo.errors import PyMongoError
from golden_rules_store import GoldenRulesStore, InvalidWorkspace, WorkspaceConflict

ASSETS = Path(__file__).resolve().parent / 'golden_rules_frontend' / 'dist'
TOOL_HOST = 'gr.ecperformance.co.uk'
TOOL_CSP = (
    "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
    "worker-src 'self' blob:; connect-src 'self' blob:; font-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
)


def is_golden_rules_host():
    return request.host.split(':', 1)[0].lower() == TOOL_HOST


def register_golden_rules(app, db, protected, throttle):
    store = GoldenRulesStore(db)
    app.extensions['golden_rules'] = store
    bp = Blueprint('golden_rules', __name__, url_prefix='/golden-rules')

    @bp.get('/')
    @bp.get('/<path:asset>')
    @protected
    def frontend(asset='index.html'):
        root = Path(current_app.config.get('GOLDEN_RULES_ASSETS', ASSETS))
        if asset == 'index.html' and not (root / asset).is_file():
            abort(503, description='Golden Rules assets have not been built.')
        if asset == 'index.html':
            html = (root / asset).read_text()
            config = '<meta name="golden-csrf" content="' + str(escape(generate_csrf())) + '">'
            return make_response(html.replace('<!--golden-config-->', config))
        # Avoid Content-Encoding automatic decompression: OCR reads this gzip.
        return send_from_directory(root, asset, conditional=True,
            mimetype='application/octet-stream' if asset.endswith('.traineddata.gz') else None)

    def identity():
        if not getattr(g, 'user', None):
            return jsonify(error='Sign in to your toolkit account to open the shared workspace.'), 401
        return None

    def editable():
        return bool(g.user and g.user.get('role') in ('admin', 'member'))

    def envelope(result):
        return {**result, 'canEdit':editable(), 'isOwner':bool(g.user.get('owner')), 'csrfToken':generate_csrf()}

    @bp.get('/api/state')
    def load_state():
        denied = identity()
        if denied is not None:
            return denied
        try:
            return jsonify(envelope(store.state(g.user['_id'])))
        except (PyMongoError, RuntimeError):
            current_app.logger.error('Golden Rules shared workspace could not be loaded.')
            return jsonify(error='The shared workspace could not be loaded. Please retry.'), 503

    @bp.get('/api/status')
    def status():
        denied = identity()
        if denied is not None:
            return denied
        try:
            head = store.head()
            return jsonify(revision=head['revision'], csrfToken=generate_csrf(), canEdit=editable())
        except PyMongoError:
            return jsonify(error='The shared workspace connection is unavailable.'), 503

    @bp.post('/api/state')
    def save_state():
        denied = identity()
        if denied is not None:
            return denied
        if not editable():
            return jsonify(error='Your toolkit Viewer role has read-only access.'), 403
        throttle('golden-rules-save', str(g.user['_id']), 120, window=60)
        value = request.get_json(silent=True)
        if not isinstance(value, dict):
            return jsonify(error='A workspace save must be JSON.'), 400
        try:
            result = store.save(g.user['_id'],g.user.get('name','Toolkit user'),value.get('workspace'),value.get('baseRevision'),value.get('mutationId'))
            return jsonify(envelope(result))
        except InvalidWorkspace as error:
            return jsonify(error=str(error)), 400
        except WorkspaceConflict:
            try:
                return jsonify(error='Another user saved changes. Review the latest shared workspace.',conflict=True,**envelope(store.state(g.user['_id']))), 409
            except (PyMongoError, RuntimeError):
                return jsonify(error='The shared workspace could not be refreshed. Your draft remains open.'), 503
        except (PyMongoError, RuntimeError):
            current_app.logger.error('Golden Rules save could not be confirmed; the client can retry its request identifier.')
            return jsonify(error='The save could not be confirmed. Retry or export your draft before closing.'), 503

    @bp.post('/api/preferences')
    def save_preferences():
        denied = identity()
        if denied is not None:
            return denied
        throttle('golden-rules-preferences',str(g.user['_id']),180,window=60)
        value = request.get_json(silent=True)
        try:
            if not isinstance(value,dict):
                raise InvalidWorkspace('Choose a valid workspace view.')
            return jsonify(preferences=store.save_preferences(g.user['_id'],value),csrfToken=generate_csrf())
        except InvalidWorkspace as error:
            return jsonify(error=str(error)), 400
        except PyMongoError:
            return jsonify(error='Your view preference could not be saved. Shared report data is unchanged.'), 503

    @bp.get('/api/history')
    def history():
        denied = identity()
        if denied is not None:
            return denied
        try:
            return jsonify(versions=store.history())
        except PyMongoError:
            return jsonify(error='Saved versions could not be loaded.'), 503

    @bp.get('/api/history/<version_id>')
    def history_version(version_id):
        denied = identity()
        if denied is not None:
            return denied
        try:
            if version_id not in store.head().get('recent_versions',[]):
                abort(404)
            snapshot=store.versions.find_one({'_id':version_id})
            if not snapshot:
                abort(404)
            return jsonify(envelope(store.state(g.user['_id'],version=snapshot)))
        except (PyMongoError,RuntimeError):
            return jsonify(error='This saved version could not be loaded.'), 503

    app.register_blueprint(bp)

    @app.before_request
    def golden_rules_host():
        if not is_golden_rules_host():
            return
        if request.path in ('/', '/workspace') and request.method in ('GET', 'HEAD'):
            return redirect(url_for('golden_rules.frontend'), 302)
        permitted = {'login', 'logout', 'help_page', 'help_guide', 'forgot', 'recovery_requested', 'static', 'health'}
        if not (request.endpoint or '').startswith('golden_rules.') and request.endpoint not in permitted:
            abort(404)



def golden_rules_headers(response):
    if (request.endpoint or '').startswith('golden_rules.'):
        response.headers['Content-Security-Policy'] = TOOL_CSP
        asset = (request.view_args or {}).get('asset', 'index.html')
        response.headers['Cache-Control'] = 'no-store' if asset == 'index.html' or response.status_code not in (200, 206, 304) else 'private, max-age=3600'
    return response
