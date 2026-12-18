"""system:monday: the one way an agent's request becomes a Monday write.

Hamilton sends system:monday a `monday.create_item` or `monday.update_item`
request (route R09, gated). This adapter carries it out with Admin OS's own
Monday token and the existing write protocol, then answers Hamilton with a
`monday.write_result` reply:

- create: ADR-0005 duplicate check (any candidate → `needs_human`, nothing
  written); ADR-0002 reserve a `pending` mapping before the call so a retry
  adopts rather than duplicates; ADR-0006 verify by reading the item back.
  The ADR-0006 classification-confidence gate is not applied (Q5 default).
- update: only items Admin OS created and verified; read back and verify.

Monday 5xx or network errors retry. Bad credentials fail the delivery.
"""

import uuid

from collections.abc import Callable
from contextlib import AbstractAsyncContextManager
from datetime import timedelta
from typing import Any

from sqlalchemy import select

from adminos.adapters.monday import (
    EXTERNAL_SYSTEM,
    ItemFilter,
    MondayAuthError,
    MondayError,
    MondayItem,
    MondayWriter,
    open_monday_writer,
)
from adminos.adapters.outbound import AdapterResult, DeliveryJob, DeliveryOutcome
from adminos.config import get_monday_token, get_todo_board_id
from adminos.db.engine import session_scope
from adminos.db.models import AgentEvent, AgentMessage, ExternalMapping
from adminos.domain import agent_clock
from adminos.domain.agent_messages import (
    ACCEPTED,
    DELIVERED,
    EVENT_MESSAGE_CAP,
    OPEN_STATES,
    move_message,
    submit_system_message,
)
from adminos.domain.agent_routes import load_route_table
from adminos.domain.duplicates import find_duplicates
from adminos.domain.tasks import EXTERNAL_KIND, VerificationFailed, verify_item
from adminos.domain.workflow import MappingState
from adminos.logging import get_logger


SYSTEM_MONDAY = "system:monday"
INTERNAL_TYPE = "agent_message"
BOARD_LIMIT = 1500
REPLY_LIFETIME = timedelta(days=2)

WriterOpener = Callable[[str], AbstractAsyncContextManager[MondayWriter]]

logger = get_logger(__name__)


class WriteResult:
    def __init__(
        self, outcome: str, verified: bool, item_id: str | None = None, reason: str | None = None
    ) -> None:
        self.outcome = outcome
        self.verified = verified
        self.item_id = item_id
        self.reason = reason

    def payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "kind": "monday.write_result",
            "outcome": self.outcome,
            "verified": self.verified,
        }
        if self.item_id:
            payload["item_id"] = self.item_id
        if self.reason:
            payload["reason"] = self.reason
        return payload


class MondayGraphqlAdapter:
    name = "monday_graphql"

    def __init__(self, open_writer: WriterOpener = open_monday_writer) -> None:
        self.open_writer = open_writer

    async def deliver(self, job: DeliveryJob) -> AdapterResult:
        token = get_monday_token()
        board_id = get_todo_board_id()
        if not token or not board_id:
            return AdapterResult(DeliveryOutcome.FAILED, error_code="not_configured")

        with session_scope() as session:
            message = session.get(AgentMessage, job.request_id)
            if message is None or message.state not in OPEN_STATES:
                return AdapterResult(DeliveryOutcome.FAILED, error_code="not_open")
            if session.get(AgentEvent, message.event_id).message_count >= EVENT_MESSAGE_CAP:
                return AdapterResult(DeliveryOutcome.FAILED, error_code="event_full")
            payload = dict(message.payload)

        try:
            async with self.open_writer(token) as writer:
                if payload["kind"] == "monday.create_item":
                    result = await self.create(writer, board_id, job.request_id, payload)
                elif payload["kind"] == "monday.update_item":
                    result = await self.update(writer, board_id, payload)
                else:
                    result = WriteResult("failed", False, reason="unsupported_request")
        except MondayAuthError:
            logger.error("monday write refused credentials request_id=%s", job.request_id)
            return AdapterResult(DeliveryOutcome.FAILED, error_code="monday_auth")
        except MondayError:
            logger.warning("monday write unavailable request_id=%s", job.request_id)
            return AdapterResult(DeliveryOutcome.RETRY, error_code="monday_unavailable")

        self.answer(job.request_id, result)
        logger.info(
            "monday write answered request_id=%s outcome=%s verified=%s",
            job.request_id,
            result.outcome,
            result.verified,
        )
        return AdapterResult(DeliveryOutcome.DELIVERED)

    async def create(
        self, writer: MondayWriter, board_id: str, request_id: str, payload: dict[str, Any]
    ) -> WriteResult:
        title = payload["title"].strip()
        status = payload.get("status")
        due_date = payload.get("due_date")

        with session_scope() as session:
            mapping = find_reservation(session, request_id)
            admin_os_id = mapping.admin_os_id if mapping else None

        adopted: MondayItem | None = None
        if admin_os_id:
            # ADR-0002 recover: a previous attempt may have created it already.
            adopted = await writer.find_by_admin_os_id(board_id, admin_os_id)

        if adopted is None:
            if admin_os_id is None:
                items = await writer.list_items(board_id, ItemFilter.ALL, None, BOARD_LIMIT)
                if find_duplicates(title, items).matches:
                    return WriteResult("needs_human", False, reason="duplicate_candidates")
                with session_scope() as session:
                    admin_os_id = reserve(session, request_id, board_id)
            item_id = await writer.create_item(
                board_id, title, admin_os_id, action_date=due_date, status=status
            )
        else:
            item_id = adopted.item_id

        item = await writer.read_item(item_id)
        try:
            verify_item(item, board_id, title, admin_os_id)
            verify_columns(item, status, due_date)
        except VerificationFailed:
            with session_scope() as session:
                mark_mapping(session, request_id, MappingState.FAILED, item_id)
            return WriteResult("failed", False, item_id=item_id, reason="verification_failed")

        with session_scope() as session:
            mark_mapping(session, request_id, MappingState.VERIFIED, item_id)
        return WriteResult("done", True, item_id=item_id)

    async def update(self, writer: MondayWriter, board_id: str, payload: dict[str, Any]) -> WriteResult:
        item_id = payload["item_id"]
        status = payload.get("status")
        due_date = payload.get("due_date")
        with session_scope() as session:
            mapping = session.scalar(
                select(ExternalMapping).where(
                    ExternalMapping.external_system == EXTERNAL_SYSTEM,
                    ExternalMapping.external_kind == EXTERNAL_KIND,
                    ExternalMapping.external_id == item_id,
                    ExternalMapping.state == MappingState.VERIFIED,
                )
            )
            if mapping is None or mapping.board_id not in (None, board_id):
                return WriteResult("failed", False, item_id=item_id, reason="unmapped_item")
            admin_os_id = mapping.admin_os_id

        await writer.update_item(board_id, item_id, status=status, action_date=due_date)
        item = await writer.read_item(item_id)
        try:
            if item is None or item.board_id not in (None, board_id) or item.admin_os_id != admin_os_id:
                raise VerificationFailed("the item read back is not the mapped one")
            verify_columns(item, status, due_date)
        except VerificationFailed:
            return WriteResult("failed", False, item_id=item_id, reason="verification_failed")

        with session_scope() as session:
            touched = session.scalar(
                select(ExternalMapping).where(ExternalMapping.admin_os_id == admin_os_id)
            )
            touched.updated_at = agent_clock.utcnow()
        return WriteResult("done", True, item_id=item_id)

    def answer(self, request_id: str, result: WriteResult) -> None:
        """system:monday picks the request up and replies to Hamilton, in one transaction."""
        table = load_route_table()
        now = agent_clock.utcnow()
        with session_scope() as session:
            request = session.get(AgentMessage, request_id)
            if request.state == ACCEPTED:
                move_message(session, request, DELIVERED, SYSTEM_MONDAY, now, reason="picked up by adapter")
            session.flush()
            envelope = {
                "envelope_version": "1.0",
                "sender": SYSTEM_MONDAY,
                "recipient": request.sender,
                "message_type": "reply",
                "reply_ref": request_id,
                "event_id": request.event_id,
                "scope": request.scope,
                "data_classification": request.data_classification,
                "payload": result.payload(),
                "expires_at": (now + REPLY_LIFETIME).isoformat().replace("+00:00", "Z"),
                "dedupe_key": f"system:monday:result:{request_id.removeprefix('req_')}",
            }
            submit_system_message(session, table, envelope, now)


def find_reservation(session, request_id: str) -> ExternalMapping | None:
    return session.scalar(
        select(ExternalMapping).where(
            ExternalMapping.internal_type == INTERNAL_TYPE,
            ExternalMapping.internal_id == request_id,
            ExternalMapping.external_system == EXTERNAL_SYSTEM,
            ExternalMapping.external_kind == EXTERNAL_KIND,
        )
    )


def reserve(session, request_id: str, board_id: str) -> str:
    """Committed before Monday is called, so a retry can find what it made."""
    admin_os_id = str(uuid.uuid4())
    session.add(
        ExternalMapping(
            internal_type=INTERNAL_TYPE,
            internal_id=request_id,
            external_system=EXTERNAL_SYSTEM,
            external_kind=EXTERNAL_KIND,
            board_id=board_id,
            state=MappingState.PENDING,
            admin_os_id=admin_os_id,
        )
    )
    return admin_os_id


def mark_mapping(session, request_id: str, state: str, item_id: str) -> None:
    mapping = find_reservation(session, request_id)
    mapping.state = state
    mapping.external_id = item_id
    mapping.updated_at = agent_clock.utcnow()


def verify_columns(item: MondayItem | None, status: str | None, due_date: str | None) -> None:
    if item is None:
        raise VerificationFailed("Monday returned no item to verify.")
    if status and (item.status or "").casefold() != status.casefold():
        raise VerificationFailed("status did not land")
    if due_date and item.action_date != due_date:
        raise VerificationFailed("due date did not land")
