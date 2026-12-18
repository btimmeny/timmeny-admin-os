"""/agent/v1: the shared agent hub. Off unless AGENT_HUB_ENABLED is true."""

import hmac
import json

from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from adminos.api.agent_security import authenticate
from adminos.config import get_agent_dispatch_key, get_database_url, is_agent_hub_enabled
from adminos.db.engine import session_scope
from adminos.domain import agent_clock
from adminos.domain.agent_dispatch import deliver_inline, sweep
from adminos.domain.agent_messages import (
    Gone,
    NotFound,
    Refusal,
    fetch_message,
    list_inbox,
    read_event,
    record_denial,
    submit_message,
    sync_principals,
)
from adminos.domain.agent_routes import RouteConfigError, RouteTable, load_route_table
from adminos.logging import get_logger


DEFAULT_INBOX_LIMIT = 25
MAX_INBOX_LIMIT = 100

router = APIRouter(prefix="/agent/v1", tags=["agents"])
logger = get_logger(__name__)


MAX_BODY_BYTES = 64 * 1024


async def read_body(request: Request, limit: int = MAX_BODY_BYTES) -> bytes | None:
    """The request body, or None once it passes the limit; never buffers more than that."""
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        return None
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > limit:
            return None
    return bytes(body)


def error_response(status: int, code: str, message: str, request_id: str | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": message, "request_id": request_id}},
    )


def hub_disabled() -> JSONResponse:
    return error_response(503, "hub_disabled", "the agent hub is not enabled")


def open_hub() -> RouteTable | None:
    """Check 1: the hub is enabled, the database is configured, and the route file is valid."""
    if not is_agent_hub_enabled() or not get_database_url():
        return None
    try:
        return load_route_table()
    except RouteConfigError:
        logger.exception("agent route file is invalid; the hub refuses everything")
        return None


def read_claims(body: bytes) -> Any:
    try:
        return json.loads(body)
    except ValueError:
        return None


@router.post("/messages")
async def post_message(
    request: Request, authorization: str | None = Header(default=None)
) -> JSONResponse:
    table = open_hub()
    if table is None:
        logger.info("agent message refused code=hub_disabled")
        return hub_disabled()

    body = await read_body(request)
    if body is None:
        logger.info("agent message refused code=payload_too_large")
        return error_response(413, "payload_too_large", "the request body is over 64 KiB")
    principal: str | None = None
    receipt = None
    for attempt in range(2):
        try:
            with session_scope() as session:
                now = agent_clock.utcnow()
                sync_principals(session, table)
                principal = None
                caller = authenticate(session, authorization, now)
                principal = caller.agent_id
                if caller.read_only:
                    raise Refusal(403, "token_read_only", "a read-only token cannot submit messages")
                receipt = submit_message(session, table, principal, body, now)
            break
        except Refusal as refusal:
            if refusal.record:
                with session_scope() as session:
                    record_denial(session, refusal, principal, read_claims(body))
            logger.info(
                "agent message refused principal=%s code=%s", principal, refusal.code
            )
            return error_response(refusal.status, refusal.code, refusal.message)
        except IntegrityError:
            # A concurrent submission with the same dedupe_key won the insert;
            # the second pass finds it and answers as a replay or a conflict.
            if attempt:
                raise

    if not receipt.duplicate:
        await deliver_inline(table, receipt.request_id)
    return JSONResponse(status_code=200 if receipt.duplicate else 202, content=receipt.to_json())


def authenticated_read(authorization: str | None, read) -> JSONResponse:
    table = open_hub()
    if table is None:
        return hub_disabled()
    try:
        with session_scope() as session:
            now = agent_clock.utcnow()
            sync_principals(session, table)
            principal = authenticate(session, authorization, now).agent_id
            return JSONResponse(content=read(session, principal, now))
    except Refusal as refusal:
        return error_response(refusal.status, refusal.code, refusal.message)
    except NotFound:
        return error_response(404, "not_found", "not found")
    except Gone as gone:
        return error_response(410, "expired", "the message has expired", str(gone))


@router.get("/inbox")
def get_inbox(
    limit: int = Query(default=DEFAULT_INBOX_LIMIT, ge=1, le=MAX_INBOX_LIMIT),
    include_copies: bool = Query(default=True),
    authorization: str | None = Header(default=None),
) -> JSONResponse:
    return authenticated_read(
        authorization,
        lambda session, principal, now: list_inbox(session, principal, now, limit, include_copies),
    )


@router.get("/messages/{request_id}")
def get_message(request_id: str, authorization: str | None = Header(default=None)) -> JSONResponse:
    return authenticated_read(
        authorization,
        lambda session, principal, now: fetch_message(session, principal, request_id, now),
    )


@router.get("/events/{event_id}")
def get_event(event_id: str, authorization: str | None = Header(default=None)) -> JSONResponse:
    return authenticated_read(
        authorization,
        lambda session, principal, now: read_event(session, principal, event_id, now),
    )


@router.post("/dispatch")
async def post_dispatch(
    x_dispatch_key: str | None = Header(default=None, alias="X-Dispatch-Key"),
) -> JSONResponse:
    table = open_hub()
    expected = get_agent_dispatch_key()
    if table is None or expected is None:
        return hub_disabled()
    if not x_dispatch_key or not hmac.compare_digest(
        x_dispatch_key.encode("utf-8"), expected.encode("utf-8")
    ):
        return error_response(401, "invalid_dispatch_key", "a valid X-Dispatch-Key is required")
    counts = await sweep(table)
    return JSONResponse(content=counts.to_json())


def check_hub_on_startup() -> None:
    """When the hub is enabled, a broken route file stops the app from starting."""
    if not is_agent_hub_enabled():
        return
    table = load_route_table()
    if not get_database_url():
        return
    try:
        with session_scope() as session:
            sync_principals(session, table)
    except Exception:
        logger.exception("could not sync agent principals at startup; will retry per request")
