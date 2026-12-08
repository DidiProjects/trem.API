"""POST /internal/serverscripts/events: the serverScripts API tells trem.API its LLM service
session changed state (webhook service.state_changed, signed with the client's callback secret)."""

import hashlib
import hmac
import json
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.v1.routers import scripts_events
from app.core.config import get_settings
from app.infrastructure.http import llm_service_client as module
from app.main import app

SECRET = "test-callback-secret"
HOOK = "/internal/serverscripts/events"
SESSION = "6f1c2b8e-1d2a-4c3b-9e8f-0a1b2c3d4e5f"


@pytest.fixture
def http(monkeypatch):
    monkeypatch.setattr(get_settings(), "SCRIPTS_CALLBACK_SECRET", SECRET)
    monkeypatch.setattr(module, "_session", module.ServiceSession())
    monkeypatch.setattr(scripts_events, "_seen", type(scripts_events._seen)())
    module._session.id = SESSION
    return TestClient(app, base_url="https://testserver")


def _event(delivery=1, state="ended", service=SESSION, at=None, event="service.state_changed"):
    at = at or datetime.now(UTC)
    data = {"service_id": service, "state": state, "reason": "idle", "at": at.isoformat()}
    return json.dumps(
        {"id": delivery, "event": event, "at": at.isoformat(), "data": data}, separators=(",", ":")
    ).encode()


def _post(http, body, secret=SECRET, signature=None):
    signature = signature or "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return http.post(
        HOOK, content=body, headers={"X-Signature": signature, "Content-Type": "application/json"}
    )


class TestServiceEvents:
    def test_an_ended_session_is_forgotten(self, http):
        response = _post(http, _event())
        assert response.status_code == 200 and response.json() == {"handled": True}
        assert module._session.id is None

    def test_another_session_is_left_alone(self, http):
        assert _post(http, _event(service="outra")).json() == {"handled": False}
        assert module._session.id == SESSION

    def test_running_wakes_the_waiter_and_keeps_the_session(self, http):
        assert _post(http, _event(state="running")).json() == {"handled": True}
        assert module._session.changed.is_set() and module._session.id == SESSION

    def test_a_wrong_or_missing_signature_is_refused(self, http):
        assert _post(http, _event(), secret="outro").status_code == 401
        assert http.post(HOOK, content=_event()).status_code == 401
        assert module._session.id == SESSION

    def test_a_stale_body_is_refused(self, http):
        old = datetime.now(UTC) - timedelta(minutes=10)
        assert _post(http, _event(at=old)).status_code == 401
        assert module._session.id == SESSION

    def test_a_repeated_delivery_is_ignored(self, http):
        _post(http, _event(state="running"))
        module._session.changed.clear()
        assert _post(http, _event(state="running")).json() == {"handled": False}
        assert not module._session.changed.is_set()

    def test_other_events_are_accepted_and_ignored(self, http):
        response = _post(http, _event(event="batch.finished"))
        assert response.status_code == 200 and response.json() == {"handled": False}
        assert module._session.id == SESSION

    def test_without_the_secret_the_route_does_not_exist(self, http, monkeypatch):
        monkeypatch.setattr(get_settings(), "SCRIPTS_CALLBACK_SECRET", None)
        assert _post(http, _event()).status_code == 404
