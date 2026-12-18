"""The Monday boundary: webhooks in (MW) and system:monday writes out (MO). FakeMonday only."""

import json
import logging

from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest

from sqlalchemy import select

from adminos.adapters import outbound
from adminos.adapters.monday import MondayError, MondayItem
from adminos.adapters.outbound.monday_graphql import MondayGraphqlAdapter
from adminos.db.engine import session_scope
from adminos.api.webhooks import RedactWebhookToken
from adminos.db.models import AgentEvent, ExternalMapping, MondayWebhookReceipt
from adminos.domain.agent_messages import EVENT_MESSAGE_CAP
from adminos.domain import monday_webhooks
from agent_hub_support import Hub, deliveries, fresh, message_state, start_hub, stop_hub


TODO_BOARD = "1111"
OTHER_BOARD = "2222"
PATH_TOKEN = "synthetic-path-token-0123456789"


class FakeMonday:
    def __init__(self) -> None:
        self.items: dict[str, MondayItem] = {}
        self.calls: list[str] = []
        self.fail_after_create = 0
        self.next_id = 5000

    def add(self, item_id: str, name: str, board_id: str = TODO_BOARD, admin_os_id: str | None = None, status: str | None = None) -> None:
        self.items[item_id] = MondayItem(item_id, name, None, status, admin_os_id, None, board_id)

    @asynccontextmanager
    async def opener(self, token: str):
        assert token == "synthetic-monday-token"
        yield self

    async def list_items(self, board_id, item_filter, contains, limit):
        self.calls.append("list_items")
        return [item for item in self.items.values() if item.board_id == board_id]

    async def find_by_admin_os_id(self, board_id, admin_os_id):
        self.calls.append("find_by_admin_os_id")
        found = [i for i in self.items.values() if i.board_id == board_id and i.admin_os_id == admin_os_id]
        return found[0] if found else None

    async def create_item(self, board_id, name, admin_os_id, group_id=None, action_date=None, status=None):
        self.calls.append("create_item")
        self.next_id += 1
        item_id = str(self.next_id)
        self.items[item_id] = MondayItem(item_id, name, None, status, admin_os_id, action_date, board_id)
        if self.fail_after_create:
            self.fail_after_create -= 1
            raise MondayError("Monday returned HTTP 502.")
        return item_id

    async def update_item(self, board_id, item_id, status=None, action_date=None):
        self.calls.append("update_item")
        item = self.items[item_id]
        self.items[item_id] = MondayItem(
            item.item_id, item.name, None, status or item.status, item.admin_os_id, action_date or item.action_date, item.board_id
        )

    async def read_item(self, item_id):
        self.calls.append("read_item")
        return self.items.get(item_id)


@pytest.fixture
def monday() -> FakeMonday:
    return FakeMonday()


@pytest.fixture
def hub(tmp_path, monkeypatch, monday) -> Iterator[Hub]:
    hub = start_hub(tmp_path, monkeypatch)
    monkeypatch.setenv("MONDAY_API_TOKEN", "synthetic-monday-token")
    monkeypatch.setenv("TODO_BOARD_ID", TODO_BOARD)
    monkeypatch.setenv("MONDAY_WEBHOOK_PATH_TOKEN", PATH_TOKEN)
    outbound.register_adapter(MondayGraphqlAdapter(monday.opener))
    monkeypatch.setattr(monday_webhooks, "open_reader", monday.opener)
    yield hub
    stop_hub()


def webhook(hub: Hub, body, token: str = PATH_TOKEN):
    content = body if isinstance(body, bytes) else json.dumps(body).encode()
    return hub.client.post(f"/webhooks/monday/{token}", content=content, headers={"Content-Type": "application/json"})


def event(item_id: int = 2001, board_id: int = int(TODO_BOARD), kind: str = "update_column_value", **extra):
    return {"event": {"type": kind, "boardId": board_id, "pulseId": item_id, **extra}}


def receipts() -> list[tuple[str, str | None]]:
    with session_scope() as session:
        return [(row.outcome, row.item_id) for row in session.scalars(select(MondayWebhookReceipt).order_by(MondayWebhookReceipt.id))]


def notices(hub: Hub) -> list[dict]:
    return [item for item in hub.inbox("hamilton")["items"] if item["sender"] == "system:monday"]


def write_request(**payload):
    body = {"kind": "monday.create_item", "board": "todo", "title": "SYNTHETIC renew library card"}
    body.update(payload)
    return fresh("request", "hamilton", "system:monday", "monday.todo", payload=body)


def write_result(hub: Hub, request_id: str) -> dict:
    replies = [item for item in hub.inbox("hamilton")["items"] if item.get("reply_ref") == request_id]
    assert len(replies) == 1, replies
    return hub.fetch("hamilton", replies[0]["request_id"]).json()["payload"]


# Webhooks — MW --------------------------------------------------------------------------------


def test_mw01_wrong_path_token(hub: Hub, monday: FakeMonday) -> None:
    assert webhook(hub, event(), token="wrong").status_code == 404
    assert receipts() == []


def test_mw01_hub_off_hides_the_webhook(hub: Hub, monkeypatch) -> None:
    monkeypatch.delenv("AGENT_HUB_ENABLED")
    assert webhook(hub, event()).status_code == 404


def test_mw02_challenge(hub: Hub) -> None:
    response = webhook(hub, {"challenge": "SYNTHETIC"})
    assert (response.status_code, response.json()) == (200, {"challenge": "SYNTHETIC"})
    assert receipts() == []


def test_mw03_forged_body_is_not_believed(hub: Hub, monday: FakeMonday) -> None:
    monday.add("2001", "SYNTHETIC-REAL", status="Working on it")
    webhook(hub, event(value={"name": "SYNTHETIC-FORGED"}, pulseName="SYNTHETIC-FORGED"))

    [notice] = notices(hub)
    payload = hub.fetch("hamilton", notice["request_id"]).json()["payload"]
    assert payload == {
        "kind": "monday.item_changed",
        "board": "todo",
        "item_id": "2001",
        "change": "status_changed",
        "title": "SYNTHETIC-REAL",
        "status": "Working on it",
    }
    assert receipts() == [("routed", "2001")]


def test_mw04_other_board(hub: Hub, monday: FakeMonday) -> None:
    webhook(hub, event(board_id=int(OTHER_BOARD)))
    assert receipts() == [("ignored", "2001")]
    assert monday.calls == []


def test_mw05_duplicate(hub: Hub, monday: FakeMonday) -> None:
    monday.add("2001", "SYNTHETIC-REAL")
    webhook(hub, event())
    webhook(hub, event())
    assert len(notices(hub)) == 1
    assert receipts() == [("routed", "2001")]


def test_mw06_self_caused(hub: Hub, monday: FakeMonday) -> None:
    with session_scope() as session:
        session.add(
            ExternalMapping(
                internal_type="agent_message",
                internal_id="req_SYNTHETIC",
                external_system="monday",
                external_kind="item",
                external_id="2001",
                board_id=TODO_BOARD,
                state="verified",
                admin_os_id="synthetic-admin-os-id",
                updated_at=hub.now - timedelta(minutes=2),
            )
        )
    webhook(hub, event())
    assert receipts() == [("self_caused", "2001")]
    assert notices(hub) == [] and monday.calls == []


def test_mw07_missing_item(hub: Hub, monday: FakeMonday) -> None:
    webhook(hub, event(item_id=404))
    assert receipts() == [("item_missing", "404")]
    assert notices(hub) == []


@pytest.mark.parametrize(
    "body",
    [b"not json", b"{}", b"x" * (64 * 1024 + 1), json.dumps(event(board_id=int(OTHER_BOARD))).encode(), json.dumps(event(item_id=404)).encode()],
    ids=["not-json", "empty", "too-big", "other-board", "missing"],
)
def test_mw08_opaque_response(hub: Hub, body: bytes) -> None:
    response = webhook(hub, body)
    assert (response.status_code, response.json()) == (200, {})


def test_mw_monday_outage_records_nothing_so_the_retry_counts(hub: Hub, monday: FakeMonday, monkeypatch) -> None:
    async def down(item_id):
        raise MondayError("Monday returned HTTP 503.")

    monkeypatch.setattr(monday, "read_item", down)
    response = webhook(hub, event())
    assert (response.status_code, response.json()) == (503, {})
    assert receipts() == []


# Writes — MO -------------------------------------------------------------------------------------


def test_mo01_create_verifies_and_replies(hub: Hub, monday: FakeMonday) -> None:
    receipt = hub.submit("hamilton", write_request(status="Working on it", due_date="2026-12-24"))

    assert write_result(hub, receipt["request_id"]) == {
        "kind": "monday.write_result",
        "outcome": "done",
        "item_id": "5001",
        "verified": True,
    }
    assert monday.calls == ["list_items", "create_item", "read_item"]
    assert message_state(receipt["request_id"]) == "replied"
    with session_scope() as session:
        mapping = session.scalar(select(ExternalMapping).where(ExternalMapping.internal_id == receipt["request_id"]))
        assert (mapping.state, mapping.external_id) == ("verified", "5001")
        assert monday.items["5001"].admin_os_id == mapping.admin_os_id


def test_mo02_duplicate_candidate(hub: Hub, monday: FakeMonday) -> None:
    monday.add("2001", "SYNTHETIC renew library card")
    receipt = hub.submit("hamilton", write_request())

    assert write_result(hub, receipt["request_id"]) == {
        "kind": "monday.write_result",
        "outcome": "needs_human",
        "verified": False,
        "reason": "duplicate_candidates",
    }
    assert "create_item" not in monday.calls


def test_mo03_retry_adopts(hub: Hub, monday: FakeMonday) -> None:
    monday.fail_after_create = 1
    receipt = hub.submit("hamilton", write_request())
    delivery = deliveries(receipt["request_id"])[("system:monday", "primary")]
    assert (delivery["state"], delivery["error_code"]) == ("failed", "monday_unavailable")

    hub.advance(minutes=15)
    hub.dispatch()

    assert monday.calls.count("create_item") == 1
    assert len(monday.items) == 1
    assert write_result(hub, receipt["request_id"])["outcome"] == "done"
    assert deliveries(receipt["request_id"])[("system:monday", "primary")]["state"] == "fetched"


def test_mo04_update_unmapped_item(hub: Hub, monday: FakeMonday) -> None:
    monday.add("2001", "SYNTHETIC not ours")
    receipt = hub.submit(
        "hamilton",
        fresh(
            "request",
            "hamilton",
            "system:monday",
            "monday.todo",
            payload={"kind": "monday.update_item", "board": "todo", "item_id": "2001", "status": "Done"},
        ),
    )
    assert write_result(hub, receipt["request_id"]) == {
        "kind": "monday.write_result",
        "outcome": "failed",
        "item_id": "2001",
        "verified": False,
        "reason": "unmapped_item",
    }
    assert "update_item" not in monday.calls


def test_mo04_control_update_of_our_own_item(hub: Hub, monday: FakeMonday) -> None:
    created = hub.submit("hamilton", write_request())
    item_id = write_result(hub, created["request_id"])["item_id"]
    receipt = hub.submit(
        "hamilton",
        fresh(
            "request",
            "hamilton",
            "system:monday",
            "monday.todo",
            payload={"kind": "monday.update_item", "board": "todo", "item_id": item_id, "status": "Done"},
        ),
    )
    assert write_result(hub, receipt["request_id"])["outcome"] == "done"
    assert monday.items[item_id].status == "Done"


def test_mo05_board_redirect_is_impossible(hub: Hub, monday: FakeMonday) -> None:
    response = hub.post("hamilton", write_request(board="other"))
    assert (response.status_code, response.json()["error"]["code"]) == (422, "schema_invalid")
    assert monday.calls == []


def test_mo_gate_off_refuses_the_write(hub: Hub, monday: FakeMonday) -> None:
    hub.set_gate(False)
    response = hub.post("hamilton", write_request())
    assert (response.status_code, response.json()["error"]["code"]) == (403, "route_gated")
    assert monday.calls == []


def test_mo_unconfigured_monday_fails_closed(hub: Hub, monday: FakeMonday, monkeypatch) -> None:
    monkeypatch.delenv("MONDAY_API_TOKEN")
    receipt = hub.submit("hamilton", write_request())
    delivery = deliveries(receipt["request_id"])[("system:monday", "primary")]
    assert (delivery["state"], delivery["error_code"]) == ("dead", "not_configured")
    assert hub.inbox("hamilton")["delivery_alerts"][0]["request_id"] == receipt["request_id"]
    assert monday.calls == []


def test_receipts_never_hold_the_body(hub: Hub) -> None:
    columns = set(MondayWebhookReceipt.__table__.columns.keys())
    assert columns == {"id", "received_at", "board_id", "item_id", "event_type", "body_sha256", "outcome", "request_id"}


def test_access_log_hides_the_path_token() -> None:
    record = logging.LogRecord(
        "uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "POST", f"/webhooks/monday/{PATH_TOKEN}", "1.1", 200), None,
    )
    assert RedactWebhookToken().filter(record)
    assert PATH_TOKEN not in record.getMessage()
    assert "/webhooks/monday/<redacted>" in record.getMessage()


def test_no_write_without_room_for_its_result(hub: Hub, monday: FakeMonday) -> None:
    async def down(*args):
        raise MondayError("Monday returned HTTP 503.")

    monday.list_items = down
    receipt = hub.submit("hamilton", write_request())
    del monday.list_items
    with session_scope() as session:
        session.get(AgentEvent, receipt["event_id"]).message_count = EVENT_MESSAGE_CAP

    hub.advance(minutes=15)
    hub.dispatch()

    assert "create_item" not in monday.calls
    delivery = deliveries(receipt["request_id"])[("system:monday", "primary")]
    assert (delivery["state"], delivery["error_code"]) == ("dead", "event_full")
