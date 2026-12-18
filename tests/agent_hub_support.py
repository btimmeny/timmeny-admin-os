"""Synthetic fixtures for the agent hub tests. No test reaches Gmail, Monday or MetaMuse."""

import uuid

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import yaml

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select

import main
from adminos.adapters import outbound
from adminos.adapters.outbound.doorbell_email import DoorbellEmailAdapter
from adminos.api.agent_security import store_token
from adminos.db import engine as engine_module
from adminos.db.engine import session_scope
from adminos.db.models import (
    AgentDelivery,
    AgentDenial,
    AgentEvent,
    AgentMessage,
    AgentMessageTransition,
)
from adminos.domain import agent_clock
from adminos.domain.agent_messages import sync_principals
from adminos.domain.agent_routes import load_route_table


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SHIPPED_ROUTES = REPOSITORY_ROOT / "config" / "agent-routes.yaml"
NOW = datetime(2026, 12, 18, 20, 0, tzinfo=UTC)
API_KEY = "synthetic-api-key"
DISPATCH_KEY = "synthetic-dispatch-key"
EMMA_ADDRESS = "emma@synthetic.example"
AGENTS = ("hamilton", "becket", "emma", "devin")
TOKENS = {agent: f"aos_{agent}_SYNTHETIC" + "0" * 40 for agent in AGENTS}
TOK_REVOKED = "aos_becket_SYNTHETICREVOKED" + "0" * 30
TOK_HAMILTON_RO = "aos_hamilton_SYNTHETICREADONLY" + "0" * 30
CANARY = "SYNTHETIC-CANARY-7731"
H1_INTENT = "SYNTHETIC-0001 form due Friday"
H1_DEDUPE_KEY = "becket:handoff:synthetic-0001"
UNKNOWN_REQUEST_ID = "req_01JFSYNTH99999999999999999"


def iso(value: datetime) -> str:
    return value.isoformat().replace("+00:00", "Z")


def key(sender: str, kind: str) -> str:
    return f"{sender}:{kind}:{uuid.uuid4().hex[:12]}"


def h1(**overrides: Any) -> dict[str, Any]:
    envelope = {
        "envelope_version": "1.0",
        "sender": "becket",
        "recipient": "emma",
        "message_type": "handoff",
        "scope": "family.handoff",
        "data_classification": "synthetic",
        "payload": {
            "kind": "handoff",
            "intent": H1_INTENT,
            "body": f"SYNTHETIC record {CANARY}. Brian asked Becket to tell Emma.",
            "on_behalf_of": "brian",
            "origin": "becket_chat",
        },
        "deadline": iso(NOW + timedelta(days=1)),
        "expires_at": iso(NOW + timedelta(days=2)),
        "dedupe_key": H1_DEDUPE_KEY,
    }
    envelope.update(overrides)
    return envelope


def child(
    message_type: str,
    parent: str,
    sender: str,
    recipient: str,
    payload: dict[str, Any],
    scope: str = "family.handoff",
    **overrides: Any,
) -> dict[str, Any]:
    envelope = {
        "envelope_version": "1.0",
        "sender": sender,
        "recipient": recipient,
        "message_type": message_type,
        "reply_ref": parent,
        "scope": scope,
        "data_classification": "synthetic",
        "payload": payload,
        "expires_at": iso(NOW + timedelta(days=2)),
        "dedupe_key": key(sender, message_type),
    }
    envelope.update(overrides)
    return envelope


def reply(parent: str, sender: str = "emma", recipient: str = "becket", **overrides: Any) -> dict[str, Any]:
    payload = {"kind": "reply", "outcome": "done", "body": "SYNTHETIC: noted for Friday."}
    return child("reply", parent, sender, recipient, payload, **overrides)


def ack(
    parent: str, sender: str = "emma", recipient: str = "becket", status: str = "received", **overrides: Any
) -> dict[str, Any]:
    payload: dict[str, Any] = {"kind": "ack", "status": status}
    if status == "rejected":
        payload["reason"] = "SYNTHETIC: not mine"
    return child("ack", parent, sender, recipient, payload, **overrides)


def cancel(parent: str, sender: str = "becket", recipient: str = "emma", **overrides: Any) -> dict[str, Any]:
    payload = {"kind": "cancel", "reason": "SYNTHETIC: no longer needed"}
    return child("cancel", parent, sender, recipient, payload, **overrides)


def fresh(
    message_type: str,
    sender: str,
    recipient: str,
    scope: str,
    classification: str = "synthetic",
    **overrides: Any,
) -> dict[str, Any]:
    payloads = {
        "request": {"kind": "request", "intent": "SYNTHETIC request", "body": "SYNTHETIC body"},
        "notice": {"kind": "notice", "topic": "SYNTHETIC", "body": "SYNTHETIC body"},
        "handoff": {
            "kind": "handoff",
            "intent": "SYNTHETIC handoff",
            "body": "SYNTHETIC body",
            "on_behalf_of": "brian",
            "origin": f"{sender}_chat" if sender in ("hamilton", "becket", "emma") else "hamilton_chat",
        },
    }
    envelope = {
        "envelope_version": "1.0",
        "sender": sender,
        "recipient": recipient,
        "message_type": message_type,
        "scope": scope,
        "data_classification": classification,
        "payload": payloads[message_type],
        "expires_at": iso(NOW + timedelta(days=2)),
        "dedupe_key": key(sender, message_type),
    }
    envelope.update(overrides)
    return envelope


class FakeDoorbell:
    """Records (to, subject, body). `failures` are raised, in order, before recording."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self.calls = 0
        self.failures: list[Exception] = []
        self.credentials: list[Any] = []

    def factory(self, credentials: Any, sender: str) -> "FakeDoorbell":
        self.credentials.append((credentials, sender))
        return self

    async def send(self, to: str, subject: str, body: str) -> None:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        self.sent.append((to, subject, body))


class Hub:
    def __init__(self, tmp_path: Path, monkeypatch: Any, doorbell: FakeDoorbell) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.doorbell = doorbell
        self.now = NOW
        self.client = TestClient(main.app)
        self.routes_path = tmp_path / "agent-routes.yaml"

    def advance(self, **delta: float) -> None:
        self.now = self.now + timedelta(**delta)

    def set_gate(self, enabled: bool) -> None:
        document = yaml.safe_load(SHIPPED_ROUTES.read_text())
        document["gates"]["pilot_hamilton_write"] = enabled
        self.routes_path.write_text(yaml.safe_dump(document, sort_keys=False))

    def post(self, agent: str | None, envelope: Any, token: str | None = None) -> Any:
        headers = {}
        bearer = token or (TOKENS[agent] if agent else None)
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        return self.client.post("/agent/v1/messages", json=envelope, headers=headers)

    def submit(self, agent: str, envelope: dict[str, Any]) -> dict[str, Any]:
        response = self.post(agent, envelope)
        assert response.status_code == 202, response.json()
        return response.json()

    def get(self, agent: str, path: str) -> Any:
        return self.client.get(path, headers={"Authorization": f"Bearer {TOKENS[agent]}"})

    def fetch(self, agent: str, request_id: str) -> Any:
        return self.get(agent, f"/agent/v1/messages/{request_id}")

    def inbox(self, agent: str, **params: Any) -> dict[str, Any]:
        response = self.client.get(
            "/agent/v1/inbox", params=params, headers={"Authorization": f"Bearer {TOKENS[agent]}"}
        )
        assert response.status_code == 200, response.json()
        return response.json()

    def dispatch(self, dispatch_key: str | None = DISPATCH_KEY) -> Any:
        headers = {"X-Dispatch-Key": dispatch_key} if dispatch_key else {}
        return self.client.post("/agent/v1/dispatch", headers=headers)

    def h1_accepted(self, **overrides: Any) -> str:
        return self.submit("becket", h1(**overrides))["request_id"]

    def h1_delivered(self, **overrides: Any) -> str:
        request_id = self.h1_accepted(**overrides)
        assert self.fetch("emma", request_id).status_code == 200
        return request_id


def start_hub(tmp_path: Path, monkeypatch: Any) -> Hub:
    url = f"sqlite:///{tmp_path / 'agent-hub.db'}"
    config = Config(str(REPOSITORY_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(REPOSITORY_ROOT / "adminos/db/migrations"))
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")

    doorbell = FakeDoorbell()
    hub = Hub(tmp_path, monkeypatch, doorbell)
    hub.set_gate(True)
    for name, value in {
        "DATABASE_URL": url,
        "TIMMENY_OS_API_KEY": API_KEY,
        "AGENT_HUB_ENABLED": "true",
        "AGENT_ROUTES_PATH": str(hub.routes_path),
        "AGENT_DISPATCH_KEY": DISPATCH_KEY,
        "AGENT_MAIL_ENABLED": "true",
        "AGENT_MAIL_CLIENT_ID": "synthetic-agent-mail-client",
        "AGENT_MAIL_CLIENT_SECRET": "synthetic-agent-mail-secret",
        "AGENT_MAIL_REFRESH_TOKEN": "synthetic-agent-mail-refresh",
        "AGENT_MAIL_FROM": "adminos@synthetic.example",
        "EMMA_MAIL_ADDRESS": EMMA_ADDRESS,
    }.items():
        monkeypatch.setenv(name, value)
    for name in ("AGENT_PICKUP_WINDOW_MINUTES", "AGENT_PAYLOAD_RETENTION_DAYS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(agent_clock, "utcnow", lambda: hub.now)
    engine_module.dispose_connection()

    outbound.reset_adapters()
    outbound.register_default_adapters()
    outbound.register_adapter(DoorbellEmailAdapter(doorbell.factory))

    with session_scope() as session:
        sync_principals(session, load_route_table())
        for agent, token in TOKENS.items():
            store_token(session, agent, token, "synthetic", NOW)
        store_token(session, "hamilton", TOK_HAMILTON_RO, "hamilton-bridge", NOW, read_only=True)
        revoked = store_token(session, "becket", TOK_REVOKED, "synthetic revoked", NOW)
        revoked.revoked_at = NOW
    return hub


def stop_hub() -> None:
    outbound.reset_adapters()
    engine_module.dispose_connection()


def table_counts() -> dict[str, int]:
    with session_scope() as session:
        return {
            model.__tablename__: session.scalar(select(func.count()).select_from(model))
            for model in (AgentMessage, AgentDelivery, AgentEvent, AgentMessageTransition, AgentDenial)
        }


def written_rows() -> dict[str, int]:
    counts = table_counts()
    counts.pop(AgentDenial.__tablename__)
    return counts


def message_state(request_id: str) -> str:
    with session_scope() as session:
        return session.get(AgentMessage, request_id).state


def event_status(event_id: str) -> str:
    with session_scope() as session:
        return session.get(AgentEvent, event_id).status


def deliveries(request_id: str) -> dict[tuple[str, str], dict[str, Any]]:
    with session_scope() as session:
        rows = session.scalars(select(AgentDelivery).where(AgentDelivery.request_id == request_id))
        return {
            (row.agent_id, row.role): {
                "adapter": row.adapter,
                "state": row.state,
                "attempts": row.attempts,
                "error_code": row.last_error_code,
                "next_attempt_at": agent_clock.as_utc(row.next_attempt_at) if row.next_attempt_at else None,
                "pickup_missed_at": row.pickup_missed_at,
            }
            for row in rows
        }


def denials() -> list[dict[str, Any]]:
    with session_scope() as session:
        return [
            {
                "principal": row.principal,
                "claimed_sender": row.claimed_sender,
                "reason_code": row.reason_code,
                "http_status": row.http_status,
            }
            for row in session.scalars(select(AgentDenial).order_by(AgentDenial.id))
        ]
