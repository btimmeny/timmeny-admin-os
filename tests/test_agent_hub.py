"""The agent hub's denial matrix and the five required synthetic scenarios.

Every record is synthetic. Row ids follow
.sdlc/feature/01-agent-api-contract/denial-test-matrix.md.
"""

import asyncio
import logging

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest

from fastapi.testclient import TestClient
from sqlalchemy import select

import main
from adminos.adapters.outbound import DeliveryJob
from adminos.adapters.outbound.doorbell_email import DoorbellError, DoorbellRejected
from adminos.db.engine import session_scope
from adminos.db.models import AgentDelivery, AgentEvent, AgentMessage, AgentPrincipal
from adminos.domain import agent_messages
from adminos.domain.agent_dispatch import SweepCounts, run_job, sweep
from adminos.domain.agent_routes import load_route_table
from agent_hub_support import (
    API_KEY,
    CANARY,
    EMMA_ADDRESS,
    H1_INTENT,
    NOW,
    TOK_HAMILTON_RO,
    TOK_REVOKED,
    TOKENS,
    UNKNOWN_REQUEST_ID,
    Hub,
    ack,
    cancel,
    deliveries,
    denials,
    event_status,
    fresh,
    h1,
    iso,
    message_state,
    reply,
    start_hub,
    stop_hub,
    table_counts,
    written_rows,
)


@pytest.fixture
def hub(tmp_path, monkeypatch) -> Iterator[Hub]:
    yield start_hub(tmp_path, monkeypatch)
    stop_hub()


def assert_refused(response: Any, status: int, code: str) -> None:
    assert response.status_code == status, response.json()
    assert response.json()["error"]["code"] == code


def assert_nothing_written(hub: Hub, before: dict[str, int], emails: int = 0) -> None:
    assert written_rows() == before
    assert len(hub.doorbell.sent) == emails


# The five required synthetic scenarios ---------------------------------------------------


def test_scenario_success_handoff_is_delivered_answered_and_seen_by_hamilton(hub: Hub) -> None:
    receipt = hub.submit("becket", h1())
    request_id = receipt["request_id"]

    assert receipt["state"] == "accepted"
    assert receipt["orchestrator"] == "hamilton"
    assert receipt["duplicate"] is False
    assert [to for to, _, _ in hub.doorbell.sent] == [EMMA_ADDRESS]
    assert [item["request_id"] for item in hub.inbox("emma")["items"]] == [request_id]

    copies = hub.inbox("hamilton")["items"]
    assert [(item["request_id"], item["delivery_role"]) for item in copies] == [
        (request_id, "orchestrator_copy")
    ]

    fetched = hub.fetch("emma", request_id)
    assert fetched.status_code == 200
    assert fetched.json()["payload"]["intent"] == H1_INTENT
    assert message_state(request_id) == "delivered"

    hub.submit("emma", ack(request_id))
    assert message_state(request_id) == "acknowledged"
    hub.submit("emma", reply(request_id))
    assert message_state(request_id) == "replied"
    assert event_status(receipt["event_id"]) == "resolved"


def test_scenario_denied_routing_writes_only_a_denial(hub: Hub) -> None:
    before = written_rows()

    denied = hub.post("becket", fresh("request", "becket", "devin", "engineering.request"))
    hub.set_gate(False)
    gated = hub.post("hamilton", fresh("handoff", "hamilton", "emma", "family.handoff"))

    assert_refused(denied, 403, "route_denied")
    assert_refused(gated, 403, "route_gated")
    assert_nothing_written(hub, before)
    assert [row["reason_code"] for row in denials()] == ["route_denied", "route_gated"]


def test_scenario_duplicate_delivery_returns_the_original_receipt(hub: Hub) -> None:
    first = hub.post("becket", h1())
    rows = written_rows()
    second = hub.post("becket", h1())

    assert first.status_code == 202
    assert second.status_code == 200
    assert second.json()["duplicate"] is True
    assert second.json()["request_id"] == first.json()["request_id"]
    assert written_rows() == rows
    assert len(hub.doorbell.sent) == 1


def test_scenario_expired_work_is_neither_fetched_nor_answered(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    event_id = hub.fetch("becket", request_id).json()["event_id"]
    hub.advance(days=2, seconds=1)

    assert_refused(hub.fetch("emma", request_id), 410, "expired")
    late_reply = reply(request_id, expires_at=iso(hub.now + timedelta(days=1)))
    assert_refused(hub.post("emma", late_reply), 410, "parent_expired")
    assert hub.dispatch().json()["expired"] == 1
    assert message_state(request_id) == "expired"
    assert deliveries(request_id)[("emma", "primary")]["state"] == "dead"
    assert event_status(event_id) == "expired"
    assert hub.inbox("emma")["items"] == []


def test_scenario_silent_missed_pickup_is_flagged_to_sender_and_hamilton(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    assert deliveries(request_id)[("emma", "primary")]["state"] == "notified"

    hub.advance(minutes=119)
    assert hub.dispatch().json()["pickup_missed"] == 0
    assert hub.inbox("becket")["delivery_alerts"] == []

    hub.advance(minutes=1)
    assert hub.dispatch().json()["pickup_missed"] == 1
    assert hub.dispatch().json()["pickup_missed"] == 0

    for watcher in ("becket", "hamilton"):
        alerts = hub.inbox(watcher)["delivery_alerts"]
        assert [(alert["request_id"], alert["reason"]) for alert in alerts] == [
            (request_id, "pickup_missed")
        ]
    assert hub.inbox("devin")["delivery_alerts"] == []
    event_id = hub.fetch("becket", request_id).json()["event_id"]
    timeline = hub.get("hamilton", f"/agent/v1/events/{event_id}").json()
    flags = {d["role"]: d["pickup_missed"] for d in timeline["messages"][0]["deliveries"]}
    assert flags == {"primary": True, "orchestrator_copy": False}
    assert message_state(request_id) == "accepted"

    assert hub.fetch("emma", request_id).status_code == 200
    assert hub.inbox("becket")["delivery_alerts"] == []


def test_scenario_silent_missed_pickup_counts_from_the_deadline_when_sooner(hub: Hub) -> None:
    request_id = hub.h1_accepted(deadline=iso(NOW + timedelta(minutes=30)))

    hub.advance(minutes=31)

    assert hub.dispatch().json()["pickup_missed"] == 1
    assert hub.inbox("becket")["delivery_alerts"][0]["request_id"] == request_id


def test_scenario_dead_delivery_is_reported_without_waiting(hub: Hub, monkeypatch) -> None:
    monkeypatch.delenv("EMMA_MAIL_ADDRESS")
    request_id = hub.h1_accepted()

    alerts = hub.inbox("becket")["delivery_alerts"]

    assert [(alert["request_id"], alert["reason"], alert["error_code"]) for alert in alerts] == [
        (request_id, "delivery_dead", "not_configured")
    ]


# Authentication — AU ----------------------------------------------------------------------


def test_au01_missing_token(hub: Hub) -> None:
    before = written_rows()
    assert_refused(hub.post(None, h1()), 401, "missing_token")
    assert_nothing_written(hub, before)
    assert [row["reason_code"] for row in denials()] == ["missing_token"]


def test_au02_wrong_scheme(hub: Hub) -> None:
    response = hub.client.post(
        "/agent/v1/messages", json=h1(), headers={"Authorization": f"Basic {TOKENS['becket']}"}
    )
    assert_refused(response, 401, "missing_token")


def test_au03_tampered_token(hub: Hub) -> None:
    tampered = TOKENS["becket"][:-1] + "1"
    assert_refused(hub.post(None, h1(), token=tampered), 401, "invalid_token")
    assert denials()[-1]["principal"] is None
    assert denials()[-1]["claimed_sender"] == "becket"


def test_au04_revoked_token(hub: Hub) -> None:
    assert_refused(hub.post(None, h1(), token=TOK_REVOKED), 401, "invalid_token")


def test_au05_api_key_is_not_an_agent_token(hub: Hub) -> None:
    assert_refused(hub.post(None, h1(), token=API_KEY), 401, "invalid_token")


def test_au06_agent_token_is_not_an_api_key(hub: Hub) -> None:
    response = hub.client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={"X-API-Key": TOKENS["hamilton"]},
    )
    assert response.status_code == 401


def test_au07_disabled_principal(hub: Hub) -> None:
    with session_scope() as session:
        session.get(AgentPrincipal, "emma").enabled = False
    response = hub.post("emma", fresh("notice", "emma", "becket", "family.coordination"))
    assert_refused(response, 403, "principal_disabled")


def test_au08_hub_off_refuses_without_a_denial(hub: Hub, monkeypatch) -> None:
    monkeypatch.delenv("AGENT_HUB_ENABLED")
    assert_refused(hub.post("becket", h1()), 503, "hub_disabled")
    assert_refused(hub.fetch("emma", UNKNOWN_REQUEST_ID), 503, "hub_disabled")
    assert_refused(hub.dispatch(), 503, "hub_disabled")
    assert denials() == []


def test_au_c1_control(hub: Hub) -> None:
    assert hub.submit("becket", h1())["state"] == "accepted"


def test_rate_limit_refuses_without_a_denial(hub: Hub) -> None:
    for _ in range(agent_messages.RATE_LIMIT_PER_MINUTE):
        hub.submit("becket", fresh("notice", "becket", "hamilton", "family.coordination"))
    response = hub.post("becket", fresh("notice", "becket", "hamilton", "family.coordination"))
    assert_refused(response, 429, "rate_limited")
    assert denials() == []


# Unauthorized sender and disallowed route — RO ------------------------------------------------


RO_CASES = [
    ("RO-01", "devin", lambda: h1(), True, 403, "sender_mismatch"),
    (
        "RO-02",
        "hamilton",
        lambda: fresh("notice", "system:monday", "hamilton", "monday.todo"),
        True,
        403,
        "sender_mismatch",
    ),
    ("RO-03", "becket", lambda: fresh("request", "becket", "devin", "engineering.request"), True, 403, "route_denied"),
    ("RO-04", "devin", lambda: fresh("notice", "devin", "emma", "family.coordination"), True, 403, "route_denied"),
    ("RO-05", "devin", lambda: fresh("request", "devin", "hamilton", "engineering.request"), True, 403, "route_denied"),
    (
        "RO-06",
        "becket",
        lambda: fresh(
            "request",
            "becket",
            "system:monday",
            "monday.todo",
            payload={"kind": "monday.create_item", "board": "todo", "title": "SYNTHETIC"},
        ),
        True,
        403,
        "route_denied",
    ),
    ("RO-07", "emma", lambda: fresh("notice", "emma", "emma", "family.coordination"), True, 403, "route_denied"),
    ("RO-08", "becket", lambda: h1(recipient="brian"), True, 422, "schema_invalid"),
    ("RO-09", "hamilton", lambda: fresh("request", "hamilton", "devin", "family.handoff"), True, 403, "scope_denied"),
    (
        "RO-10",
        "hamilton",
        lambda: fresh("request", "hamilton", "devin", "engineering.request", "household"),
        True,
        403,
        "classification_denied",
    ),
    (
        "RO-11",
        "hamilton",
        lambda: fresh("notice", "hamilton", "system:pilot", "pilot.synthetic", "household"),
        True,
        403,
        "classification_denied",
    ),
    ("RO-12", "hamilton", lambda: fresh("handoff", "hamilton", "emma", "family.handoff"), False, 403, "route_gated"),
    ("RO-14", "hamilton", lambda: fresh("notice", "hamilton", "system:pilot_denied", "pilot.synthetic"), False, 403, "route_gated"),
    ("RO-15", "hamilton", lambda: fresh("notice", "hamilton", "system:pilot_denied", "pilot.synthetic"), True, 403, "route_gated"),
    ("RO-16", "becket", lambda: fresh("notice", "becket", "system:pilot_denied", "pilot.synthetic"), True, 403, "route_denied"),
]


@pytest.mark.parametrize(
    ("case", "agent", "build", "gate", "status", "code"), RO_CASES, ids=[case[0] for case in RO_CASES]
)
def test_ro_refusals_write_nothing(hub: Hub, case, agent, build, gate, status, code) -> None:
    hub.set_gate(gate)
    before = written_rows()
    assert_refused(hub.post(agent, build()), status, code)
    assert_nothing_written(hub, before)
    assert denials()[-1]["reason_code"] == code


def test_ro13_pilot_route_is_not_gated_and_the_sink_delivers(hub: Hub) -> None:
    hub.set_gate(False)
    receipt = hub.submit("hamilton", fresh("notice", "hamilton", "system:pilot", "pilot.synthetic"))

    assert receipt["orchestrator"] is None
    assert message_state(receipt["request_id"]) == "delivered"
    assert deliveries(receipt["request_id"])[("system:pilot", "primary")]["state"] == "fetched"
    assert event_status(receipt["event_id"]) == "resolved"


def test_ro_c1_hamilton_to_devin_is_pulled(hub: Hub) -> None:
    receipt = hub.submit("hamilton", fresh("request", "hamilton", "devin", "engineering.request"))
    delivery = deliveries(receipt["request_id"])[("devin", "primary")]
    assert (delivery["adapter"], delivery["state"]) == ("pull", "notified")
    assert hub.doorbell.sent == []


def test_explicit_denials_from_route_permissions_hold(hub: Hub) -> None:
    table = load_route_table()
    for sender, recipient in [
        ("becket", "devin"),
        ("emma", "devin"),
        ("devin", "becket"),
        ("devin", "emma"),
        ("becket", "system:monday"),
        ("emma", "system:monday"),
        ("becket", "system:pilot"),
        ("emma", "system:pilot"),
        ("devin", "system:pilot"),
    ]:
        for message_type in ("request", "handoff", "reply", "ack", "notice", "cancel"):
            refused = table.authorize(sender, recipient, message_type, "pilot.synthetic", "synthetic")
            assert refused is not None and refused.code == "route_denied"
    assert table.authorize("devin", "hamilton", "request", "engineering.request", "synthetic").code == (
        "route_denied"
    )


# Deadline and expiry — DL ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"expires_at": iso(NOW - timedelta(seconds=1))}, "expired_on_arrival"),
        ({"expires_at": iso(NOW + timedelta(days=7, seconds=1))}, "expiry_too_far"),
        ({"deadline": iso(NOW + timedelta(days=2, minutes=1))}, "deadline_after_expiry"),
    ],
    ids=["DL-01", "DL-02", "DL-03"],
)
def test_dl_time_window(hub: Hub, overrides, code) -> None:
    before = written_rows()
    assert_refused(hub.post("becket", h1(**overrides)), 422, code)
    assert_nothing_written(hub, before)


def test_dl04_reply_to_expired_parent(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    hub.advance(days=2, seconds=1)
    response = hub.post("emma", reply(request_id, expires_at=iso(hub.now + timedelta(days=1))))
    assert_refused(response, 410, "parent_expired")


def test_dl05_fetch_after_expiry(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    hub.advance(days=2, seconds=1)
    assert_refused(hub.fetch("emma", request_id), 410, "expired")
    hub.dispatch()
    assert message_state(request_id) == "expired"


def test_dl06_sweep_expires_and_sends_nothing(hub: Hub, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "false")
    request_id = hub.h1_accepted()
    event_id = hub.fetch("becket", request_id).json()["event_id"]
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "true")
    hub.advance(days=2, seconds=1)

    hub.dispatch()

    assert message_state(request_id) == "expired"
    assert deliveries(request_id)[("emma", "primary")]["state"] == "dead"
    assert event_status(event_id) == "expired"
    assert hub.doorbell.calls == 0


def test_dl07_deadline_passing_is_not_expiry(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    hub.advance(days=1, seconds=1)
    hub.dispatch()

    assert message_state(request_id) == "accepted"
    assert hub.inbox("emma")["items"][0]["overdue"] is True
    assert hub.fetch("emma", request_id).status_code == 200
    assert hub.post("emma", reply(request_id)).status_code == 202


def test_dl_c1_seven_days_exactly(hub: Hub) -> None:
    assert hub.post("becket", h1(expires_at=iso(NOW + timedelta(days=7)))).status_code == 202


# Duplicate dedupe_key — DU -----------------------------------------------------------------------


def test_du02_conflict(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    changed = h1()
    changed["payload"]["body"] = "SYNTHETIC: something else"
    assert_refused(hub.post("becket", changed), 409, "dedupe_conflict")
    assert hub.fetch("becket", request_id).json()["payload"]["body"].startswith("SYNTHETIC record")


def test_du03_keys_are_per_sender(hub: Hub) -> None:
    hub.h1_accepted()
    envelope = fresh("notice", "emma", "becket", "family.coordination", dedupe_key="becket:handoff:synthetic-0001")
    assert hub.post("emma", envelope).status_code == 202


def test_du04_concurrent_replay_lands_on_the_unique_constraint(hub: Hub, monkeypatch) -> None:
    first = hub.post("becket", h1())
    real_scalar = agent_messages.Session.scalar
    raced = {"done": False}

    def lose_the_race(self, statement, *args, **kwargs):
        if not raced["done"] and "dedupe_key" in str(statement):
            raced["done"] = True
            return None
        return real_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(agent_messages.Session, "scalar", lose_the_race)
    second = hub.post("becket", h1())

    assert raced["done"]
    assert first.status_code == 202
    assert second.status_code == 200 and second.json()["duplicate"] is True
    assert table_counts()["agent_messages"] == 1


def test_du05_bad_key(hub: Hub) -> None:
    assert_refused(hub.post("becket", h1(dedupe_key="short")), 422, "schema_invalid")


# Hop limit — HP ---------------------------------------------------------------------------------


def set_hop_count(request_id: str, hop_count: int) -> None:
    with session_scope() as session:
        session.get(AgentMessage, request_id).hop_count = hop_count


def test_hp01_hop_limit(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    set_hop_count(request_id, 6)
    before = written_rows()
    assert_refused(hub.post("emma", reply(request_id)), 422, "hop_limit_exceeded")
    assert_nothing_written(hub, before, emails=1)


def test_hp02_client_hop_count_must_match(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    assert_refused(hub.post("emma", reply(request_id, hop_count=0)), 422, "hop_count_mismatch")


def test_hp03_event_message_cap(hub: Hub) -> None:
    receipt = hub.submit("becket", h1())
    with session_scope() as session:
        session.get(AgentEvent, receipt["event_id"]).message_count = agent_messages.EVENT_MESSAGE_CAP
    envelope = fresh("notice", "becket", "emma", "family.handoff", event_id=receipt["event_id"])
    assert_refused(hub.post("becket", envelope), 429, "event_message_cap")
    assert denials() == []


def test_hp_c1_child_of_hop_five(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    set_hop_count(request_id, 5)
    assert hub.submit("emma", reply(request_id))["hop_count"] == 6


# Threading and state transitions — ST --------------------------------------------------------


def test_st01_ack_before_fetch(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    assert_refused(hub.post("emma", ack(request_id)), 409, "invalid_state_transition")


def test_st02_reply_after_reply(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    hub.submit("emma", reply(request_id))
    assert_refused(hub.post("emma", reply(request_id)), 409, "event_closed")


def test_st02_reply_after_reply_in_an_open_event(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    other = hub.submit("becket", fresh("request", "becket", "emma", "family.handoff", event_id=hub.fetch("becket", request_id).json()["event_id"]))
    hub.submit("emma", reply(request_id))
    assert message_state(other["request_id"]) == "accepted"
    assert_refused(hub.post("emma", reply(request_id)), 409, "invalid_state_transition")


def test_st03_cancel_after_reply(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    event_id = hub.fetch("becket", request_id).json()["event_id"]
    hub.submit("becket", fresh("request", "becket", "emma", "family.handoff", event_id=event_id))
    hub.submit("emma", reply(request_id))
    assert_refused(hub.post("becket", cancel(request_id)), 409, "invalid_state_transition")


def test_st04_ack_after_cancel(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    event_id = hub.fetch("becket", request_id).json()["event_id"]
    hub.submit("becket", fresh("request", "becket", "emma", "family.handoff", event_id=event_id))
    with session_scope() as session:
        session.get(AgentMessage, request_id).state = "cancelled"
    assert_refused(hub.post("emma", ack(request_id)), 409, "invalid_state_transition")


def test_st05_reply_to_an_ack(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    ack_id = hub.submit("emma", ack(request_id))["request_id"]
    response = hub.post("becket", reply(ack_id, sender="becket", recipient="emma"))
    assert_refused(response, 422, "reply_to_non_replyable")


def test_st06_reply_to_a_notice(hub: Hub) -> None:
    notice_id = hub.submit("becket", fresh("notice", "becket", "emma", "family.handoff"))["request_id"]
    assert_refused(hub.post("emma", reply(notice_id)), 422, "reply_to_non_replyable")


def test_st07_ack_without_reply_ref(hub: Hub) -> None:
    envelope = ack(UNKNOWN_REQUEST_ID)
    envelope.pop("reply_ref")
    assert_refused(hub.post("emma", envelope), 422, "schema_invalid")


def test_st08_handoff_with_reply_ref(hub: Hub) -> None:
    assert_refused(hub.post("becket", h1(reply_ref=UNKNOWN_REQUEST_ID)), 422, "schema_invalid")


def test_st09_unknown_parent(hub: Hub) -> None:
    assert_refused(hub.post("emma", reply(UNKNOWN_REQUEST_ID)), 404, "reply_ref_not_found")


def test_st10_not_party_to_parent(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    response = hub.post("hamilton", reply(request_id, sender="hamilton", recipient="becket"))
    assert_refused(response, 403, "not_party_to_parent")


def test_st11_wrong_reply_recipient(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    assert_refused(hub.post("emma", reply(request_id, recipient="hamilton")), 422, "recipient_mismatch")


def test_st12_event_mismatch(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    other = hub.submit("becket", fresh("request", "becket", "hamilton", "family.handoff"))
    response = hub.post("emma", reply(request_id, event_id=other["event_id"]))
    assert_refused(response, 422, "event_mismatch")


def test_st13_closed_event(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    event_id = hub.submit("emma", reply(request_id))["event_id"]
    assert event_status(event_id) == "resolved"
    envelope = fresh("notice", "becket", "emma", "family.handoff", event_id=event_id)
    assert_refused(hub.post("becket", envelope), 409, "event_closed")


def test_st14_payload_kind_mismatch(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    envelope = ack(request_id)
    envelope["payload"] = {"kind": "reply", "outcome": "done", "body": "SYNTHETIC"}
    assert_refused(hub.post("emma", envelope), 422, "schema_invalid")


def test_st_c1_ack_then_reply_resolves_the_event(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    assert hub.post("emma", ack(request_id)).status_code == 202
    assert message_state(request_id) == "acknowledged"
    event_id = hub.submit("emma", reply(request_id))["event_id"]
    assert message_state(request_id) == "replied"
    assert event_status(event_id) == "resolved"


def test_st_c2_orchestrator_cancel(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    receipt = hub.submit("hamilton", cancel(request_id, sender="hamilton"))
    assert message_state(request_id) == "cancelled"
    assert event_status(receipt["event_id"]) == "cancelled"


def test_rejecting_ack_closes_the_request(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    event_id = hub.submit("emma", ack(request_id, status="rejected"))["event_id"]
    assert message_state(request_id) == "rejected"
    assert event_status(event_id) == "resolved"


# Orchestrator — OR --------------------------------------------------------------------------------


def test_or01_family_message_copies_hamilton(hub: Hub) -> None:
    receipt = hub.submit("becket", h1())
    rows = deliveries(receipt["request_id"])
    assert set(rows) == {("emma", "primary"), ("hamilton", "orchestrator_copy")}
    assert rows[("emma", "primary")]["adapter"] == "doorbell_email"
    assert rows[("hamilton", "orchestrator_copy")]["adapter"] == "pull"
    assert receipt["orchestrator"] == "hamilton"
    with session_scope() as session:
        assert session.get(AgentEvent, receipt["event_id"]).orchestrator_agent_id == "hamilton"


def test_or02_reply_is_copied_too(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    receipt = hub.submit("emma", reply(request_id))
    assert ("hamilton", "orchestrator_copy") in deliveries(receipt["request_id"])


@pytest.mark.parametrize(
    ("agent", "build"),
    [
        ("hamilton", lambda: fresh("handoff", "hamilton", "emma", "family.handoff")),
        ("becket", lambda: fresh("request", "becket", "hamilton", "family.coordination")),
        ("hamilton", lambda: fresh("request", "hamilton", "devin", "engineering.request")),
    ],
    ids=["OR-03", "OR-04", "OR-05"],
)
def test_or_no_copy_when_hamilton_is_a_party_or_not_orchestrating(hub: Hub, agent, build) -> None:
    receipt = hub.submit(agent, build())
    assert [role for _, role in deliveries(receipt["request_id"])] == ["primary"]


def test_or06_copy_is_in_the_same_transaction(hub: Hub, monkeypatch) -> None:
    def fail(*args, **kwargs):
        raise RuntimeError("SYNTHETIC: primary delivery insert failed")

    monkeypatch.setattr(agent_messages, "build_primary_delivery", fail)
    client = TestClient(main.app, raise_server_exceptions=False)
    response = client.post(
        "/agent/v1/messages", json=h1(), headers={"Authorization": f"Bearer {TOKENS['becket']}"}
    )

    assert response.status_code == 500
    assert written_rows() == {
        "agent_messages": 0,
        "agent_deliveries": 0,
        "agent_events": 0,
        "agent_message_transitions": 0,
    }


def test_or07_hamilton_cannot_ack_a_copy(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    response = hub.post("hamilton", ack(request_id, sender="hamilton", recipient="becket"))
    assert_refused(response, 403, "not_party_to_parent")


def test_or08_copy_fetch_does_not_deliver(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    fetched = hub.fetch("hamilton", request_id)
    assert fetched.status_code == 200
    assert fetched.json()["delivery_role"] == "orchestrator_copy"
    assert deliveries(request_id)[("hamilton", "orchestrator_copy")]["state"] == "fetched"
    assert message_state(request_id) == "accepted"


def test_or09_sender_cannot_suppress_the_copy(hub: Hub) -> None:
    assert_refused(hub.post("becket", h1(orchestrator=None)), 422, "schema_invalid")


def test_or10_hamilton_sees_the_timeline(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    event_id = hub.submit("emma", reply(request_id))["event_id"]
    response = hub.get("hamilton", f"/agent/v1/events/{event_id}")
    assert response.status_code == 200
    assert [message["message_type"] for message in response.json()["messages"]] == ["handoff", "reply"]
    assert all("body" not in message["payload"] for message in response.json()["messages"])


# Fetch and visibility — FE ------------------------------------------------------------------


def test_fe01_recipient_fetch_delivers(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    assert hub.fetch("emma", request_id).status_code == 200
    assert message_state(request_id) == "delivered"
    assert deliveries(request_id)[("emma", "primary")]["state"] == "fetched"


def test_fe02_sender_fetch_changes_nothing(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    assert hub.fetch("becket", request_id).status_code == 200
    assert message_state(request_id) == "accepted"


def test_fe03_stranger_fetch_is_not_found(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    assert_refused(hub.fetch("devin", request_id), 404, "not_found")


def test_fe04_forged_doorbell(hub: Hub) -> None:
    assert_refused(hub.fetch("emma", UNKNOWN_REQUEST_ID), 404, "not_found")


def test_fe05_inbox_has_no_bodies(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    items = hub.inbox("emma")["items"]
    assert [item["request_id"] for item in items] == [request_id]
    assert "body" not in items[0]["payload"]
    assert items[0]["payload"]["intent"] == H1_INTENT


def test_fe05_inbox_can_leave_out_copies(hub: Hub) -> None:
    hub.h1_accepted()
    assert hub.inbox("hamilton", include_copies="false")["items"] == []


def test_fe06_stranger_event_read(hub: Hub) -> None:
    event_id = hub.submit("becket", h1())["event_id"]
    assert_refused(hub.get("devin", f"/agent/v1/events/{event_id}"), 404, "not_found")


# Dispatcher and doorbell — DS, DB ------------------------------------------------------------


def test_db01_no_content_in_email(hub: Hub) -> None:
    receipt = hub.submit("becket", h1())
    [(to, subject, body)] = hub.doorbell.sent
    assert to == EMMA_ADDRESS
    assert receipt["request_id"] in subject and receipt["request_id"] in body
    for leaked in (CANARY, H1_INTENT, "becket", receipt["event_id"], "family.handoff", "handoff"):
        assert leaked not in subject and leaked not in body


def test_db02_template_is_constant(hub: Hub) -> None:
    handoff_id = hub.h1_delivered()
    ack_id = hub.submit("emma", ack(handoff_id))["request_id"]
    (_, first_subject, first_body), (to, second_subject, second_body) = hub.doorbell.sent
    assert to == "becket@muse.ai"
    assert first_subject.replace(handoff_id, "X") == second_subject.replace(ack_id, "X")
    assert first_body.replace(handoff_id, "X") == second_body.replace(ack_id, "X")


def test_db03_doorbell_does_not_deliver(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    assert message_state(request_id) == "accepted"
    assert deliveries(request_id)[("emma", "primary")]["state"] == "notified"


def test_db04_mail_disabled_waits_and_retries(hub: Hub, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "false")
    request_id = hub.h1_accepted()
    delivery = deliveries(request_id)[("emma", "primary")]
    assert (delivery["state"], delivery["error_code"], delivery["attempts"]) == ("failed", "mail_disabled", 0)
    assert delivery["next_attempt_at"] == NOW + timedelta(minutes=15)
    assert hub.doorbell.calls == 0
    assert [item["request_id"] for item in hub.inbox("emma")["items"]] == [request_id]

    monkeypatch.setenv("AGENT_MAIL_ENABLED", "true")
    hub.advance(minutes=15)
    hub.dispatch()
    assert deliveries(request_id)[("emma", "primary")]["state"] == "notified"
    assert len(hub.doorbell.sent) == 1


def test_db05_emma_unconfigured_still_polls(hub: Hub, monkeypatch) -> None:
    monkeypatch.delenv("EMMA_MAIL_ADDRESS")
    request_id = hub.h1_accepted()
    delivery = deliveries(request_id)[("emma", "primary")]
    assert (delivery["state"], delivery["error_code"]) == ("dead", "not_configured")
    assert [item["request_id"] for item in hub.inbox("emma")["items"]] == [request_id]
    assert hub.fetch("emma", request_id).status_code == 200
    assert message_state(request_id) == "delivered"


def test_db06_gmail_outage_backs_off_then_dies(hub: Hub) -> None:
    hub.doorbell.failures = [DoorbellError("SYNTHETIC 503")] * 3
    request_id = hub.h1_accepted()
    delivery = deliveries(request_id)[("emma", "primary")]
    assert (delivery["state"], delivery["next_attempt_at"]) == ("failed", NOW + timedelta(minutes=15))

    hub.advance(minutes=15)
    hub.dispatch()
    delivery = deliveries(request_id)[("emma", "primary")]
    assert (delivery["state"], delivery["next_attempt_at"]) == ("failed", hub.now + timedelta(minutes=60))

    hub.advance(minutes=60)
    hub.dispatch()
    delivery = deliveries(request_id)[("emma", "primary")]
    assert (delivery["state"], delivery["attempts"]) == ("dead", 3)
    assert hub.doorbell.calls == 3


def test_db07_gmail_rejection_is_final(hub: Hub) -> None:
    hub.doorbell.failures = [DoorbellRejected("SYNTHETIC 400")]
    request_id = hub.h1_accepted()
    delivery = deliveries(request_id)[("emma", "primary")]
    assert (delivery["state"], delivery["error_code"]) == ("dead", "gmail_rejected")
    hub.advance(hours=2)
    hub.dispatch()
    assert hub.doorbell.calls == 1


def test_db08_never_after_expiry(hub: Hub) -> None:
    hub.doorbell.failures = [DoorbellError("SYNTHETIC 503")]
    request_id = hub.h1_accepted(expires_at=iso(NOW + timedelta(minutes=10)), deadline=iso(NOW + timedelta(minutes=5)))
    hub.advance(minutes=15)
    hub.dispatch()
    assert deliveries(request_id)[("emma", "primary")]["state"] == "dead"
    assert hub.doorbell.calls == 1


def test_ds01_sweep_needs_the_dispatch_key(hub: Hub, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "false")
    request_id = hub.h1_accepted()
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "true")
    hub.advance(minutes=15)

    assert_refused(hub.dispatch(None), 401, "invalid_dispatch_key")
    assert_refused(hub.dispatch("wrong"), 401, "invalid_dispatch_key")
    assert_refused(hub.get("hamilton", "/agent/v1/inbox") and hub.client.post(
        "/agent/v1/dispatch", headers={"Authorization": f"Bearer {TOKENS['hamilton']}"}
    ), 401, "invalid_dispatch_key")
    assert deliveries(request_id)[("emma", "primary")]["state"] == "failed"
    assert hub.doorbell.calls == 0


def test_ds02_concurrent_sweeps_attempt_each_delivery_once(hub: Hub, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "false")
    request_ids = [hub.submit("becket", fresh("handoff", "becket", "emma", "family.handoff"))["request_id"] for _ in range(3)]
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "true")
    hub.advance(minutes=15)
    table = load_route_table()

    async def two_sweeps():
        return await asyncio.gather(sweep(table), sweep(table))

    first, second = asyncio.run(two_sweeps())

    assert hub.doorbell.calls == 3
    assert first.attempted + second.attempted == 3
    assert {deliveries(request_id)[("emma", "primary")]["state"] for request_id in request_ids} == {"notified"}


def test_ds03_logs_carry_no_payload_or_token(hub: Hub, caplog) -> None:
    caplog.set_level(logging.DEBUG)
    request_id = hub.h1_accepted()
    hub.fetch("emma", request_id)
    hub.submit("emma", reply(request_id))
    hub.post("devin", h1())
    hub.dispatch()

    assert "request_id=" in caplog.text
    for secret in (CANARY, H1_INTENT, "SYNTHETIC: noted", *TOKENS.values()):
        assert secret not in caplog.text


# Retention (Q2 default) ------------------------------------------------------------------------


def test_payloads_are_redacted_ninety_days_after_close(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    hub.submit("emma", reply(request_id))
    with session_scope() as session:
        digest = session.get(AgentMessage, request_id).payload_sha256

    hub.advance(days=89)
    assert hub.dispatch().json()["redacted"] == 0
    hub.advance(days=1)
    assert hub.dispatch().json()["redacted"] == 2

    with session_scope() as session:
        message = session.get(AgentMessage, request_id)
        assert message.payload == {"kind": "handoff", "redacted": True, "response_required": True}
        assert message.payload_sha256 == digest


def test_transitions_are_audited(hub: Hub) -> None:
    request_id = hub.h1_delivered()
    hub.submit("emma", reply(request_id))
    with session_scope() as session:
        from adminos.db.models import AgentMessageTransition

        rows = session.scalars(
            select(AgentMessageTransition)
            .where(AgentMessageTransition.request_id == request_id)
            .order_by(AgentMessageTransition.id)
        ).all()
        assert [(row.from_state, row.to_state, row.actor) for row in rows] == [
            (None, "accepted", "becket"),
            ("accepted", "delivered", "emma"),
            ("delivered", "replied", "emma"),
        ]


# Review fixes ---------------------------------------------------------------------------------


def test_oversized_body_is_refused_before_it_is_read(hub: Hub) -> None:
    before = written_rows()
    response = hub.client.post(
        "/agent/v1/messages",
        content=b"x" * (64 * 1024 + 1),
        headers={"Authorization": f"Bearer {TOKENS['becket']}", "Content-Type": "application/json"},
    )
    assert_refused(response, 413, "payload_too_large")
    assert_nothing_written(hub, before)


def test_job_that_waited_past_expiry_is_not_sent(hub: Hub) -> None:
    hub.doorbell.failures = [DoorbellError("SYNTHETIC 503")]
    expires = NOW + timedelta(minutes=10)
    request_id = hub.h1_accepted(expires_at=iso(expires), deadline=iso(NOW + timedelta(minutes=5)))
    with session_scope() as session:
        delivery = session.scalar(
            select(AgentDelivery).where(AgentDelivery.request_id == request_id, AgentDelivery.role == "primary")
        )
        job = DeliveryJob(delivery.id, request_id, "emma", "primary", delivery.adapter, "handoff", expires, EMMA_ADDRESS)

    hub.advance(minutes=11)
    asyncio.run(run_job(job, SweepCounts()))

    assert hub.doorbell.calls == 1
    assert deliveries(request_id)[("emma", "primary")]["state"] == "dead"


def test_miss_is_flagged_when_expiry_lands_in_the_same_sweep(hub: Hub) -> None:
    request_id = hub.h1_accepted(
        deadline=iso(NOW + timedelta(minutes=30)), expires_at=iso(NOW + timedelta(minutes=40))
    )
    hub.advance(minutes=45)

    counts = hub.dispatch().json()

    assert (counts["pickup_missed"], counts["expired"]) == (1, 1)
    assert deliveries(request_id)[("emma", "primary")]["pickup_missed_at"] is not None


def test_ack_settles_a_handoff_that_asks_for_no_reply(hub: Hub) -> None:
    payload = dict(h1()["payload"], response_required=False)
    request_id = hub.submit("becket", h1(payload=payload))["request_id"]
    assert hub.fetch("emma", request_id).status_code == 200

    event_id = hub.submit("emma", ack(request_id))["event_id"]
    assert event_status(event_id) == "resolved"

    hub.advance(days=3)
    hub.dispatch()
    assert message_state(request_id) == "acknowledged"


def test_redaction_keeps_a_no_reply_handoff_settled(hub: Hub) -> None:
    payload = dict(h1()["payload"], response_required=False)
    request_id = hub.submit("becket", h1(payload=payload))["request_id"]
    hub.fetch("emma", request_id)
    hub.submit("emma", ack(request_id))

    hub.advance(days=91)
    assert hub.dispatch().json()["redacted"] >= 1
    hub.dispatch()
    assert message_state(request_id) == "acknowledged"


def test_event_expires_when_its_last_open_handoff_expires(hub: Hub) -> None:
    payload = dict(h1()["payload"], response_required=False)
    first = hub.submit("becket", h1(payload=payload))
    second = dict(h1(), event_id=first["event_id"], dedupe_key="becket:handoff:synthetic-0002")
    second_id = hub.submit("becket", second)["request_id"]
    hub.fetch("emma", first["request_id"])
    hub.submit("emma", ack(first["request_id"]))
    assert event_status(first["event_id"]) == "open"

    hub.advance(days=3)
    hub.dispatch()
    assert message_state(second_id) == "expired"
    assert event_status(first["event_id"]) == "expired"


def test_a_waiting_notice_keeps_the_event_open_past_a_handoff_expiry(hub: Hub) -> None:
    receipt = hub.submit("becket", h1())
    later = (NOW + timedelta(days=5)).isoformat().replace("+00:00", "Z")
    notice = fresh("notice", "becket", "emma", "family.handoff", event_id=receipt["event_id"], expires_at=later)
    hub.submit("becket", notice)

    hub.advance(days=3)
    hub.dispatch()
    assert message_state(receipt["request_id"]) == "expired"
    assert event_status(receipt["event_id"]) == "open"


def test_an_ack_after_another_handoff_lapsed_resolves_the_event(hub: Hub) -> None:
    first = hub.submit("becket", h1())
    later = (NOW + timedelta(days=5)).isoformat().replace("+00:00", "Z")
    payload = dict(h1()["payload"], response_required=False)
    second = h1(payload=payload, event_id=first["event_id"], dedupe_key="becket:handoff:synthetic-0003", expires_at=later)
    second_id = hub.submit("becket", second)["request_id"]

    hub.advance(days=3)
    hub.fetch("emma", second_id)
    hub.submit("emma", ack(second_id, expires_at=later))
    hub.dispatch()
    assert message_state(first["request_id"]) == "expired"
    assert event_status(first["event_id"]) == "resolved"


# Read-only tokens and the denial probe (PR #49) ------------------------------------------------


def test_au09_read_only_token_cannot_send(hub: Hub) -> None:
    before = written_rows()
    response = hub.post(None, fresh("notice", "hamilton", "system:pilot", "pilot.synthetic"), token=TOK_HAMILTON_RO)
    assert_refused(response, 403, "token_read_only")
    assert_nothing_written(hub, before)
    assert denials()[-1]["reason_code"] == "token_read_only"


def test_au10_read_only_token_can_read(hub: Hub, caplog) -> None:
    request_id = hub.h1_accepted()
    headers = {"Authorization": f"Bearer {TOK_HAMILTON_RO}"}
    with caplog.at_level(logging.INFO):
        inbox = hub.client.get("/agent/v1/inbox", params={"include_copies": "true"}, headers=headers)
        fetched = hub.client.get(f"/agent/v1/messages/{request_id}", headers=headers)
    assert (inbox.status_code, fetched.status_code) == (200, 200)
    assert deliveries(request_id)[("hamilton", "orchestrator_copy")]["state"] == "fetched"
    assert message_state(request_id) == "accepted"
    assert "principal=hamilton token_label=hamilton-bridge" in caplog.text


def test_au11_token_label_is_logged_and_the_token_is_not(hub: Hub, caplog) -> None:
    with caplog.at_level(logging.INFO):
        hub.submit("becket", h1())
        hub.post(None, fresh("notice", "hamilton", "system:pilot", "pilot.synthetic"), token=TOK_HAMILTON_RO)
    assert "principal=becket token_label=synthetic" in caplog.text
    assert "principal=hamilton token_label=hamilton-bridge" in caplog.text
    for secret in (TOKENS["becket"], TOK_HAMILTON_RO, "Bearer"):
        assert secret not in caplog.text


@pytest.mark.parametrize("path", ["/mcp", "/review/start"])
def test_as05_agent_bearer_is_refused_on_admin_surfaces(hub: Hub, path: str) -> None:
    response = hub.client.post(path, json={}, headers={"Authorization": f"Bearer {TOKENS['hamilton']}"})
    assert response.status_code == 401


def test_rt08_no_adapter_no_send(hub: Hub) -> None:
    request_id = hub.h1_accepted()
    calls = hub.doorbell.calls
    with session_scope() as session:
        probe = AgentDelivery(
            request_id=request_id,
            agent_id="system:pilot_denied",
            role="primary",
            adapter="none",
            state="pending",
            attempts=0,
            next_attempt_at=NOW,
        )
        session.add(probe)

    hub.dispatch()

    delivery = deliveries(request_id)[("system:pilot_denied", "primary")]
    assert (delivery["state"], delivery["error_code"]) == ("dead", "no_adapter")
    assert hub.doorbell.calls == calls
