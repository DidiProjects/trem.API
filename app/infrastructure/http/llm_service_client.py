"""
The model as a serverScripts service session (serverScripts.INFRA plan 5.10).

trem-api asks the serverScripts API for a session of the trem-ia service and talks to the model
only through that API's relay. The platform picks the option (a GPU one when a GPU is free, else
the one on cores). The session is not always open: one is opened when a request finds none, it
waits in the platform's queue and loads the model ("warming up" here), and the platform ends it
after its period or when idle. A session that ended is simply opened again on the next request.

On a full day the cores may only free up hours later: the wake waits as long as the session is
queued, and requests wait with it (the platform's expected start is kept for the answers).

Same surface as LlmClient (health_check, is_sleeping, wake, chat), so the routes, the queue and
the warmup do not change.
"""

import asyncio
import logging
import time
from datetime import datetime
from typing import Any

import httpx

from app.core.config import get_settings
from app.infrastructure.http.llm_client import LlmApiError, LlmClient, _upstream_message

logger = logging.getLogger(__name__)

OPEN_STATES = ("queued", "starting", "running")


class ServiceTokens:
    """Client-credentials tokens for the serverScripts API, kept until shortly before they expire."""

    def __init__(self) -> None:
        self._token: str | None = None
        self._until = 0.0
        self._lock = asyncio.Lock()

    async def get(self, http: httpx.AsyncClient) -> str:
        async with self._lock:
            if self._token and time.monotonic() < self._until:
                return self._token
            settings = get_settings()
            try:
                resp = await http.post(
                    settings.SCRIPTS_TOKEN_URL,
                    data={
                        "grant_type": "client_credentials",
                        "client_id": settings.SCRIPTS_CLIENT_ID,
                        "client_secret": settings.SCRIPTS_CLIENT_SECRET,
                    },
                )
            except httpx.RequestError:
                raise LlmApiError("LLM unavailable", status_code=503)
            if resp.status_code != 200:
                # A refused credential is a configuration problem, not the caller's.
                raise LlmApiError(f"LLM error (token {resp.status_code})", status_code=502)
            body = resp.json()
            self._token = body["access_token"]
            self._until = time.monotonic() + max(int(body.get("expires_in", 300)) - 60, 30)
            return self._token

    def forget(self) -> None:
        self._token = None


class ServiceSession:
    """The one session this process uses. In memory, like the queue: one uvicorn worker."""

    def __init__(self) -> None:
        self.id: str | None = None
        self.lock = asyncio.Lock()
        # While queued: when the platform expects the session to start.
        self.expected_start: datetime | None = None
        # Set by the platform's service.state_changed webhook: the wake checks at once instead of
        # at its next poll, which stays as the fallback for a webhook that never arrives.
        self.changed = asyncio.Event()


_tokens = ServiceTokens()
_session = ServiceSession()


class ServiceLlmClient:
    def __init__(self) -> None:
        settings = get_settings()
        if not (settings.SCRIPTS_TOKEN_URL and settings.SCRIPTS_CLIENT_ID and settings.SCRIPTS_CLIENT_SECRET):
            raise LlmApiError("serverScripts credentials are not configured", status_code=503)
        self._base_url = settings.SCRIPTS_SERVICES_URL.rstrip("/")
        self._timeout = httpx.Timeout(settings.LLM_TIMEOUT, connect=5.0)

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self._base_url, timeout=self._timeout)

    async def _call(self, http: httpx.AsyncClient, method: str, url: str, **kwargs) -> httpx.Response:
        token = await _tokens.get(http)
        try:
            resp = await http.request(method, url, headers={"Authorization": f"Bearer {token}"}, **kwargs)
        except httpx.ConnectTimeout:
            raise LlmApiError("LLM unavailable", status_code=503)
        except httpx.TimeoutException:
            raise LlmApiError("LLM timed out", status_code=504)
        except httpx.RequestError:
            raise LlmApiError("LLM unavailable", status_code=503)
        if resp.status_code == 401:
            _tokens.forget()
        return resp

    async def _state(self, http: httpx.AsyncClient) -> str | None:
        """The current session's state; None (and forgotten) when there is none or it ended."""
        if _session.id is None:
            return None
        resp = await self._call(http, "GET", f"/v1/services/{_session.id}")
        if resp.status_code == 404:
            _session.id = None
            return None
        if resp.status_code != 200:
            raise LlmApiError(f"LLM error ({resp.status_code})", status_code=502)
        body = resp.json()
        state = body.get("state")
        _session.expected_start = _when(body.get("expected_start")) if state == "queued" else None
        if state not in OPEN_STATES:
            _session.id = None
            return None
        return state

    async def health_check(self) -> bool:
        try:
            async with self._client() as http:
                await _tokens.get(http)
                await self._state(http)
            return True
        except LlmApiError:
            return False

    async def is_sleeping(self) -> bool:
        """No session running yet: never opens one (as /props never woke trem-llm)."""
        async with self._client() as http:
            return await self._state(http) != "running"

    async def wake(self) -> None:
        """Opens a session if there is none and waits until it answers."""
        settings = get_settings()
        async with self._client() as http:
            async with _session.lock:
                if await self._state(http) is None:
                    resp = await self._call(
                        http,
                        "POST",
                        "/v1/services",
                        json={"service": settings.LLM_SERVICE_NAME, "minutes": settings.LLM_SERVICE_MINUTES},
                    )
                    if resp.status_code != 201:
                        raise LlmApiError(f"LLM error (open {resp.status_code})", status_code=502)
                    _session.id = resp.json()["id"]
                    logger.info("llm service session opened")
            left_queue: float | None = None
            while True:
                state = await self._state(http)
                if state == "running":
                    return
                if state is None:
                    raise LlmApiError("LLM session ended before it was ready", status_code=503)
                if state != "queued":
                    left_queue = left_queue or time.monotonic()
                    if time.monotonic() - left_queue > settings.LLM_SERVICE_START_TIMEOUT:
                        raise LlmApiError("LLM did not start in time", status_code=504)
                try:
                    await asyncio.wait_for(_session.changed.wait(), settings.LLM_SERVICE_POLL_SECONDS)
                except TimeoutError:
                    pass
                _session.changed.clear()

    async def chat(self, body: dict) -> Any:
        session_id = _session.id
        if session_id is None:
            raise LlmApiError("LLM unavailable", status_code=503)
        async with self._client() as http:
            resp = await self._call(
                http, "POST", f"/v1/services/{session_id}/http/v1/chat/completions", json=body
            )
        if resp.status_code in (404, 409):
            # The session ended (idle, period) between the check and the call: the next request
            # opens a new one.
            _session.id = None
            raise LlmApiError("LLM unavailable", status_code=503)
        if resp.status_code == 400:
            raise LlmApiError(_upstream_message(resp), status_code=400)
        if resp.status_code != 200:
            raise LlmApiError(f"LLM error ({resp.status_code})", status_code=502)
        return resp.json()


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        return None


def state_changed(service_id: str, state: str) -> bool:
    """The platform says this process's session changed state; False for any other session.
    An ended session is forgotten at once, so the next request opens a new one."""
    if service_id != _session.id:
        return False
    if state not in OPEN_STATES:
        _session.id = None
        _session.expected_start = None
    _session.changed.set()
    return True


def expected_start() -> datetime | None:
    """When the platform expects the queued session to start; None when not waiting for it."""
    return _session.expected_start if _session.id else None


def llm_client() -> LlmClient | ServiceLlmClient:
    """The serverScripts session when configured, else trem-llm on the Docker network."""
    if get_settings().SCRIPTS_SERVICES_URL:
        return ServiceLlmClient()
    return LlmClient()
