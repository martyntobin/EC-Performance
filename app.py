import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from functools import wraps
from urllib.parse import quote, urlencode

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError, VerificationError
from bson import ObjectId
from email_validator import EmailNotValidError, validate_email
from flask import (
    Flask,
    abort,
    flash,
    g,
    redirect,
    render_template,
    request,
    send_from_directory,
    session,
    url_for,
)
from flask_wtf.csrf import CSRFError, CSRFProtect
from werkzeug.middleware.proxy_fix import ProxyFix
from pymongo import MongoClient, ReturnDocument
from pymongo.errors import DuplicateKeyError, PyMongoError
from hierarchy import Hierarchy, HierarchyError, LABELS
from reporting import register_reporting
from planning import register_planning
from assignments import Assignments, normalise_email
from account_mail import send_account_link
from security_history import register_security_history
from navigation import register_navigation, navigation_context
from golden_rules import register_golden_rules, is_golden_rules_host, golden_rules_headers

ORGS = ("LNER", "Network Rail", "Other organisation")
PASSWORDS = PasswordHasher()
DUMMY_HASH = PASSWORDS.hash(secrets.token_urlsafe(32))
STATES = ("pending", "invited", "active", "declined", "revoked")


def now():
    return datetime.now(timezone.utc)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def email_field():
    return request.form.get("email", "").strip().lower()


def valid_email(value):
    try:
        validate_email(value, check_deliverability=False)
    except EmailNotValidError:
        return False
    return True


def good_password(value):
    return 15 <= len(value) <= 128


def matches(encoded, password):
    try:
        return PASSWORDS.verify(encoded, password)
    except (VerifyMismatchError, VerificationError):
        return False


def create_app(config=None, database=None):
    from feedback import register_feedback, is_public_host, PUBLIC_ENDPOINTS
    from ilr import register_ilr, PUBLIC_ENDPOINTS as ILR_PUBLIC_ENDPOINTS
    from meetings import register_meetings
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=os.environ.get("SECRET_KEY"),
        RESEND_API_KEY=os.environ.get('RESEND_API_KEY', ''),
        MAIL_FROM=os.environ.get('MAIL_FROM', ''),
        MAIL_ACCOUNTS_ENABLED=os.environ.get('MAIL_ACCOUNTS_ENABLED') == 'true',
        MAIL_ASSIGNMENTS_ENABLED=os.environ.get('MAIL_ASSIGNMENTS_ENABLED') == 'true',
        MAIL_FEEDBACK_ENABLED=os.environ.get('MAIL_FEEDBACK_ENABLED') == 'true',
        MAIL_ILR_ENABLED=os.environ.get('MAIL_ILR_ENABLED', os.environ.get('MAIL_FEEDBACK_ENABLED', 'false')) == 'true',
        FEEDBACK_BASE_URL=os.environ.get('FEEDBACK_BASE_URL', 'https://feedback.ecperformance.co.uk'),
        FEEDBACK_PUBLIC_ENABLED=os.environ.get('FEEDBACK_PUBLIC_ENABLED') == 'true',
        SETUP_KEY=os.environ.get("ADMIN_SETUP_KEY", ""),
        PUBLIC_BASE_URL=os.environ.get("PUBLIC_BASE_URL")
        or os.environ.get("RENDER_EXTERNAL_URL"),
        SESSION_COOKIE_NAME="ec_planning",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SECURE=True,
        SESSION_COOKIE_SAMESITE="Lax",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        SESSION_REFRESH_EACH_REQUEST=False,
        MAX_CONTENT_LENGTH=32_768,
        WTF_CSRF_TIME_LIMIT=14400,
    )
    if config:
        app.config.update(config)
    if not app.secret_key:
        raise RuntimeError("Set SECRET_KEY before starting the application.")
    if database is None:
        client = MongoClient(os.environ["MONGODB_URI"], tz_aware=True)
        database = client[os.environ.get("MONGODB_DB", "east_coast_planning")]
    hierarchy = Hierarchy(database)
    app.extensions['assignments'] = Assignments(database, app.config)
    users, sessions, limits = database.users, database.sessions, database.rate_limits
    users.create_index("email", unique=True)
    users.create_index("owner", unique=True, partialFilterExpression={"owner": True})
    users.create_index([("status", 1), ("created", 1)])
    users.create_index("link_hash", unique=True, sparse=True)
    sessions.create_index("expires", expireAfterSeconds=0)
    limits.create_index("expires", expireAfterSeconds=0)
    if os.environ.get("RENDER"):
        app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1)
    @app.before_request
    def feedback_upload_limits():
        if request.method == 'POST' and request.endpoint in ('meetings.create', 'meetings.detail'):
            request.max_content_length = 384 * 1024
            request.max_form_memory_size = 384 * 1024
        if request.method == 'POST' and request.endpoint == 'golden_rules.save_state':
            from golden_rules_store import MAX_REQUEST
            request.max_content_length = MAX_REQUEST
        # Run before CSRFProtect reads form data. PBR has several bounded text
        # sections; allow their URL-encoded Unicode content at the field limits.
        if request.method == 'POST' and request.endpoint == 'planning.pbr':
            request.max_content_length = 256 * 1024
            request.max_form_memory_size = 256 * 1024
            request.max_form_parts = 50
        if request.method == 'POST' and request.endpoint in ('ilr.create', 'ilr.board', 'ilr.respond'):
            request.max_content_length = 768 * 1024
            request.max_form_memory_size = 256 * 1024
            request.max_form_parts = 200
        if request.method == 'POST' and request.endpoint == 'meetings.upload_documents':
            from meeting_documents import MAX_REQUEST_BYTES
            request.max_content_length = MAX_REQUEST_BYTES
            request.max_form_memory_size = 128 * 1024
            request.max_form_parts = 30
        # Other forms retain their small limit; feedback has its own upload routes.
        upload_endpoint = (request.endpoint in ('feedback.submit', 'feedback.track') and app.config.get('FEEDBACK_PUBLIC_ENABLED')) or request.endpoint in ('feedback.review', 'feedback.prepare_reply', 'feedback.manual')
        if request.method == 'POST' and upload_endpoint:
            from feedback_attachments import MAX_REQUEST_BYTES
            request.max_content_length = MAX_REQUEST_BYTES
            request.max_form_memory_size = 128 * 1024
            request.max_form_parts = 100
            if request.mimetype == 'multipart/form-data':
                visitor_limit('feedback-upload', 12)
    CSRFProtect(app)

    @app.before_request
    def identify():
        g.user = None
        if is_public_host():
            if request.path == '/' and request.method == 'GET':
                return redirect('/feedback', 302)
            if request.endpoint not in PUBLIC_ENDPOINTS | {'static', 'health'}:
                abort(404)
        if request.endpoint in PUBLIC_ENDPOINTS | ILR_PUBLIC_ENDPOINTS:
            return  # Public forms never acquire portal account privileges.
        if request.endpoint in ("static", "health"):
            return
        token = session.get("access")
        if token:
            record = sessions.find_one(
                {"_id": digest(token), "expires": {"$gt": now()}}
            )
            if record:
                g.user = users.find_one(
                    {
                        "_id": record["uid"],
                        "status": "active",
                        "version": record["version"],
                    }
                )
            if not g.user:
                session.clear()
            else:
                g.user.update(hierarchy.profile(g.user) or {})
                app.extensions['assignments'].claim(g.user)

    @app.after_request
    def headers(response):
        response.headers["Cache-Control"] = (
            "public, max-age=3600" if request.endpoint == "static" else "no-store"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        # HTTPS CSRF protection verifies same-origin form submissions. External
        # navigation does not receive the feedback page's referrer.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' https://tile.openstreetmap.org; "
            "font-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
        )
        if app.config["SESSION_COOKIE_SECURE"]:
            response.headers["Strict-Transport-Security"] = "max-age=31536000"
        return golden_rules_headers(response)

    def throttle(action, subject, maximum, window=900):
        current = now()
        bucket = int(current.timestamp()) // window
        key = hmac.new(
            app.secret_key.encode(), f"{action}/{subject}/{bucket}".encode(), "sha256"
        ).hexdigest()
        doc = limits.find_one_and_update(
            {"_id": key},
            {
                "$inc": {"count": 1},
                "$setOnInsert": {"expires": current + timedelta(seconds=window * 2)},
            },
            upsert=True,
            return_document=ReturnDocument.AFTER,
        )
        if doc["count"] > maximum:
            abort(429)

    def visitor_limit(action, maximum):
        # Render appends its client address at the trusted right edge of X-Forwarded-For.
        peer = request.remote_addr or ""
        if os.environ.get("RENDER") and request.access_route:
            peer = request.access_route[-1]
        throttle(action, peer, maximum)

    def protected(fn=None, *, admin=False):
        def decorate(handler):
            @wraps(handler)
            def checked(*args, **kwargs):
                if not g.user:
                    return redirect(url_for("login"))
                if admin and g.user.get("role") != "admin":
                    abort(403)
                return handler(*args, **kwargs)

            return checked

        return decorate(fn) if fn else decorate

    def page(view, **kwargs):
        if not hasattr(g, 'user'):
            g.user = None
        units = hierarchy.choices()
        return render_template("main.html", view=view, orgs=[u["name"] for u in units if u["kind"] == "organisation"],
                               org_units=units, hierarchy_ready=hierarchy.ready(), navigation=navigation_context(view, kwargs),
                               profile_complete=bool(g.user and hierarchy.profile(g.user)), **kwargs)

    def sign_out():
        if session.get("access"):
            sessions.delete_one({"_id": digest(session["access"])})
        session.clear()

    def sign_in(account, *, record_login=True):
        g.security_identity = account
        app.extensions['assignments'].claim(account)
        sign_out()
        raw = secrets.token_urlsafe(32)
        sessions.insert_one(
            {
                "_id": digest(raw),
                "uid": account["_id"],
                "version": account["version"],
                "expires": now() + app.permanent_session_lifetime,
            }
        )
        if record_login:
            users.update_one({"_id": account["_id"]}, {"$max": {"last_login_at": now()}})
        session.permanent = True
        session["access"] = raw

    @app.get("/health")
    def health():
        database.command("ping")
        return {"status": "ok"}

    @app.route("/", methods=["GET", "POST"])
    @app.route("/register", methods=["GET", "POST"])
    def register():
        if g.user:
            return redirect(url_for("workspace"))
        if request.method == "POST":
            visitor_limit("register", 16)
            name, email, org = (
                request.form.get("name", "").strip(),
                email_field(),
                request.form.get("org"),
            )
            try:
                membership = hierarchy.path(request.form.get('org_id', ''), request.form.get('function_id', ''), request.form.get('subfunction_id', ''))
            except HierarchyError as error:
                return page('register', error=str(error)), 400
            if not 1 <= len(name) <= 80 or not valid_email(email):
                return (
                    page(
                        "register",
                        error="Enter your name, a valid email address and an organisation.",
                    ),
                    400,
                )
            try:
                users.insert_one(
                    {
                        "name": name,
                        "email": email,
                        **membership,
                        "status": "pending",
                        "role": "member",
                        "version": 1,
                        "created": now(),
                        "updated": now(),
                    }
                )
            except DuplicateKeyError:
                # Only mark a request against an imported pending account. Never
                # overwrite identity, membership, credentials or permissions here.
                users.update_one({'email':email,'status':'pending','legacy_imported':True,
                                  'access_requested_at':{'$exists':False}},
                                 {'$set':{'access_requested_at':now()}})
            return redirect(url_for("submitted"), 303)
        return page("register")

    @app.get("/request-received")
    def submitted():
        return page("submitted")

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if g.user:
            return redirect(url_for("workspace"))
        if request.method == "POST":
            visitor_limit("login", 80)
            email, password = email_field(), request.form.get("password", "")
            throttle("login-account", email, 15)
            account = users.find_one({"email": email, "status": "active"})
            correct = matches(
                (account or {}).get("password_hash", DUMMY_HASH), password[:129]
            )
            if not account or not correct or len(password) > 128:
                return (
                    page(
                        "login",
                        error="Sign-in failed. Check your details and make sure you have activated your account.",
                    ),
                    401,
                )
            sign_in(account)
            return redirect(url_for("workspace"), 303)
        return page("login")

    @app.post("/logout")
    def logout():
        sign_out()
        return redirect(url_for("login"), 303)

    @app.get("/help")
    def help_page():
        registration = url_for("register")
        if is_golden_rules_host():
            origin = app.config.get("PUBLIC_BASE_URL") or "https://portal.ecperformance.co.uk"
            registration = origin.rstrip("/") + registration
        return page("help", title="Help" if g.user else "Access help", registration=registration)

    @app.get("/help/guides/<filename>")
    def help_guide(filename):
        if filename not in {"Getting_access.pdf", "Portal_process_chart.pdf", "Portal_process_chart.drawio"}:
            abort(404)
        if filename != "Getting_access.pdf" and not g.user:
            return redirect(url_for("login"))
        editable = filename.endswith(".drawio")
        return send_from_directory(
            "help_guides", filename,
            mimetype="application/octet-stream" if editable else "application/pdf",
            as_attachment=editable or request.args.get("download") == "1",
        )

    @app.route("/forgot", methods=["GET", "POST"])
    def forgot():
        if request.method == "POST":
            visitor_limit("recovery", 18)
            email = email_field()
            if valid_email(email):
                users.update_one(
                    {"email": email, "status": "active"}, {"$set": {"recovery": True}}
                )
            return page("recovery_requested")
        return page("forgot")

    @app.route("/activate", methods=["GET", "POST"])
    def activate():
        if request.method == "GET":
            return page("activate")
        visitor_limit("activate", 32)
        token, password = request.form.get("token", ""), request.form.get(
            "password", ""
        )
        if not good_password(password) or password != request.form.get("confirm"):
            return (
                page(
                    "activate",
                    error="Use 15 to 128 characters and enter the same password twice.",
                ),
                400,
            )
        criteria = {
            "link_hash": digest(token),
            "link_until": {"$gt": now()},
            "status": {"$in": ["invited", "active"]},
        }
        if len(token) < 32 or not users.find_one(criteria, {"_id": 1}):
            return page("invalid_link"), 400
        account = users.find_one_and_update(
            criteria,
            {
                "$set": {
                    "status": "active",
                    "password_hash": PASSWORDS.hash(password),
                    "updated": now(),
                    "recovery": False,
                },
                "$inc": {"version": 1},
                "$unset": {"link_hash": "", "link_until": ""},
            },
            return_document=ReturnDocument.AFTER,
        )
        if not account:
            return page("invalid_link"), 400
        sign_in(account)
        return redirect(url_for("workspace"), 303)

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if not app.config["SETUP_KEY"] or users.find_one({"owner": True}, {"_id": 1}):
            abort(404)
        if request.method == "POST":
            visitor_limit("setup", 8)
            if not hmac.compare_digest(
                request.form.get("key", "").encode(), app.config["SETUP_KEY"].encode()
            ):
                return page("setup", error="The setup key is incorrect."), 403
            email, name, password = (
                email_field(),
                request.form.get("name", "").strip(),
                request.form.get("password", ""),
            )
            org = request.form.get("org")
            if (
                not valid_email(email)
                or not 1 <= len(name) <= 80
                or not good_password(password)
                or org not in [u["name"] for u in hierarchy.choices() if u["kind"] == "organisation"]
            ):
                return (
                    page(
                        "setup",
                        error="Check your details and use a password of 15 to 128 characters.",
                    ),
                    400,
                )
            try:
                account = users.find_one_and_update(
                    {"email": email, "owner": {"$ne": True}},
                    {
                        "$set": {
                            "name": name,
                            "org": org,
                            "owner": True,
                            "role": "admin",
                            "status": "active",
                            "password_hash": PASSWORDS.hash(password),
                            "updated": now(),
                        },
                        "$setOnInsert": {"created": now()},
                        "$inc": {"version": 1},
                        "$unset": {"link_hash": "", "link_until": "", "recovery": ""},
                    },
                    upsert=True,
                    return_document=ReturnDocument.AFTER,
                )
            except DuplicateKeyError:
                abort(409)
            sign_in(account)
            return redirect(url_for("review"), 303)
        return page("setup")

    @app.get("/workspace")
    @protected
    def workspace():
        if is_golden_rules_host():
            return redirect(url_for('golden_rules.frontend'))
        if not hierarchy.profile(g.user) and g.user.get('role') != 'admin':
            return redirect(url_for('profile'))
        app.extensions["planning"]["reconcile"]()
        return app.extensions["planning"]["dashboard"]()

    @app.route('/profile', methods=['GET', 'POST'])
    @protected
    def profile():
        if request.method == 'POST':
            try:
                membership = hierarchy.path(request.form.get('org_id', ''), request.form.get('function_id', ''), request.form.get('subfunction_id', ''))
            except HierarchyError as error:
                return page('profile', error=str(error)), 400
            if hierarchy.profile(g.user) and g.user.get('role') != 'admin':
                return page('profile', error='Ask an administrator to change your reviewed organisation details.'), 403
            users.update_one({'_id': g.user['_id'], 'version': g.user['version'], 'status': 'active'},
                             {'$set': {**membership, 'updated': now()}, '$push': {'profile_history': {'at': now(), 'by': g.user['_id'], **membership}}})
            flash('Your organisation details have been saved.')
            return redirect(url_for('workspace'), 303)
        return page('profile')

    @app.route('/settings', methods=['GET', 'POST'])
    @protected(admin=True)
    def settings():
        error = None
        code = 200
        if request.method == 'POST':
            try:
                flash(hierarchy.save(request.form, g.user['_id']))
                return redirect(url_for('settings', section=request.form.get('kind', 'organisation')), 303)
            except HierarchyError as exc:
                error, code = str(exc), 400
        units = hierarchy.all()
        names = {u['_id']: u['name'] for u in units}
        section = request.args.get('section', request.form.get('kind', 'home'))
        if section not in (*LABELS, 'home'):
            abort(404)
        return page('settings', units=units, unit_names=names, section=section, list_labels=LABELS, error=error), code


    @app.route("/account", methods=["GET", "POST"])
    @protected
    def account():
        if request.method == "POST":
            action = request.form.get("action")
            if action == "name":
                name = request.form.get("name", "").strip()
                if not 1 <= len(name) <= 80:
                    return (
                        page("account", error="Enter a name of up to 80 characters."),
                        400,
                    )
                users.update_one(
                    {"_id": g.user["_id"]}, {"$set": {"name": name, "updated": now()}}
                )
                flash("Your name has been updated.")
            elif action == "password":
                throttle("change-password", str(g.user["_id"]), 12)
                old, new = request.form.get("current", ""), request.form.get(
                    "password", ""
                )
                if (
                    not matches(g.user["password_hash"], old[:129])
                    or not good_password(new)
                    or new != request.form.get("confirm")
                ):
                    return (
                        page(
                            "account",
                            error="Check your current password and enter the same new password twice.",
                        ),
                        400,
                    )
                updated = users.find_one_and_update(
                    {
                        "_id": g.user["_id"],
                        "version": g.user["version"],
                        "status": "active",
                    },
                    {
                        "$set": {
                            "password_hash": PASSWORDS.hash(new),
                            "updated": now(),
                            "recovery": False,
                        },
                        "$inc": {"version": 1},
                        "$unset": {"link_hash": "", "link_until": ""},
                    },
                    return_document=ReturnDocument.AFTER,
                )
                if not updated:
                    abort(409)
                sign_in(updated, record_login=False)
                flash("Password changed. Other sessions have been signed out.")
            else:
                abort(400)
            return redirect(url_for("account"), 303)
        return page("account")

    @app.get("/review")
    @protected(admin=True)
    def review():
        return app.extensions['user_management'].render(default_status='pending')

    @app.post('/planning/people/new-owner')
    @protected
    def action_owner_person():
        if g.user.get('role') not in ('admin', 'member'):
            abort(403)
        throttle('new-action-person', str(g.user['_id']), 20)
        name = request.form.get('name', '').strip()
        try:
            email = normalise_email(request.form.get('email', ''))
            if not 1 <= len(name) <= 80 or any(ord(char) < 32 for char in name):
                raise ValueError('Enter the person’s name using up to 80 characters.')
        except ValueError as exc:
            return {'error': str(exc)}, 400
        fields = {'name': 1, 'email': 1, 'status': 1}
        person = users.find_one({'email': email}, fields)
        created = False
        if not person:
            person = {'name': name, 'email': email, 'org': '', 'org_id': '',
                'function_id': '', 'subfunction_id': '', 'status': 'pending', 'role': 'member',
                'version': 1, 'created': now(), 'updated': now(), 'access_requested_at': now(),
                'requested_by': str(g.user['_id']), 'request_source': 'action_owner'}
            try:
                users.insert_one(person)
                created = True
            except DuplicateKeyError:
                # A concurrent request for the same normalised email wins once.
                person = users.find_one({'email': email}, fields)
                if not person:
                    raise
        g.action_owner_target_id = str(person['_id'])
        label = person.get('name') or person['email']
        if created:
            message = label + ' added to the account approval and invitation queue and selected as owner.'
        elif person['status'] == 'active':
            message = 'Selected existing person: ' + label + '.'
        elif person['status'] == 'pending':
            message = label + ' is already awaiting account approval. Selected as owner.'
        elif person['status'] == 'invited':
            message = label + ' is already awaiting account activation. Selected as owner.'
        else:
            message = label + ' already has an account that needs an administrator’s review. Selected as owner.'
        return {'created': created, 'person': {'name': label, 'email': person['email'], 'status': person['status']},
            'message': message, 'review_url': url_for('planning.config', section='people', id=str(person['_id']))
                if g.user['role'] == 'admin' and person['status'] != 'active' else ''}, 201 if created else 200

    @app.post("/review/<uid>")
    @protected(admin=True)
    def decide(uid):
        if not ObjectId.is_valid(uid):
            abort(404)
        target = users.find_one({"_id": ObjectId(uid)})
        if not target:
            abort(404)
        action = request.form.get("action")
        rules = {
            "approve": ("pending", "revoked", "declined"),
            "reissue": ("invited",),
            "decline": ("pending",),
            "revoke": ("invited", "active"),
            "reset": ("active",),
            "promote": ("active",),
            "demote": ("active",),
        }
        if action not in rules or target["status"] not in rules[action]:
            abort(409)
        if target.get("owner") and action != "reset":
            abort(403)
        if target.get("role") == "admin" and (
            not g.user.get("owner") or action not in ("reset", "demote", "revoke")
        ):
            abort(403)
        if action in ("promote", "demote") and not g.user.get("owner"):
            abort(403)
        criteria = {
            "_id": target["_id"],
            "status": target["status"],
            "version": target["version"],
        }
        patch = {"updated": now(), "reviewed_by": g.user["_id"]}
        update = {"$set": patch, "$inc": {"version": 1}}
        if action in ("approve", "reissue", "reset"):
            if action == "reset" and not target.get("recovery"):
                abort(409)
            origin = app.config.get("PUBLIC_BASE_URL")
            if not origin:
                return (
                    page(
                        "problem",
                        title="Link creation unavailable",
                        message="Set the public service URL before issuing links.",
                    ),
                    503,
                )
            token = secrets.token_urlsafe(32)
            patch.update(
                link_hash=digest(token), link_until=now() + timedelta(hours=24)
            )
            if action != "reset":
                patch["status"] = "invited"
            else:
                # Keep existing sessions valid until the holder actually redeems a reset link.
                update.pop("$inc")
                criteria.update(recovery=True)
                patch["recovery"] = False
            if not users.update_one(criteria, update).matched_count:
                abort(409)
            link = origin.rstrip("/") + "/activate#" + token
            body = (
                "Use this one-time link within 24 hours to set your East Coast Performance Planning password.\n\n"
                + link
            )
            mailto = (
                "mailto:"
                + quote(target["email"], safe="@")
                + "?"
                + urlencode(
                    {"subject": "East Coast Performance Planning account", "body": body}
                )
            )
            delivery = send_account_link(
                app.config, target["email"], link, reset=action == "reset"
            )
            users.update_one(
                {"_id": target["_id"], "link_hash": digest(token)},
                {"$set": {"link_delivery": {**delivery, "updated": now()}}},
            )
            return page(
                "issued", link=link, recipient=target["email"], mailto=mailto,
                delivery=delivery["status"],
            )
        if action in ("promote", "demote"):
            patch["role"] = "admin" if action == "promote" else "member"
        else:
            patch.update(
                role="member",
                status="declined" if action == "decline" else "revoked",
                recovery=False,
            )
            update["$unset"] = {"password_hash": "", "link_hash": "", "link_until": ""}
        if not users.update_one(criteria, update).matched_count:
            abort(409)
        flash(
            {
                "promote": "Approver access granted.",
                "demote": "Approver access removed.",
                "decline": "Request declined.",
                "revoke": "Access revoked.",
            }[action]
        )
        return redirect(url_for('planning.config', section='people', id=uid, status=target['status']), 303)

    @app.errorhandler(CSRFError)
    def csrf_error(error):
        if request.endpoint == 'ilr.respond':
            return recover_ilr_submission()
        if request.endpoint == 'feedback.submit' and app.config.get('FEEDBACK_PUBLIC_ENABLED'):
            return recover_feedback_submission()
        return (
            page(
                "problem",
                title="Form expired",
                message="Reopen the page and submit the form again.",
            ),
            400,
        )

    @app.errorhandler(PyMongoError)
    def db_error(error):
        return (
            page(
                "problem",
                title="Temporarily unavailable",
                message="Account services are unavailable. Please try again shortly.",
            ),
            503,
        )

    for code, title, detail in [
        (403, "Access restricted", "Your account does not have permission to perform this action."),
        (
            404,
            "Page unavailable",
            "This page is unavailable or the address has changed.",
        ),
        (
            409,
            "Record already updated",
            "Another change has been saved. Reopen the record and check the latest version before trying again.",
        ),
        (429, "Too many attempts", "Please wait 15 minutes before trying again."),
    ]:

        def handler(error, code=code, title=title, detail=detail):
            return page("problem", title=title, message=detail), code

        app.register_error_handler(code, handler)
    from user_management import UserManagement
    app.extensions['user_management'] = UserManagement(database, hierarchy, page)
    register_golden_rules(app, database, protected, throttle)
    register_navigation(app, database)
    recover_feedback_submission = register_feedback(app, database, protected, page, visitor_limit, throttle)
    recover_ilr_submission = register_ilr(app, database, protected, page, visitor_limit)
    register_meetings(app, database, protected, page, throttle, hierarchy)
    register_planning(app, database, hierarchy, protected, page)
    register_reporting(app, database, protected)
    register_security_history(app, database, protected, page)
    return app
