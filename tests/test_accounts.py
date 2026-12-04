import os
import re
import uuid
from datetime import timedelta

import mongomock
import pytest
from pymongo import MongoClient

from app import create_app, now

BASE = "https://planning.test"
PW = "station orchard timetable"
ADMIN = "reviewer@example.com"
EMAIL = "member@example.com"


@pytest.fixture
def env():
    uri = os.environ.get("TEST_MONGODB_URI")
    client = (
        MongoClient(uri, tz_aware=True) if uri else mongomock.MongoClient(tz_aware=True)
    )
    db = client["ec_test_" + uuid.uuid4().hex]
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-only-cookie-signing-key",
            "SETUP_KEY": "test-only-setup-key",
            "PUBLIC_BASE_URL": BASE,
        },
        db,
    )
    db.org_units.insert_many([
        {'_id':'test-fn','kind':'function','parent':'org-network-rail','name':'Operations','name_key':'operations','active':True,'revision':1},
        {'_id':'test-sub','kind':'subfunction','parent':'test-fn','name':'Delivery','name_key':'delivery','active':True,'revision':1}])
    try:
        yield app, db
    finally:
        client.drop_database(db.name)
        client.close()


def get(client, route):
    return client.get(route, base_url=BASE)


def post(client, route, data, form=None):
    page = get(client, form or route)
    csrf = re.search(rb'name="csrf_token" value="([^"]+)"', page.data)
    assert csrf, page.status_code
    return client.post(
        route,
        data={**data, "csrf_token": csrf[1].decode()},
        base_url=BASE,
        headers={"Referer": BASE + (form or route)},
    )


def owner(app):
    c = app.test_client()
    r = post(
        c,
        "/setup",
        {
            "key": "test-only-setup-key",
            "name": "Reviewer",
            "email": ADMIN,
            "org": "LNER",
            "password": PW,
        },
    )
    assert r.status_code == 303
    return c


def request_member(app, db):
    c = app.test_client()
    r = post(
        c,
        "/",
        {
            "email": EMAIL.upper(),
            "name": "Member",
            "org_id": "org-network-rail", "function_id": "test-fn", "subfunction_id": "test-sub",
            "role": "admin",
            "status": "active",
        },
    )
    assert r.status_code == 303
    return c, db.users.find_one({"email": EMAIL})


def issue(c, uid, action="approve", group="pending"):
    r = post(c, "/review/" + str(uid), {"action": action}, "/review?status=" + group)
    assert r.status_code == 200, r.data
    return re.search(rb"/activate#([A-Za-z0-9_-]+)", r.data)[1].decode()


def activate(c, token, pw=PW):
    return post(c, "/activate", {"token": token, "password": pw, "confirm": pw})


def test_registration_requires_approval_and_activation(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    assert user["status"] == "pending" and user["role"] == "member"
    assert "password_hash" not in user
    assert get(member, "/workspace").status_code == 302
    assert post(member, "/login", {"email": EMAIL, "password": PW}).status_code == 401
    assert (
        post(
            member, "/", {"email": EMAIL, "name": "Changed", "org_id":"org-network-rail","function_id":"test-fn","subfunction_id":"test-sub"}
        ).status_code
        == 303
    )
    assert db.users.find_one({"email": EMAIL})["name"] == "Member"
    assert (
        post(
            member, "/review/" + str(user["_id"]), {"action": "approve"}, "/"
        ).status_code
        == 302
    )
    token = issue(admin, user["_id"])
    assert get(member, "/workspace").status_code == 302
    assert post(member, "/login", {"email": EMAIL, "password": PW}).status_code == 401
    assert activate(member, token).status_code == 303
    assert activate(app.test_client(), token).status_code == 400
    assert b"Welcome, Member" in get(member, "/workspace").data
    assert get(member, "/review").status_code == 403
    assert get(app.test_client(), "/setup").status_code == 404
    assert get(member, "/account").status_code == 200
    assert (
        post(
            member,
            "/account",
            {"action": "name", "name": "Updated member", "role": "admin"},
        ).status_code
        == 303
    )
    assert db.users.find_one({"email": EMAIL})["name"] == "Updated member"


def test_expiry_reissue_revocation_and_recovery(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    first = issue(admin, user["_id"])
    db.users.update_one(
        {"_id": user["_id"]}, {"$set": {"link_until": now() - timedelta(minutes=1)}}
    )
    assert activate(member, first).status_code == 400
    second = issue(admin, user["_id"], "reissue", "invited")
    assert activate(member, first).status_code == 400
    assert activate(member, second).status_code == 303
    second_browser = app.test_client()
    assert (
        post(second_browser, "/login", {"email": EMAIL, "password": PW}).status_code
        == 303
    )
    assert (
        post(
            member,
            "/account",
            {
                "action": "password",
                "current": PW,
                "password": PW + " newer",
                "confirm": PW + " newer",
            },
        ).status_code
        == 303
    )
    assert get(second_browser, "/account").status_code == 302
    recover = app.test_client()
    assert post(recover, "/forgot", {"email": EMAIL}).status_code == 200
    reset = issue(admin, user["_id"], "reset", "recovery")
    assert activate(recover, reset, PW + " reset").status_code == 303
    assert get(member, "/workspace").status_code == 302
    assert (
        post(
            admin,
            "/review/" + str(user["_id"]),
            {"action": "revoke"},
            "/review?status=active",
        ).status_code
        == 303
    )
    assert get(recover, "/workspace").status_code == 302
    assert (
        post(recover, "/login", {"email": EMAIL, "password": PW + " reset"}).status_code
        == 401
    )
    assert activate(recover, reset).status_code == 400


def test_decline_and_approver_permissions(env):
    app, db = env
    admin = owner(app)
    member, user = request_member(app, db)
    path = "/review/" + str(user["_id"])
    assert post(admin, path, {"action": "decline"}, "/review").status_code == 303
    assert post(member, "/login", {"email": EMAIL, "password": PW}).status_code == 401
    token = issue(admin, user["_id"], "approve", "declined")
    assert activate(member, token).status_code == 303
    assert (
        post(admin, path, {"action": "promote"}, "/review?status=active").status_code
        == 303
    )
    assert post(member, "/login", {"email": EMAIL, "password": PW}).status_code == 303
    assert get(member, "/review").status_code == 200
    owner_id = str(db.users.find_one({"email": ADMIN})["_id"])
    assert (
        post(
            member, "/review/" + owner_id, {"action": "revoke"}, "/review?status=active"
        ).status_code
        == 403
    )
    assert (
        post(admin, path, {"action": "demote"}, "/review?status=active").status_code
        == 303
    )
    assert get(member, "/review").status_code == 302
    assert post(member, "/login", {"email": EMAIL, "password": PW}).status_code == 303
    assert get(member, "/review").status_code == 403


def test_csrf_validation_and_public_pages(env):
    app, db = env
    c = app.test_client()
    assert c.post("/", data={"email": EMAIL}, base_url=BASE).status_code == 400
    assert (
        post(
            c, "/", {"email": "invalid", "name": "Test", "org": "Other organisation"}
        ).status_code
        == 400
    )
    for route in ["/", "/login", "/help", "/forgot", "/activate", "/request-received"]:
        response = get(c, route)
        assert response.status_code == 200
        assert response.headers["Cache-Control"] == "no-store"
    assert get(c, "/static/east-coast.webp").status_code == 200
    assert get(c, "/health").status_code == 200
    assert post(c, "/setup", {"key": "wrong"}).status_code == 403
