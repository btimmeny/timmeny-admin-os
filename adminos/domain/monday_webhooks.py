"""Monday board webhooks become system:monday notices to Hamilton.

The webhook is unsigned, so its body is never believed: only the board id,
item id and event type are read from it, and everything Hamilton is told comes
from re-reading the item with Admin OS's own token. The body itself is kept
only as a hash.
"""

import hashlib
import json

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from adminos.adapters.monday import EXTERNAL_SYSTEM, MondayClient, MondayError, open_monday_client
from adminos.config import get_monday_token, get_todo_board_id
from adminos.db.engine import session_scope
from adminos.db.models import ExternalMapping, MondayWebhookReceipt
from adminos.domain import agent_clock
from adminos.domain.agent_clock import as_utc
from adminos.domain.agent_messages import submit_system_message
from adminos.domain.agent_routes import RouteTable
from adminos.logging import get_logger


MAX_BODY_BYTES = 64 * 1024
SELF_CAUSED_WINDOW = timedelta(minutes=10)
NOTICE_LIFETIME = timedelta(days=2)
EVENT_TYPE_LENGTH = 64
CREATED_TYPES = frozenset({"create_pulse", "create_item"})
DELETED_TYPES = frozenset({"delete_pulse", "item_deleted", "delete_item"})
ARCHIVED_TYPES = frozenset({"archive_pulse", "item_archived", "archive_item"})

ROUTED = "routed"
IGNORED = "ignored"
SELF_CAUSED = "self_caused"
DUPLICATE = "duplicate"
ITEM_MISSING = "item_missing"

ReaderOpener = Callable[[str], AbstractAsyncContextManager[MondayClient]]
open_reader: ReaderOpener = open_monday_client

logger = get_logger(__name__)


def read_challenge(body: bytes) -> dict[str, Any] | None:
    """Monday's registration handshake: echo `{"challenge": ...}` and nothing else."""
    if len(body) > MAX_BODY_BYTES:
        return None
    try:
        document = json.loads(body)
    except ValueError:
        return None
    if isinstance(document, dict) and set(document) == {"challenge"} and isinstance(document["challenge"], str):
        return {"challenge": document["challenge"]}
    return None


def read_identifiers(body: bytes) -> tuple[str | None, str | None, str | None]:
    """Board id, item id and event type; every other field is ignored."""
    if len(body) > MAX_BODY_BYTES:
        return None, None, None
    try:
        document = json.loads(body)
    except ValueError:
        return None, None, None
    event = document.get("event") if isinstance(document, dict) else None
    if not isinstance(event, dict):
        return None, None, None
    board_id = as_digits(event.get("boardId"))
    item_id = as_digits(event.get("pulseId") if event.get("pulseId") is not None else event.get("itemId"))
    event_type = event.get("type")
    if not isinstance(event_type, str) or not event_type.replace("_", "").isalnum():
        event_type = None
    return board_id, item_id, event_type[:EVENT_TYPE_LENGTH] if event_type else None


def as_digits(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        value = str(value)
    if isinstance(value, str) and value.isdigit() and len(value) <= 20:
        return value
    return None


async def receive(table: RouteTable, body: bytes, read_with: ReaderOpener = open_monday_client) -> str:
    digest = hashlib.sha256(body).hexdigest()
    board_id, item_id, event_type = read_identifiers(body)
    receipt = {"board_id": board_id, "item_id": item_id, "event_type": event_type, "body_sha256": digest}

    todo_board = get_todo_board_id()
    token = get_monday_token()
    if item_id is None or board_id is None or board_id != todo_board or not token:
        return record(receipt, IGNORED)

    now = agent_clock.utcnow()
    with session_scope() as session:
        if session.scalar(select(MondayWebhookReceipt.id).where(MondayWebhookReceipt.body_sha256 == digest)):
            return log(DUPLICATE, digest)
        mapping = session.scalar(
            select(ExternalMapping).where(
                ExternalMapping.external_system == EXTERNAL_SYSTEM,
                ExternalMapping.external_id == item_id,
            )
        )
        mapped = mapping is not None
        if mapped and as_utc(mapping.updated_at) >= now - SELF_CAUSED_WINDOW:
            return record(receipt, SELF_CAUSED)

    try:
        async with read_with(token) as reader:
            item = await reader.read_item(item_id)
    except MondayError:
        # Nothing recorded, so Monday's own retry of this webhook is not a duplicate.
        logger.warning("monday webhook re-read failed body_sha256=%s", digest[:12])
        raise

    if item is not None and item.board_id not in (None, todo_board):
        return record(receipt, IGNORED)
    if item is None and not mapped:
        return record(receipt, ITEM_MISSING)

    if item is None or event_type in DELETED_TYPES:
        change = "deleted"
    elif event_type in ARCHIVED_TYPES:
        change = "archived"
    elif event_type in CREATED_TYPES:
        change = "created"
    else:
        change = "status_changed"

    payload: dict[str, Any] = {
        "kind": "monday.item_changed",
        "board": "todo",
        "item_id": item_id,
        "change": change,
        "title": (item.name if item else "")[:255],
    }
    if item is not None and item.status:
        payload["status"] = item.status[:64]
    envelope = {
        "envelope_version": "1.0",
        "sender": "system:monday",
        "recipient": "hamilton",
        "message_type": "notice",
        "scope": "monday.todo",
        "data_classification": "household",
        "payload": payload,
        "expires_at": (now + NOTICE_LIFETIME).isoformat().replace("+00:00", "Z"),
        "dedupe_key": f"monday:webhook:{digest[:48]}",
    }
    try:
        with session_scope() as session:
            notice = submit_system_message(session, table, envelope, now)
            session.add(MondayWebhookReceipt(**receipt, outcome=ROUTED, request_id=notice.request_id))
    except IntegrityError:
        return log(DUPLICATE, digest)
    logger.info("monday webhook routed request_id=%s body_sha256=%s", notice.request_id, digest[:12])
    return ROUTED


def record(receipt: dict[str, Any], outcome: str) -> str:
    try:
        with session_scope() as session:
            session.add(MondayWebhookReceipt(**receipt, outcome=outcome))
    except IntegrityError:
        outcome = DUPLICATE
    return log(outcome, receipt["body_sha256"])


def log(outcome: str, digest: str) -> str:
    logger.info("monday webhook outcome=%s body_sha256=%s", outcome, digest[:12])
    return outcome
