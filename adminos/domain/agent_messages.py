"""The agent hub's submission pipeline, state transitions and read views.

Every check fails closed and the order is part of the contract (feature 01
architecture §4). A refused submission writes nothing but one denial row,
which the API layer records in its own transaction.
"""

import json

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from adminos.config import get_agent_pickup_window_minutes
from adminos.db.models import (
    AgentDelivery,
    AgentDenial,
    AgentEvent,
    AgentMessage,
    AgentMessageTransition,
    AgentPrincipal,
)
from adminos.domain import agent_clock
from adminos.domain.agent_clock import as_utc
from adminos.domain.agent_envelope import (
    Envelope,
    EnvelopeInvalid,
    canonical_sha256,
    parse_envelope,
)
from adminos.domain.agent_routes import RouteTable
from adminos.logging import get_logger


ENVELOPE_VERSION = "1.0"
MAX_EXPIRY = timedelta(days=7)
MAX_HOP_COUNT = 6
EVENT_MESSAGE_CAP = 24
RATE_LIMIT_PER_MINUTE = 30
RATE_LIMIT_PER_DAY = 500

ACCEPTED = "accepted"
DELIVERED = "delivered"
ACKNOWLEDGED = "acknowledged"
REPLIED = "replied"
REJECTED = "rejected"
CANCELLED = "cancelled"
EXPIRED = "expired"
OPEN_STATES = frozenset({ACCEPTED, DELIVERED, ACKNOWLEDGED})
REPLYABLE_TYPES = frozenset({"request", "handoff"})

EVENT_OPEN = "open"
EVENT_RESOLVED = "resolved"
EVENT_EXPIRED = "expired"
EVENT_CANCELLED = "cancelled"

PRIMARY = "primary"
ORCHESTRATOR_COPY = "orchestrator_copy"
DELIVERY_PENDING = "pending"
DELIVERY_NOTIFIED = "notified"
DELIVERY_FETCHED = "fetched"
DELIVERY_FAILED = "failed"
DELIVERY_DEAD = "dead"
HUB_ACTOR = "hub"

logger = get_logger(__name__)


class Refusal(Exception):
    """A request the hub will not carry out. `record` is False for 503/429 refusals."""

    def __init__(self, status: int, code: str, message: str, record: bool = True) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.record = record


@dataclass(frozen=True)
class Receipt:
    request_id: str
    event_id: str
    state: str
    hop_count: int
    orchestrator: str | None
    duplicate: bool

    def to_json(self) -> dict[str, Any]:
        return {
            "request_id": self.request_id,
            "event_id": self.event_id,
            "state": self.state,
            "hop_count": self.hop_count,
            "orchestrator": self.orchestrator,
            "duplicate": self.duplicate,
        }


def sync_principals(session: Session, table: RouteTable) -> None:
    """Upsert principals from the route file. Never deletes and never re-enables."""
    existing = {row.agent_id: row for row in session.scalars(select(AgentPrincipal))}
    for agent_id, principal in table.principals.items():
        row = existing.get(agent_id)
        if row is None:
            session.add(
                AgentPrincipal(
                    agent_id=agent_id,
                    kind=principal.kind,
                    display_name=agent_id,
                    enabled=True,
                    created_at=agent_clock.utcnow(),
                )
            )
        elif row.kind != principal.kind:
            row.kind = principal.kind
    session.flush()


def submit_system_message(
    session: Session, table: RouteTable, envelope: dict[str, Any], now: datetime
) -> Receipt:
    """A system principal (system:monday) speaking. It holds no token, so the
    hub submits for it, through the same pipeline and route table as any agent."""
    sender = envelope["sender"]
    principal = table.principals.get(sender)
    if principal is None or principal.kind != "system":
        raise ValueError(f"{sender} is not a system principal")
    body = json.dumps(envelope, separators=(",", ":")).encode("utf-8")
    return submit_message(session, table, sender, body, now)


def check_rate(session: Session, agent_id: str, now: datetime) -> None:
    for window, limit in ((timedelta(minutes=1), RATE_LIMIT_PER_MINUTE), (timedelta(days=1), RATE_LIMIT_PER_DAY)):
        count = session.scalar(
            select(func.count())
            .select_from(AgentMessage)
            .where(AgentMessage.sender == agent_id, AgentMessage.created_at > now - window)
        )
        if count >= limit:
            raise Refusal(429, "rate_limited", f"{agent_id} is over its rate limit", record=False)


def submit_message(
    session: Session, table: RouteTable, agent_id: str, body: bytes, now: datetime
) -> Receipt:
    """Checks 5 to 23, then writes the message, its deliveries and transitions."""
    check_rate(session, agent_id, now)

    try:
        envelope = parse_envelope(body)
    except EnvelopeInvalid as exc:
        raise Refusal(422, "schema_invalid", str(exc)) from None

    if envelope.sender != agent_id:
        raise Refusal(403, "sender_mismatch", f"token belongs to {agent_id}, not {envelope.sender}")

    refused = table.authorize(
        envelope.sender,
        envelope.recipient,
        envelope.message_type,
        envelope.scope,
        envelope.data_classification,
    )
    if refused is not None:
        raise Refusal(refused.status, refused.code, refused.message)

    payload = envelope.payload_document()
    payload_sha256 = canonical_sha256(payload)
    existing = session.scalar(
        select(AgentMessage).where(
            AgentMessage.sender == envelope.sender,
            AgentMessage.dedupe_key == envelope.dedupe_key,
        )
    )
    if existing is not None:
        if existing.payload_sha256 != payload_sha256:
            raise Refusal(409, "dedupe_conflict", "dedupe_key was used for a different payload")
        return receipt_for(session, existing, duplicate=True)

    check_time_window(envelope, now)

    parent: AgentMessage | None = None
    parent_next_state: str | None = None
    event: AgentEvent | None = None
    if envelope.reply_ref is not None:
        parent, event, parent_next_state = check_parent(session, envelope, now)
        hop_count = parent.hop_count + 1
    else:
        event = check_named_event(session, envelope)
        hop_count = 0

    if hop_count > MAX_HOP_COUNT:
        raise Refusal(422, "hop_limit_exceeded", f"hop_count would be {hop_count}")
    if envelope.hop_count is not None and envelope.hop_count != hop_count:
        raise Refusal(422, "hop_count_mismatch", f"hop_count is {hop_count}")
    if event is not None and event.message_count >= EVENT_MESSAGE_CAP:
        raise Refusal(429, "event_message_cap", "the event has reached its message cap", record=False)

    if event is None:
        event = AgentEvent(
            event_id=agent_clock.new_event_id(),
            scope=envelope.scope,
            orchestrator_agent_id=table.orchestrator_for(envelope.scope),
            opened_by=envelope.sender,
            status=EVENT_OPEN,
            message_count=0,
            opened_at=now,
        )
        session.add(event)
        session.flush()

    message = AgentMessage(
        request_id=agent_clock.new_request_id(),
        event_id=event.event_id,
        reply_ref=envelope.reply_ref,
        sender=envelope.sender,
        recipient=envelope.recipient,
        message_type=envelope.message_type,
        scope=envelope.scope,
        data_classification=envelope.data_classification,
        payload=payload,
        payload_sha256=payload_sha256,
        dedupe_key=envelope.dedupe_key,
        hop_count=hop_count,
        deadline=as_utc(envelope.deadline) if envelope.deadline else None,
        expires_at=as_utc(envelope.expires_at),
        state=ACCEPTED,
        created_at=now,
        updated_at=now,
    )
    session.add(message)
    session.flush()
    record_transition(session, message, None, ACCEPTED, envelope.sender, now)

    session.add(build_primary_delivery(table, message, now))
    orchestrator = event.orchestrator_agent_id
    if orchestrator is not None and orchestrator not in (message.sender, message.recipient):
        session.add(build_delivery(message, orchestrator, ORCHESTRATOR_COPY, "pull", now))

    event.message_count += 1
    if parent is not None and parent_next_state is not None:
        move_message(session, parent, parent_next_state, envelope.sender, now, cause=message.request_id)
    session.flush()
    refresh_event_status(session, event, now)
    session.flush()

    logger.info(
        "agent message accepted request_id=%s event_id=%s principal=%s",
        message.request_id,
        event.event_id,
        agent_id,
    )
    return Receipt(
        request_id=message.request_id,
        event_id=event.event_id,
        state=message.state,
        hop_count=message.hop_count,
        orchestrator=orchestrator,
        duplicate=False,
    )


def check_time_window(envelope: Envelope, now: datetime) -> None:
    expires_at = as_utc(envelope.expires_at)
    if expires_at <= now:
        raise Refusal(422, "expired_on_arrival", "expires_at has already passed")
    if expires_at > now + MAX_EXPIRY:
        raise Refusal(422, "expiry_too_far", "expires_at is more than 7 days away")
    if envelope.deadline is not None and as_utc(envelope.deadline) > expires_at:
        raise Refusal(422, "deadline_after_expiry", "deadline is after expires_at")


def check_parent(
    session: Session, envelope: Envelope, now: datetime
) -> tuple[AgentMessage, AgentEvent, str]:
    """Checks 16 to 21 for reply, ack and cancel."""
    parent = session.get(AgentMessage, envelope.reply_ref, with_for_update=True)
    if parent is None or not can_see(session, envelope.sender, parent):
        raise Refusal(404, "reply_ref_not_found", "reply_ref was not found")
    if parent.message_type not in REPLYABLE_TYPES:
        raise Refusal(422, "reply_to_non_replyable", f"a {parent.message_type} cannot be answered")

    event = session.get(AgentEvent, parent.event_id)
    if envelope.message_type == "cancel":
        if envelope.sender not in (parent.sender, event.orchestrator_agent_id):
            raise Refusal(403, "not_party_to_parent", "only the sender or orchestrator may cancel")
        if envelope.recipient != parent.recipient:
            raise Refusal(422, "recipient_mismatch", "a cancel goes to the parent's recipient")
    else:
        if envelope.sender != parent.recipient:
            raise Refusal(403, "not_party_to_parent", "only the parent's recipient may answer it")
        if envelope.recipient != parent.sender:
            raise Refusal(422, "recipient_mismatch", "an answer goes to the parent's sender")

    if envelope.event_id is not None and envelope.event_id != parent.event_id:
        raise Refusal(422, "event_mismatch", "event_id does not match the parent's event")
    if envelope.scope != parent.scope:
        raise Refusal(422, "event_mismatch", "an answer keeps the parent's scope")
    if event.status != EVENT_OPEN:
        raise Refusal(409, "event_closed", f"the event is {event.status}")

    if parent.state == EXPIRED or as_utc(parent.expires_at) <= now:
        raise Refusal(410, "parent_expired", "the parent has expired")

    next_state = next_parent_state(envelope, parent.state)
    if next_state is None:
        raise Refusal(
            409,
            "invalid_state_transition",
            f"{envelope.message_type} is not allowed while the parent is {parent.state}",
        )
    return parent, event, next_state


def next_parent_state(envelope: Envelope, parent_state: str) -> str | None:
    if envelope.message_type == "ack":
        if parent_state != DELIVERED:
            return None
        return REJECTED if envelope.payload.status == "rejected" else ACKNOWLEDGED
    if envelope.message_type == "reply":
        return REPLIED if parent_state in (DELIVERED, ACKNOWLEDGED) else None
    if envelope.message_type == "cancel":
        return CANCELLED if parent_state in OPEN_STATES else None
    return None


def check_named_event(session: Session, envelope: Envelope) -> AgentEvent | None:
    if envelope.event_id is None:
        return None
    event = session.get(AgentEvent, envelope.event_id)
    if (
        event is None
        or event.scope != envelope.scope
        or not is_participant(session, envelope.sender, event)
    ):
        raise Refusal(422, "event_mismatch", "event_id does not name an event you are in")
    if event.status != EVENT_OPEN:
        raise Refusal(409, "event_closed", f"the event is {event.status}")
    return event


def build_primary_delivery(table: RouteTable, message: AgentMessage, now: datetime) -> AgentDelivery:
    adapter = table.principals[message.recipient].adapter
    delivery = build_delivery(message, message.recipient, PRIMARY, adapter, now)
    pickup_due = now + timedelta(minutes=get_agent_pickup_window_minutes())
    for limit in (message.deadline, message.expires_at):
        if limit is not None:
            pickup_due = min(pickup_due, as_utc(limit))
    delivery.pickup_due_at = pickup_due
    return delivery


def build_delivery(
    message: AgentMessage, agent_id: str, role: str, adapter: str, now: datetime
) -> AgentDelivery:
    return AgentDelivery(
        request_id=message.request_id,
        agent_id=agent_id,
        role=role,
        adapter=adapter,
        state=DELIVERY_PENDING,
        attempts=0,
        next_attempt_at=now,
        created_at=now,
        updated_at=now,
    )


def record_transition(
    session: Session,
    message: AgentMessage,
    from_state: str | None,
    to_state: str,
    actor: str,
    now: datetime,
    cause: str | None = None,
    reason: str | None = None,
) -> None:
    session.add(
        AgentMessageTransition(
            request_id=message.request_id,
            from_state=from_state,
            to_state=to_state,
            actor=actor,
            cause_request_id=cause,
            reason=reason,
            at=now,
        )
    )


def move_message(
    session: Session,
    message: AgentMessage,
    to_state: str,
    actor: str,
    now: datetime,
    cause: str | None = None,
    reason: str | None = None,
) -> None:
    from_state = message.state
    message.state = to_state
    message.updated_at = now
    record_transition(session, message, from_state, to_state, actor, now, cause, reason)


def settled_by_ack(message: AgentMessage) -> bool:
    """An acknowledged request or handoff that asked for no reply is finished."""
    return (
        message.state == ACKNOWLEDGED
        and message.message_type in REPLYABLE_TYPES
        and (message.payload or {}).get("response_required", True) is False
    )


def holds_event_open(message: AgentMessage) -> bool:
    if message.message_type in REPLYABLE_TYPES and not settled_by_ack(message):
        return message.state in OPEN_STATES
    return False


def settled_at(message: AgentMessage) -> datetime:
    """When the message stopped being outstanding; an expiry counts from expires_at, not the sweep."""
    return as_utc(message.expires_at if message.state == EXPIRED else message.updated_at)


def refresh_event_status(session: Session, event: AgentEvent, now: datetime) -> None:
    """Close the event once nothing in it is waiting for an answer."""
    if event.status != EVENT_OPEN:
        return
    messages = list(
        session.scalars(
            select(AgentMessage)
            .where(AgentMessage.event_id == event.event_id)
            .order_by(AgentMessage.created_at, AgentMessage.request_id)
        )
    )
    if not messages:
        return
    if messages[0].state == CANCELLED:
        close_event(event, EVENT_CANCELLED, now)
        return
    if any(holds_event_open(message) for message in messages):
        return
    if any(message.message_type == "reply" for message in messages):
        close_event(event, EVENT_RESOLVED, now)
        return
    if any(message.state == ACCEPTED and message.message_type == "notice" for message in messages):
        return
    settled = [
        message
        for message in messages
        if message.message_type in REPLYABLE_TYPES
        and (message.state in (REJECTED, EXPIRED) or settled_by_ack(message))
    ]
    if settled:
        # With no reply, the event ends the way its last outstanding piece of work did.
        last = max(settled, key=lambda message: (settled_at(message), message.state == EXPIRED))
        close_event(event, EVENT_EXPIRED if last.state == EXPIRED else EVENT_RESOLVED, now)
        return
    if any(message.state == ACCEPTED for message in messages):
        return
    if any(message.state == EXPIRED for message in messages):
        close_event(event, EVENT_EXPIRED, now)
        return
    close_event(event, EVENT_RESOLVED, now)


def close_event(event: AgentEvent, status: str, now: datetime) -> None:
    event.status = status
    event.closed_at = now
    logger.info("agent event closed event_id=%s status=%s", event.event_id, status)


def is_participant(session: Session, agent_id: str, event: AgentEvent) -> bool:
    if event.orchestrator_agent_id == agent_id:
        return True
    found = session.scalar(
        select(AgentMessage.request_id)
        .where(
            AgentMessage.event_id == event.event_id,
            or_(AgentMessage.sender == agent_id, AgentMessage.recipient == agent_id),
        )
        .limit(1)
    )
    return found is not None


def can_see(session: Session, agent_id: str, message: AgentMessage) -> bool:
    if agent_id in (message.sender, message.recipient):
        return True
    event = session.get(AgentEvent, message.event_id)
    return event is not None and event.orchestrator_agent_id == agent_id


def receipt_for(session: Session, message: AgentMessage, duplicate: bool) -> Receipt:
    event = session.get(AgentEvent, message.event_id)
    return Receipt(
        request_id=message.request_id,
        event_id=message.event_id,
        state=message.state,
        hop_count=message.hop_count,
        orchestrator=event.orchestrator_agent_id if event else None,
        duplicate=duplicate,
    )


def record_denial(session: Session, refusal: Refusal, principal: str | None, raw: Any) -> None:
    fields = raw if isinstance(raw, dict) else {}

    def text(name: str, limit: int) -> str | None:
        value = fields.get(name)
        return value[:limit] if isinstance(value, str) else None

    session.add(
        AgentDenial(
            principal=principal,
            claimed_sender=text("sender", 64),
            recipient=text("recipient", 64),
            message_type=text("message_type", 16),
            reason_code=refusal.code,
            http_status=refusal.status,
            dedupe_key=text("dedupe_key", 128),
            reply_ref=text("reply_ref", 64),
            at=agent_clock.utcnow(),
        )
    )


class NotFound(Exception):
    pass


class Gone(Exception):
    pass


def fetch_message(session: Session, agent_id: str, request_id: str, now: datetime) -> dict[str, Any]:
    """The full envelope. The recipient's first fetch is what delivers the message."""
    message = session.get(AgentMessage, request_id, with_for_update=True)
    if message is None or not can_see(session, agent_id, message):
        raise NotFound(request_id)
    if message.state == EXPIRED or as_utc(message.expires_at) <= now:
        raise Gone(request_id)

    role = None
    deliveries = session.scalars(
        select(AgentDelivery).where(
            AgentDelivery.request_id == request_id, AgentDelivery.agent_id == agent_id
        )
    )
    for delivery in deliveries:
        role = delivery.role
        if delivery.state != DELIVERY_FETCHED:
            delivery.state = DELIVERY_FETCHED
            delivery.fetched_at = now
            delivery.updated_at = now
        if delivery.role == PRIMARY and message.state == ACCEPTED:
            move_message(session, message, DELIVERED, agent_id, now, reason="fetched by recipient")
            session.flush()
            refresh_event_status(session, session.get(AgentEvent, message.event_id), now)

    view = message_view(session, message, now, include_body=True)
    view["delivery_role"] = role
    return view


def message_view(
    session: Session, message: AgentMessage, now: datetime, include_body: bool
) -> dict[str, Any]:
    payload = dict(message.payload or {})
    if not include_body:
        payload.pop("body", None)
    event = session.get(AgentEvent, message.event_id)
    deadline = as_utc(message.deadline) if message.deadline else None
    return {
        "envelope_version": ENVELOPE_VERSION,
        "request_id": message.request_id,
        "event_id": message.event_id,
        "reply_ref": message.reply_ref,
        "sender": message.sender,
        "recipient": message.recipient,
        "message_type": message.message_type,
        "scope": message.scope,
        "data_classification": message.data_classification,
        "payload": payload,
        "deadline": iso(deadline),
        "expires_at": iso(as_utc(message.expires_at)),
        "dedupe_key": message.dedupe_key,
        "hop_count": message.hop_count,
        "orchestrator": event.orchestrator_agent_id if event else None,
        "state": message.state,
        "created_at": iso(as_utc(message.created_at)),
        "overdue": bool(deadline and now > deadline and holds_event_open(message)),
    }


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat().replace("+00:00", "Z")


def list_inbox(
    session: Session, agent_id: str, now: datetime, limit: int, include_copies: bool
) -> dict[str, Any]:
    """Everything waiting for the caller, oldest first, without payload bodies.

    Deliveries whose doorbell failed are listed too, so polling (Q3) still finds
    a message when email is off or the recipient's address is not configured.
    """
    query = (
        select(AgentDelivery, AgentMessage)
        .join(AgentMessage, AgentMessage.request_id == AgentDelivery.request_id)
        .where(
            AgentDelivery.agent_id == agent_id,
            AgentDelivery.state != DELIVERY_FETCHED,
            AgentMessage.state.in_(OPEN_STATES),
            AgentMessage.expires_at > now,
        )
        .order_by(AgentMessage.created_at, AgentMessage.request_id)
        .limit(limit)
    )
    if not include_copies:
        query = query.where(AgentDelivery.role == PRIMARY)
    items = []
    for delivery, message in session.execute(query):
        view = message_view(session, message, now, include_body=False)
        view["delivery_role"] = delivery.role
        view["delivery_state"] = delivery.state
        items.append(view)
    return {"items": items, "delivery_alerts": delivery_alerts(session, agent_id)}


def delivery_alerts(session: Session, agent_id: str) -> list[dict[str, Any]]:
    """Messages the caller sent or orchestrates whose recipient has not picked them up.

    This is how a silent miss surfaces: the doorbell may have "worked" while the
    recipient never fetched, or the delivery may have died outright.
    """
    query = (
        select(AgentDelivery, AgentMessage)
        .join(AgentMessage, AgentMessage.request_id == AgentDelivery.request_id)
        .join(AgentEvent, AgentEvent.event_id == AgentMessage.event_id)
        .where(
            AgentDelivery.role == PRIMARY,
            AgentDelivery.state != DELIVERY_FETCHED,
            or_(
                AgentDelivery.pickup_missed_at.is_not(None),
                AgentDelivery.state == DELIVERY_DEAD,
            ),
            AgentMessage.state == ACCEPTED,
            or_(AgentMessage.sender == agent_id, AgentEvent.orchestrator_agent_id == agent_id),
        )
        .order_by(AgentMessage.created_at, AgentMessage.request_id)
    )
    alerts = []
    for delivery, message in session.execute(query):
        alerts.append(
            {
                "request_id": message.request_id,
                "event_id": message.event_id,
                "recipient": delivery.agent_id,
                "reason": "delivery_dead" if delivery.state == DELIVERY_DEAD else "pickup_missed",
                "delivery_state": delivery.state,
                "error_code": delivery.last_error_code,
                "pickup_due_at": iso(as_utc(delivery.pickup_due_at)) if delivery.pickup_due_at else None,
            }
        )
    return alerts


def read_event(session: Session, agent_id: str, event_id: str, now: datetime) -> dict[str, Any]:
    event = session.get(AgentEvent, event_id)
    if event is None or not is_participant(session, agent_id, event):
        raise NotFound(event_id)
    messages = session.scalars(
        select(AgentMessage)
        .where(AgentMessage.event_id == event_id)
        .order_by(AgentMessage.created_at, AgentMessage.request_id)
    )
    timeline = []
    for message in messages:
        view = message_view(session, message, now, include_body=False)
        view["deliveries"] = [
            {
                "agent_id": delivery.agent_id,
                "role": delivery.role,
                "state": delivery.state,
                "attempts": delivery.attempts,
                "error_code": delivery.last_error_code,
                "pickup_missed": delivery.pickup_missed_at is not None,
            }
            for delivery in session.scalars(
                select(AgentDelivery)
                .where(AgentDelivery.request_id == message.request_id)
                .order_by(AgentDelivery.role)
            )
        ]
        timeline.append(view)
    return {
        "event_id": event.event_id,
        "scope": event.scope,
        "orchestrator": event.orchestrator_agent_id,
        "opened_by": event.opened_by,
        "status": event.status,
        "message_count": event.message_count,
        "opened_at": iso(as_utc(event.opened_at)),
        "closed_at": iso(as_utc(event.closed_at)) if event.closed_at else None,
        "messages": timeline,
    }
