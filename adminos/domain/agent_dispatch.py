"""Delivery attempts, retries, expiry, missed-pickup detection and event closing.

Runs inline once after a submission commits, and as a sweep from
POST /agent/v1/dispatch (Railway cron). A delivery is leased before its
adapter is called, so two concurrent sweeps never attempt it twice.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from adminos.adapters.outbound import (
    AdapterResult,
    DeliveryJob,
    DeliveryOutcome,
    get_adapter,
)
from adminos.config import get_agent_payload_retention_days
from adminos.db.engine import session_scope
from adminos.db.models import AgentDelivery, AgentEvent, AgentMessage
from adminos.domain import agent_clock
from adminos.domain.agent_clock import as_utc
from adminos.domain.agent_messages import (
    ACCEPTED,
    DELIVERED,
    DELIVERY_DEAD,
    DELIVERY_FAILED,
    DELIVERY_FETCHED,
    DELIVERY_NOTIFIED,
    DELIVERY_PENDING,
    EVENT_OPEN,
    EXPIRED,
    HUB_ACTOR,
    OPEN_STATES,
    PRIMARY,
    REPLYABLE_TYPES,
    settled_by_ack,
    move_message,
    refresh_event_status,
)
from adminos.domain.agent_routes import RouteTable
from adminos.logging import get_logger


LEASE = timedelta(minutes=10)
MAIL_DISABLED_RETRY = timedelta(minutes=15)
RETRY_BACKOFF = {1: timedelta(minutes=15), 2: timedelta(minutes=60)}
MAX_ATTEMPTS = 3
DUE_STATES = (DELIVERY_PENDING, DELIVERY_FAILED)
UNFETCHED_STATES = (DELIVERY_PENDING, DELIVERY_NOTIFIED, DELIVERY_FAILED)

logger = get_logger(__name__)


@dataclass
class SweepCounts:
    attempted: int = 0
    notified: int = 0
    delivered: int = 0
    retried: int = 0
    dead: int = 0
    expired: int = 0
    pickup_missed: int = 0
    events_closed: int = 0
    redacted: int = 0
    errors: list[str] = field(default_factory=list)

    def to_json(self) -> dict[str, int]:
        return {
            "attempted": self.attempted,
            "notified": self.notified,
            "delivered": self.delivered,
            "retried": self.retried,
            "dead": self.dead,
            "expired": self.expired,
            "pickup_missed": self.pickup_missed,
            "events_closed": self.events_closed,
            "redacted": self.redacted,
        }


async def deliver_inline(table: RouteTable, request_id: str) -> None:
    """Attempt the new message's deliveries once. Failures are left for the sweep."""
    try:
        now = agent_clock.utcnow()
        with session_scope() as session:
            jobs = claim_deliveries(
                session,
                table,
                now,
                SweepCounts(),
                select(AgentDelivery).where(
                    AgentDelivery.request_id == request_id,
                    AgentDelivery.state == DELIVERY_PENDING,
                ),
            )
        for job in jobs:
            await run_job(job, SweepCounts())
    except Exception:
        logger.exception("inline delivery failed request_id=%s", request_id)


async def sweep(table: RouteTable) -> SweepCounts:
    counts = SweepCounts()
    now = agent_clock.utcnow()
    with session_scope() as session:
        jobs = claim_deliveries(
            session,
            table,
            now,
            counts,
            select(AgentDelivery)
            .where(
                AgentDelivery.state.in_(DUE_STATES),
                AgentDelivery.next_attempt_at.is_not(None),
                AgentDelivery.next_attempt_at <= now,
            )
            .order_by(AgentDelivery.next_attempt_at)
            .with_for_update(skip_locked=True),
        )
    for job in jobs:
        await run_job(job, counts)

    now = agent_clock.utcnow()
    with session_scope() as session:
        flag_missed_pickups(session, now, counts)
    with session_scope() as session:
        expire_messages(session, now, counts)
    with session_scope() as session:
        redact_closed_payloads(session, now, counts)
    logger.info("agent dispatch sweep %s", counts.to_json())
    return counts


def claim_deliveries(
    session: Session, table: RouteTable, now: datetime, counts: SweepCounts, query
) -> list[DeliveryJob]:
    jobs = []
    for delivery in session.scalars(query):
        message = session.get(AgentMessage, delivery.request_id)
        if message.state == EXPIRED or as_utc(message.expires_at) <= now:
            mark_dead(delivery, "expired", now)
            counts.dead += 1
            continue
        if delivery.role == PRIMARY and message.state not in OPEN_STATES:
            mark_dead(delivery, message.state, now)
            counts.dead += 1
            continue
        delivery.next_attempt_at = now + LEASE
        delivery.updated_at = now
        principal = table.principals.get(delivery.agent_id)
        jobs.append(
            DeliveryJob(
                delivery_id=delivery.id,
                request_id=delivery.request_id,
                agent_id=delivery.agent_id,
                role=delivery.role,
                adapter=delivery.adapter,
                message_type=message.message_type,
                expires_at=as_utc(message.expires_at),
                address=principal.resolve_address() if principal else None,
            )
        )
    return jobs


async def run_job(job: DeliveryJob, counts: SweepCounts) -> None:
    now = agent_clock.utcnow()
    if job.expires_at <= now:
        with session_scope() as session:
            mark_dead(session.get(AgentDelivery, job.delivery_id), "expired", now)
        counts.dead += 1
        return
    counts.attempted += 1
    adapter = get_adapter(job.adapter)
    if adapter is None:
        result = AdapterResult(DeliveryOutcome.FAILED, error_code="no_adapter")
    else:
        try:
            result = await adapter.deliver(job)
        except Exception:
            logger.exception(
                "agent adapter raised request_id=%s adapter=%s", job.request_id, job.adapter
            )
            result = AdapterResult(DeliveryOutcome.RETRY, error_code="adapter_error")
    with session_scope() as session:
        record_outcome(session, job.delivery_id, result, agent_clock.utcnow(), counts)


def record_outcome(
    session: Session,
    delivery_id: str,
    result: AdapterResult,
    now: datetime,
    counts: SweepCounts,
) -> None:
    delivery = session.get(AgentDelivery, delivery_id)
    message = session.get(AgentMessage, delivery.request_id)
    delivery.updated_at = now
    if result.counts_as_attempt:
        delivery.attempts += 1

    if result.outcome == DeliveryOutcome.NOTIFIED:
        counts.notified += 1
        delivery.next_attempt_at = None
        delivery.last_error_code = None
        if delivery.state != DELIVERY_FETCHED:
            delivery.state = DELIVERY_NOTIFIED
            delivery.notified_at = now
        return

    if result.outcome == DeliveryOutcome.DELIVERED:
        counts.delivered += 1
        delivery.next_attempt_at = None
        delivery.last_error_code = None
        delivery.state = DELIVERY_FETCHED
        delivery.fetched_at = now
        if delivery.role == PRIMARY and message.state == ACCEPTED:
            move_message(session, message, DELIVERED, delivery.agent_id, now, reason="delivered by adapter")
            session.flush()
            refresh_event_status(session, session.get(AgentEvent, message.event_id), now)
        return

    delivery.last_error_code = result.error_code
    if delivery.state == DELIVERY_FETCHED:
        delivery.next_attempt_at = None
        return
    if result.outcome == DeliveryOutcome.FAILED:
        mark_dead(delivery, result.error_code, now)
        counts.dead += 1
        logger.warning(
            "agent delivery dead request_id=%s recipient=%s error_code=%s",
            delivery.request_id,
            delivery.agent_id,
            result.error_code,
        )
        return
    if not result.counts_as_attempt:
        delivery.state = DELIVERY_FAILED
        delivery.next_attempt_at = now + MAIL_DISABLED_RETRY
        counts.retried += 1
        return
    if delivery.attempts >= MAX_ATTEMPTS:
        mark_dead(delivery, result.error_code, now)
        counts.dead += 1
        logger.warning(
            "agent delivery dead after retries request_id=%s recipient=%s error_code=%s",
            delivery.request_id,
            delivery.agent_id,
            result.error_code,
        )
        return
    delivery.state = DELIVERY_FAILED
    delivery.next_attempt_at = now + RETRY_BACKOFF[delivery.attempts]
    counts.retried += 1


def mark_dead(delivery: AgentDelivery, error_code: str | None, now: datetime) -> None:
    delivery.state = DELIVERY_DEAD
    delivery.next_attempt_at = None
    delivery.last_error_code = error_code
    delivery.updated_at = now


def expire_messages(session: Session, now: datetime, counts: SweepCounts) -> None:
    """Anything still waiting past expires_at expires; its unfetched deliveries die."""
    candidates = session.scalars(
        select(AgentMessage).where(
            AgentMessage.state.in_(OPEN_STATES), AgentMessage.expires_at <= now
        )
    )
    touched_events: set[str] = set()
    for message in candidates:
        if message.message_type not in REPLYABLE_TYPES and message.state != ACCEPTED:
            continue
        if settled_by_ack(message):
            continue
        move_message(session, message, EXPIRED, HUB_ACTOR, now, reason="expires_at passed")
        counts.expired += 1
        touched_events.add(message.event_id)
        for delivery in session.scalars(
            select(AgentDelivery).where(
                AgentDelivery.request_id == message.request_id,
                AgentDelivery.state.in_(UNFETCHED_STATES),
            )
        ):
            mark_dead(delivery, "expired", now)
            counts.dead += 1
        logger.info(
            "agent message expired request_id=%s event_id=%s",
            message.request_id,
            message.event_id,
        )
    session.flush()

    open_events = session.scalars(
        select(AgentEvent).where(AgentEvent.status == EVENT_OPEN)
    ).all()
    for event in open_events:
        refresh_event_status(session, event, now)
        if event.status != EVENT_OPEN:
            counts.events_closed += 1


def flag_missed_pickups(session: Session, now: datetime, counts: SweepCounts) -> None:
    """Independent of what the adapter reported: if nobody fetched by the pickup deadline, say so."""
    rows = session.execute(
        select(AgentDelivery, AgentMessage)
        .join(AgentMessage, AgentMessage.request_id == AgentDelivery.request_id)
        .where(
            AgentDelivery.role == PRIMARY,
            AgentDelivery.state.in_(UNFETCHED_STATES + (DELIVERY_DEAD,)),
            AgentDelivery.pickup_missed_at.is_(None),
            AgentDelivery.pickup_due_at.is_not(None),
            AgentDelivery.pickup_due_at <= now,
            AgentMessage.state == ACCEPTED,
        )
    )
    for delivery, message in rows:
        delivery.pickup_missed_at = now
        delivery.updated_at = now
        counts.pickup_missed += 1
        logger.warning(
            "agent pickup missed request_id=%s event_id=%s recipient=%s delivery_state=%s",
            message.request_id,
            message.event_id,
            delivery.agent_id,
            delivery.state,
        )


def redact_closed_payloads(session: Session, now: datetime, counts: SweepCounts) -> None:
    """Q2 default: payload bodies go 90 days after the event closes; the hash stays."""
    cutoff = now - timedelta(days=get_agent_payload_retention_days())
    messages = session.scalars(
        select(AgentMessage)
        .join(AgentEvent, AgentEvent.event_id == AgentMessage.event_id)
        .where(
            AgentEvent.status != EVENT_OPEN,
            AgentEvent.closed_at.is_not(None),
            AgentEvent.closed_at <= cutoff,
            AgentMessage.payload_redacted_at.is_(None),
        )
    )
    for message in messages:
        original = message.payload or {}
        message.payload = {"kind": original.get("kind"), "redacted": True}
        if "response_required" in original:
            # settled_by_ack still needs it, or a finished no-reply handoff would later expire.
            message.payload["response_required"] = original["response_required"]
        message.payload_redacted_at = now
        message.updated_at = now
        counts.redacted += 1
