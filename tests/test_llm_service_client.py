"""
Testes do ServiceLlmClient: o modelo como sessão de serviço da serverScripts
(serverScripts.INFRA, plano 5.10). Abre a sessão quando não há uma, espera
ela responder, conversa pelo repasse e abre outra quando a plataforma encerra
a anterior. Usa httpx.MockTransport, como test_llm_client.py.
"""

import json
from unittest.mock import patch

import pytest

import httpx

from app.core.config import Settings, get_settings
from app.infrastructure.http import llm_service_client as module
from app.infrastructure.http.llm_client import LlmApiError, LlmClient
from app.infrastructure.http.llm_service_client import ServiceLlmClient, llm_client

SCRIPTS = "https://scripts-local.example:8444"
TOKEN_URL = "https://auth.example/application/o/token/"
SESSION = "6f1c2b8e-1d2a-4c3b-9e8f-0a1b2c3d4e5f"


def _settings_with(**overrides) -> Settings:
    data = get_settings().model_dump()
    data.update(overrides)
    return Settings(**data)


@pytest.fixture
def configured(monkeypatch):
    settings = _settings_with(
        SCRIPTS_SERVICES_URL=SCRIPTS,
        SCRIPTS_TOKEN_URL=TOKEN_URL,
        SCRIPTS_CLIENT_ID="trem",
        SCRIPTS_CLIENT_SECRET="segredo",
        LLM_SERVICE_POLL_SECONDS=0,
        LLM_TIMEOUT=5,
    )
    monkeypatch.setattr(module, "_session", module.ServiceSession())
    monkeypatch.setattr(module, "_tokens", module.ServiceTokens())
    with patch("app.infrastructure.http.llm_service_client.get_settings", return_value=settings):
        yield settings


class Platform:
    """The serverScripts API and authentik, as the client sees them."""

    def __init__(self, states=("queued", "starting", "running")):
        self.states = list(states)
        self.requests: list[httpx.Request] = []
        self.opened = 0
        self.tokens = 0
        self.relay_status = 200

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == TOKEN_URL:
            self.tokens += 1
            return httpx.Response(200, json={"access_token": f"tok-{self.tokens}", "expires_in": 300})
        assert request.headers["Authorization"].startswith("Bearer tok-")
        if request.method == "POST" and url == f"{SCRIPTS}/v1/services":
            self.opened += 1
            return httpx.Response(201, json={"id": SESSION, "state": "queued"})
        if request.method == "GET" and url == f"{SCRIPTS}/v1/services/{SESSION}":
            state = self.states.pop(0) if len(self.states) > 1 else self.states[0]
            return httpx.Response(200, json={"id": SESSION, "state": state})
        if url == f"{SCRIPTS}/v1/services/{SESSION}/http/v1/chat/completions":
            if self.relay_status != 200:
                return httpx.Response(self.relay_status, json={"code": "service_not_ready"})
            return httpx.Response(200, json={"choices": [{"message": {"content": "oi"}}]})
        return httpx.Response(404)


def _with(platform):
    client = ServiceLlmClient()
    original = client._client

    def _patched():
        real = original()
        real._transport = httpx.MockTransport(platform)
        return real

    client._client = _patched
    return client


class TestChoice:
    def test_service_session_when_configured(self, configured):
        assert isinstance(llm_client(), ServiceLlmClient)

    def test_trem_llm_otherwise(self):
        settings = _settings_with(SCRIPTS_SERVICES_URL=None, LLM_API_URL="http://trem-llm:8080")
        with patch("app.infrastructure.http.llm_service_client.get_settings", return_value=settings), patch(
            "app.infrastructure.http.llm_client.get_settings", return_value=settings
        ):
            assert isinstance(llm_client(), LlmClient)

    def test_missing_credentials_is_503(self, configured):
        configured.SCRIPTS_CLIENT_SECRET = None
        with pytest.raises(LlmApiError) as exc:
            ServiceLlmClient()
        assert exc.value.status_code == 503


class TestSession:
    async def test_no_session_sleeps_without_opening_one(self, configured):
        platform = Platform()
        assert await _with(platform).is_sleeping() is True
        assert platform.opened == 0 and platform.requests == []

    async def test_wake_opens_a_session_and_waits_until_it_answers(self, configured):
        platform = Platform()
        client = _with(platform)
        await client.wake()
        opening = next(r for r in platform.requests if r.method == "POST" and r.url.path == "/v1/services")
        assert json.loads(opening.content) == {"image": "trem-ia", "cpus": 18, "minutes": 60}
        assert platform.opened == 1 and platform.tokens == 1
        assert await client.is_sleeping() is False

        reply = await client.chat({"messages": [{"role": "user", "content": "oi"}]})
        assert reply["choices"][0]["message"]["content"] == "oi"
        relayed = platform.requests[-1]
        assert relayed.url.path == f"/v1/services/{SESSION}/http/v1/chat/completions"
        assert relayed.headers["Authorization"] == "Bearer tok-1"

    async def test_a_running_session_is_reused(self, configured):
        platform = Platform(states=("running",))
        client = _with(platform)
        await client.wake()
        await client.wake()
        assert platform.opened == 1

    async def test_an_ended_session_is_replaced_on_the_next_wake(self, configured):
        platform = Platform(states=("running",))
        client = _with(platform)
        await client.wake()
        platform.states = ["ended", "running"]
        assert await client.is_sleeping() is True
        await client.wake()
        assert platform.opened == 2

    async def test_a_session_that_ends_while_starting_fails_the_wake(self, configured):
        platform = Platform(states=("queued", "ended"))
        with pytest.raises(LlmApiError) as exc:
            await _with(platform).wake()
        assert exc.value.status_code == 503

    async def test_a_session_too_slow_to_start_times_out(self, configured):
        configured.LLM_SERVICE_START_TIMEOUT = 0
        platform = Platform(states=("queued",))
        with pytest.raises(LlmApiError) as exc:
            await _with(platform).wake()
        assert exc.value.status_code == 504

    async def test_a_session_gone_between_check_and_chat_is_503_and_forgotten(self, configured):
        platform = Platform(states=("running",))
        client = _with(platform)
        await client.wake()
        platform.relay_status = 409
        with pytest.raises(LlmApiError) as exc:
            await client.chat({"messages": []})
        assert exc.value.status_code == 503
        assert module._session.id is None

    async def test_chat_without_a_session_is_503(self, configured):
        with pytest.raises(LlmApiError) as exc:
            await _with(Platform()).chat({"messages": []})
        assert exc.value.status_code == 503


class TestToken:
    async def test_a_refused_credential_is_a_bad_gateway(self, configured):
        def refuse(request):
            return httpx.Response(401, json={"error": "invalid_client"})

        with pytest.raises(LlmApiError) as exc:
            await _with(refuse).wake()
        assert exc.value.status_code == 502

    async def test_health_is_down_when_the_platform_is_unreachable(self, configured):
        def down(request):
            raise httpx.ConnectError("refused")

        assert await _with(down).health_check() is False
