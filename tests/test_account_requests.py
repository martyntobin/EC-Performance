import re
from datetime import timedelta

from app import now
from test_accounts import env, get, owner, post


def test_new_request_appears_on_first_page_above_imported_backlog(env):
    app, db = env
    admin = owner(app)
    imported_at = now() - timedelta(days=30)
    db.users.insert_many([
        {
            "name": f"Imported colleague {i:02}",
            "email": f"imported-{i}@example.com",
            "org": "LNER", "status": "pending", "role": "member", "version": 1,
            "legacy_imported": True, "created": imported_at, "updated": imported_at,
        }
        for i in range(30)
    ])
    response = post(app.test_client(), "/register", {
        "name": "Spencer Jones", "email": "spencer@example.com",
        "org_id": "org-network-rail", "function_id": "test-fn", "subfunction_id": "test-sub",
    })
    assert response.status_code == 303
    first = get(admin, "/review")
    assert first.status_code == 200
    assert b">Spencer Jones</a>" in first.data
    assert first.data.index(b">Spencer Jones</a>") < first.data.index(b"Imported colleague")
    second = get(admin, "/review?page=2")
    first_names = re.findall(rb'class="user-name"[^>]*>(.*?)</a>', first.data)
    second_names = re.findall(rb'class="user-name"[^>]*>(.*?)</a>', second.data)
    assert not set(first_names).intersection(second_names)
    assert len(first_names) + len(second_names) == 31


def test_pending_order_uses_access_request_time_for_imported_accounts(env):
    app, db = env
    admin = owner(app)
    received = now()
    db.users.insert_many([
        {
            "name": "Recent imported request", "email": "recent-import@example.com",
            "org": "LNER", "status": "pending", "role": "member", "version": 1,
            "legacy_imported": True, "created": received - timedelta(days=90),
            "updated": received, "access_requested_at": received,
        },
        {
            "name": "New account request", "email": "new-request@example.com",
            "org": "LNER", "status": "pending", "role": "member", "version": 1,
            "created": received - timedelta(minutes=5), "updated": received,
        },
        {
            "name": "Earlier imported request", "email": "earlier-import@example.com",
            "org": "LNER", "status": "pending", "role": "member", "version": 1,
            "legacy_imported": True, "created": received - timedelta(days=30),
            "updated": received, "access_requested_at": received - timedelta(minutes=10),
        },
    ])
    response = get(admin, "/review")
    assert response.status_code == 200
    assert re.findall(rb'class="user-name"[^>]*>(.*?)</a>', response.data) == [
        b"Recent imported request", b"New account request", b"Earlier imported request",
    ]
