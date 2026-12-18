"""Outbound delivery adapters for the agent hub.

The hub stores the message and decides who receives it; an adapter only tells
the recipient that something is waiting (or, for system principals, hands the
message to Admin OS code). An adapter never changes routing.
"""

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol


class DeliveryOutcome(StrEnum):
    NOTIFIED = "notified"
    DELIVERED = "delivered"
    RETRY = "retry"
    FAILED = "failed"


@dataclass(frozen=True)
class AdapterResult:
    outcome: DeliveryOutcome
    error_code: str | None = None
    counts_as_attempt: bool = True


@dataclass(frozen=True)
class DeliveryJob:
    """What an adapter is told. Never the payload; the one adapter that acts on
    it (monday_graphql) reads it from the database itself."""

    delivery_id: str
    request_id: str
    agent_id: str
    role: str
    adapter: str
    message_type: str
    expires_at: datetime
    address: str | None


class OutboundAdapter(Protocol):
    name: str

    async def deliver(self, job: DeliveryJob) -> AdapterResult: ...


_registry: dict[str, OutboundAdapter] = {}


def register_adapter(adapter: OutboundAdapter) -> None:
    _registry[adapter.name] = adapter


def get_adapter(name: str) -> OutboundAdapter | None:
    if not _registry:
        register_default_adapters()
    return _registry.get(name)


def register_default_adapters() -> None:
    from adminos.adapters.outbound.doorbell_email import DoorbellEmailAdapter
    from adminos.adapters.outbound.monday_graphql import MondayGraphqlAdapter
    from adminos.adapters.outbound.pull import PullAdapter
    from adminos.adapters.outbound.sink import SinkAdapter

    for adapter in (PullAdapter(), SinkAdapter(), DoorbellEmailAdapter(), MondayGraphqlAdapter()):
        register_adapter(adapter)


def reset_adapters() -> None:
    _registry.clear()
