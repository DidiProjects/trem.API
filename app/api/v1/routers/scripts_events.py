"""Webhooks from the serverScripts API (its API.md section 5): service.state_changed for the LLM's
service session. Signed with the client's callback secret: X-Signature: sha256=<HMAC-SHA256 of the
raw body>. The polling in llm_service_client stays as the fallback: the platform retries a
delivery for hours but then gives up."""
import hashlib
import hmac
import json
import logging
from collections import OrderedDict
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Header, HTTPException, Request, status

from app.core.config import get_settings
from app.infrastructure.http import llm_service_client

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/internal/serverscripts", include_in_schema=False)

# The body's "at" is when the platform sent it (each retry signs a new one), so anything older
# is a replay; the window covers clock drift between the VM and this server.
MAX_AGE = timedelta(minutes=5)
_seen: OrderedDict[int, None] = OrderedDict()
SEEN_MAX = 1000


def _check(body: bytes, signature: str | None) -> None:
    secret = get_settings().SCRIPTS_CALLBACK_SECRET
    if not secret:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Assinatura inválida")


def _fresh(at: object) -> bool:
    try:
        sent = datetime.fromisoformat(at) if isinstance(at, str) else None
    except ValueError:
        return False
    return sent is not None and sent.tzinfo is not None and abs(datetime.now(UTC) - sent) <= MAX_AGE


@router.post("/events")
async def platform_event(request: Request, x_signature: str | None = Header(None)):
    body = await request.body()
    _check(body, x_signature)
    try:
        event = json.loads(body)
        delivery, kind, data = event["id"], event["event"], event["data"]
    except (ValueError, KeyError, TypeError):
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="Evento inválido")
    if not _fresh(event.get("at")):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Evento expirado")
    if delivery in _seen:
        return {"handled": False}
    _seen[delivery] = None
    while len(_seen) > SEEN_MAX:
        _seen.popitem(last=False)
    handled = False
    # Other events (batch.finished, reservation.started) are not used by trem: accepted, so the
    # platform does not retry them.
    if kind == "service.state_changed" and isinstance(data, dict):
        handled = llm_service_client.state_changed(str(data.get("service_id")), str(data.get("state")))
        logger.info("llm service session event", extra={"state": data.get("state"), "ours": handled})
    return {"handled": handled}
