"""Owner-only Golden Rules frontend using the toolkit's existing sessions."""
from pathlib import Path
from flask import Blueprint, abort, current_app, g, redirect, request, send_from_directory, url_for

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


def register_golden_rules(app, protected):
    bp = Blueprint('golden_rules', __name__, url_prefix='/golden-rules')

    @bp.get('/')
    @bp.get('/<path:asset>')
    @protected
    def frontend(asset='index.html'):
        # A separate tool migration does not grant access to existing members.
        if not g.user.get('owner'):
            abort(403)
        root = Path(current_app.config.get('GOLDEN_RULES_ASSETS', ASSETS))
        if asset == 'index.html' and not (root / asset).is_file():
            abort(503, description='Golden Rules assets have not been built.')
        # Avoid Content-Encoding automatic decompression: OCR reads this gzip.
        return send_from_directory(root, asset, conditional=True,
            mimetype='application/octet-stream' if asset.endswith('.traineddata.gz') else None)

    app.register_blueprint(bp)

    @app.before_request
    def golden_rules_host():
        if not is_golden_rules_host():
            return
        if request.path in ('/', '/workspace') and request.method in ('GET', 'HEAD'):
            return redirect(url_for('golden_rules.frontend'), 302)
        permitted = {'login', 'logout', 'help_page', 'forgot', 'recovery_requested', 'static', 'health'}
        if not (request.endpoint or '').startswith('golden_rules.') and request.endpoint not in permitted:
            abort(404)



def golden_rules_headers(response):
    if (request.endpoint or '').startswith('golden_rules.'):
        response.headers['Content-Security-Policy'] = TOOL_CSP
        asset = (request.view_args or {}).get('asset', 'index.html')
        response.headers['Cache-Control'] = 'no-store' if asset == 'index.html' or response.status_code not in (200, 206, 304) else 'private, max-age=3600'
    return response
