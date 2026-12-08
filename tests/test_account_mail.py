import json
import re

import pytest

from test_accounts import (
    EMAIL, activate, env, get, issue, owner, post, request_member,
)


ORIGIN = "https://portal.ecperformance.co.uk"


class ProviderResponse:
    def __init__(self, body=b'{"id":"provider-message-id"}'):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size):
        return self.body[:size]


def enable(app):
    app.config.update(
        MAIL_ACCOUNTS_ENABLED=True,
        RESEND_API_KEY="test-only-email-key",
        MAIL_FROM="Performance Planning Portal <portal@ecperformance.co.uk>",
        PUBLIC_BASE_URL=ORIGIN,
    )


def test_approval_sends_only_to_stored_recipient_and_keeps_token_private(env, monkeypatch):
    app, db = env
    enable(app)
    requests = []

    def provider(request, timeout):
        requests.append(request)
        assert timeout == 5
        return ProviderResponse()

    monkeypatch.setattr("account_mail.urlopen", provider)
    admin = owner(app)
    member, user = request_member(app, db)
    path = "/review/" + str(user["_id"])
    assert post(member, path, {"action": "approve"}, "/").status_code == 302
    assert not requests
    response = post(
        admin, path, {"action": "approve", "email": "wrong@example.com"}, "/review"
    )
    assert response.status_code == 200
    assert b"Account email queued" in response.data
    assert b"Open email draft" not in response.data
    assert len(requests) == 1
    payload = json.loads(requests[0].data)
    assert payload["to"] == [EMAIL]
    assert payload["from"] == app.config["MAIL_FROM"]
    link = re.search(rb'id="issued-link" value="([^"]+)"', response.data)[1].decode()
    assert link.startswith(ORIGIN + "/activate#")
    assert link in payload["text"] and link in payload["html"]
    token = link.split("#")[1]
    saved = db.users.find_one({"_id": user["_id"]})
    assert saved["status"] == "invited"
    assert saved["link_delivery"]["status"] == "accepted"
    assert saved["link_delivery"]["provider_id"] == "provider-message-id"
    assert token not in str(saved)
    assert "test-only-email-key" not in str(saved)
    assert post(admin, path, {"action": "approve"}, "/review").status_code == 409
    assert len(requests) == 1
    assert activate(member, token).status_code == 303


@pytest.mark.parametrize("missing", ["MAIL_ACCOUNTS_ENABLED", "RESEND_API_KEY", "MAIL_FROM"])
def test_incomplete_sender_keeps_manual_flow_without_network(env, monkeypatch, missing):
    app, db = env
    enable(app)
    app.config[missing] = False if missing == "MAIL_ACCOUNTS_ENABLED" else ""
    monkeypatch.setattr("account_mail.urlopen", lambda *a, **kw: pytest.fail("No sending allowed"))
    admin = owner(app)
    member, user = request_member(app, db)
    response = post(admin, "/review/" + str(user["_id"]), {"action": "approve"}, "/review")
    assert response.status_code == 200
    assert b"Open email draft" in response.data
    assert b"Account email queued" not in response.data
    assert db.users.find_one({"_id": user["_id"]})["link_delivery"]["status"] == "disabled"


@pytest.mark.parametrize("body", [None, b"not json", b"{}", b"[]", b'{"id":null}'])
def test_unconfirmed_send_preserves_usable_manual_link(env, monkeypatch, body):
    app, db = env
    enable(app)

    def provider(*args, **kwargs):
        if body is None:
            raise TimeoutError("private provider diagnostics")
        return ProviderResponse(body)

    monkeypatch.setattr("account_mail.urlopen", provider)
    admin = owner(app)
    member, user = request_member(app, db)
    response = post(admin, "/review/" + str(user["_id"]), {"action": "approve"}, "/review")
    assert response.status_code == 200
    assert b"Automatic email sending could not be confirmed" in response.data
    assert b"Open email draft" in response.data
    assert b"private provider diagnostics" not in response.data
    token = re.search(rb"/activate#([A-Za-z0-9_-]+)", response.data)[1].decode()
    saved = db.users.find_one({"_id": user["_id"]})
    assert saved["link_delivery"]["status"] == "unconfirmed"
    assert token not in str(saved)
    assert "private provider diagnostics" not in str(saved)
    assert activate(member, token).status_code == 303


def test_reissue_and_reset_send_new_private_links_with_distinct_keys(env, monkeypatch):
    app, db = env
    enable(app)
    requests = []

    def provider(request, **kwargs):
        requests.append(request)
        return ProviderResponse()

    monkeypatch.setattr("account_mail.urlopen", provider)
    admin = owner(app)
    member, user = request_member(app, db)
    first = issue(admin, user["_id"])
    second = issue(admin, user["_id"], "reissue", "invited")
    assert activate(member, first).status_code == 400
    assert activate(member, second).status_code == 303
    assert post(app.test_client(), "/forgot", {"email": EMAIL}).status_code == 200
    reset = issue(admin, user["_id"], "reset", "recovery")
    assert len(requests) == 3
    payloads = [json.loads(request.data) for request in requests]
    assert all(payload["to"] == [EMAIL] for payload in payloads)
    assert payloads[-1]["subject"] == "Reset your Portal password"
    assert len({request.get_header("Idempotency-key") for request in requests}) == 3
    assert activate(app.test_client(), reset).status_code == 303
