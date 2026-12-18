"""The agent route file (RT) and the envelope schema (SC). All records are synthetic."""

import copy
import json
import re

from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

from fastapi.testclient import TestClient

import main
from adminos.domain.agent_envelope import EnvelopeInvalid, parse_envelope
from adminos.domain.agent_routes import RouteConfigError, load_route_table, parse_route_table


REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
SHIPPED_ROUTES = REPOSITORY_ROOT / "config" / "agent-routes.yaml"
CONTRACT_DIR = REPOSITORY_ROOT / ".sdlc/feature/01-agent-api-contract"
SCHEMA = json.loads((CONTRACT_DIR / "envelope.schema.json").read_text())


def shipped() -> dict[str, Any]:
    return yaml.safe_load(SHIPPED_ROUTES.read_text())


def test_rt01_shipped_file_loads() -> None:
    table = load_route_table(SHIPPED_ROUTES)
    ids = [route.route_id for route in table.routes]
    assert len(ids) == 12
    assert len(set(ids)) == 12
    assert table.gates == {"pilot_hamilton_write": False, "pilot_denied_probe": False}
    assert table.orchestrator_for("family.handoff") == "hamilton"
    assert table.orchestrator_for("engineering.request") is None


def test_rt01_shipped_file_matches_the_contract() -> None:
    assert shipped() == yaml.safe_load((CONTRACT_DIR / "agent-routes.yaml").read_text())


def test_rt02_unknown_principal_stops_startup(tmp_path, monkeypatch) -> None:
    document = shipped()
    document["routes"][0]["to"] = "brian"
    path = tmp_path / "agent-routes.yaml"
    path.write_text(yaml.safe_dump(document))
    monkeypatch.setenv("AGENT_HUB_ENABLED", "true")
    monkeypatch.setenv("AGENT_ROUTES_PATH", str(path))
    monkeypatch.delenv("DATABASE_URL", raising=False)

    with pytest.raises(RouteConfigError):
        parse_route_table(document)
    with pytest.raises(RouteConfigError):
        with TestClient(main.app):
            pass


def test_rt02_a_disabled_hub_does_not_read_the_file(tmp_path, monkeypatch) -> None:
    path = tmp_path / "agent-routes.yaml"
    path.write_text("not: [valid")
    monkeypatch.delenv("AGENT_HUB_ENABLED", raising=False)
    monkeypatch.setenv("AGENT_ROUTES_PATH", str(path))

    with TestClient(main.app) as client:
        assert client.get("/health").status_code == 200


def test_rt03_unknown_gate() -> None:
    document = shipped()
    document["routes"][0]["gate"] = "no_such_gate"
    with pytest.raises(RouteConfigError):
        parse_route_table(document)


def test_rt04_household_never_reaches_devin() -> None:
    document = shipped()
    document["scopes"]["engineering.request"]["classifications"].append("household")
    with pytest.raises(RouteConfigError):
        parse_route_table(document)


def test_rt04_no_family_scope_on_a_devin_route() -> None:
    document = shipped()
    document["routes"][6]["scopes"].append("family.handoff")
    with pytest.raises(RouteConfigError):
        parse_route_table(document)


def route(document: dict[str, Any], route_id: str) -> dict[str, Any]:
    return next(r for r in document["routes"] if r["id"] == route_id)


@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d["routes"].append(dict(d["routes"][0], id="R01")),
        lambda d: d["routes"].append(dict(d["routes"][0], id="R99")),
        lambda d: d["routes"][0].update({"message_types": ["shout"]}),
        lambda d: d["routes"][0].update({"scopes": ["family.gossip"]}),
        lambda d: d["routes"][0].update({"to": "hamilton"}),
        lambda d: d["scopes"]["family.handoff"].update({"orchestrator": "becket"}),
        lambda d: d["principals"]["becket"].update({"adapter": "carrier_pigeon"}),
        lambda d: d["principals"]["becket"].pop("address"),
        lambda d: d.update({"version": 2}),
        lambda d: d["gates"].update({"pilot_hamilton_write": "yes"}),
        lambda d: d["gates"].update({"pilot_denied_probe": True}),
        lambda d: d["routes"].append(dict(route(d, "R12"), id="R13", **{"from": "becket"})),
        lambda d: route(d, "R12").pop("gate"),
        lambda d: route(d, "R12").update({"gate": "pilot_hamilton_write"}),
        lambda d: d["principals"]["system:pilot_denied"].update({"adapter": "sink"}),
        lambda d: d["principals"]["devin"].update({"adapter": "none"}),
    ],
    ids=[
        "repeated-id",
        "repeated-pair",
        "unknown-type",
        "unknown-scope",
        "self-route",
        "family-not-hamilton",
        "unknown-adapter",
        "doorbell-without-address",
        "unknown-version",
        "gate-not-boolean",
        "rt06-probe-gate-on",
        "rt07-second-probe-route",
        "rt07-probe-route-ungated",
        "rt07-probe-route-other-gate",
        "rt07-probe-given-an-adapter",
        "rt07-adapter-none-elsewhere",
    ],
)
def test_loader_refuses_malformed_files(mutate) -> None:
    document = shipped()
    mutate(document)
    with pytest.raises(RouteConfigError):
        parse_route_table(document)


# Schema — SC -----------------------------------------------------------------------------


def examples() -> list[dict[str, Any]]:
    text = (CONTRACT_DIR / "message-envelope.md").read_text()
    section = text.split("## 5. Examples", 1)[1].split("## 6.", 1)[0]
    blocks = re.findall(r"```json\n(.*?)```", section, re.S)
    return [json.loads(block) for block in blocks]


def pydantic_accepts(envelope: dict[str, Any]) -> bool:
    try:
        parse_envelope(json.dumps(envelope).encode())
    except EnvelopeInvalid:
        return False
    return True


def schema_accepts(envelope: dict[str, Any]) -> bool:
    validator = jsonschema.Draft202012Validator(
        SCHEMA, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER
    )
    return validator.is_valid(envelope)


def test_sc01_examples_are_valid() -> None:
    found = examples()
    assert len(found) == 2
    for envelope in found:
        assert schema_accepts(envelope)
        assert pydantic_accepts(envelope)


def variants() -> list[tuple[str, dict[str, Any]]]:
    handoff, reply = examples()
    base_ack = dict(reply, message_type="ack", payload={"kind": "ack", "status": "received"})
    request = {k: v for k, v in handoff.items() if k != "payload"}
    request.update(message_type="request", payload={"kind": "request", "intent": "SYNTHETIC", "body": "SYNTHETIC"})
    notice = dict(request, message_type="notice", payload={"kind": "notice", "topic": "SYNTHETIC", "body": "x"})
    monday = dict(
        request,
        sender="hamilton",
        recipient="system:monday",
        scope="monday.todo",
        payload={"kind": "monday.create_item", "board": "todo", "title": "SYNTHETIC"},
    )
    update = dict(monday, payload={"kind": "monday.update_item", "board": "todo", "item_id": "123", "status": "Done"})
    cases: list[tuple[str, dict[str, Any]]] = [
        ("handoff", handoff),
        ("reply", reply),
        ("ack", base_ack),
        ("request", request),
        ("notice", notice),
        ("monday-create", monday),
        ("monday-update", update),
        ("cancel", dict(reply, message_type="cancel", payload={"kind": "cancel", "reason": "SYNTHETIC"})),
        ("hop", dict(handoff, hop_count=3)),
    ]

    def change(name: str, envelope: dict[str, Any], path: list[str], value: Any) -> None:
        mutated = copy.deepcopy(envelope)
        target = mutated
        for part in path[:-1]:
            target = target[part]
        if value is DELETE:
            target.pop(path[-1], None)
        else:
            target[path[-1]] = value
        cases.append((name, mutated))

    change("extra-top", handoff, ["orchestrator"], "hamilton")
    change("extra-payload", handoff, ["payload", "secret"], "x")
    change("bad-version", handoff, ["envelope_version"], "2.0")
    change("unknown-recipient", handoff, ["recipient"], "brian")
    change("bad-type", handoff, ["message_type"], "shout")
    change("bad-scope", handoff, ["scope"], "family.gossip")
    change("bad-class", handoff, ["data_classification"], "secret")
    change("short-key", handoff, ["dedupe_key"], "short")
    change("bad-key-chars", handoff, ["dedupe_key"], "has spaces in it")
    change("hop-too-big", handoff, ["hop_count"], 7)
    change("hop-negative", handoff, ["hop_count"], -1)
    change("hop-string", handoff, ["hop_count"], "1")
    change("hop-bool", handoff, ["hop_count"], True)
    change("no-expiry", handoff, ["expires_at"], DELETE)
    change("expiry-number", handoff, ["expires_at"], 1797624346)
    change("reply-without-ref", reply, ["reply_ref"], DELETE)
    change("handoff-with-ref", handoff, ["reply_ref"], "req_01JFSYNTH00000000000000001")
    change("bad-ref", reply, ["reply_ref"], "req_lowercase")
    change("bad-event", reply, ["event_id"], "evt_1")
    change("kind-mismatch", base_ack, ["payload"], {"kind": "reply", "outcome": "done", "body": "x"})
    change("rejected-no-reason", base_ack, ["payload", "status"], "rejected")
    change("empty-body", handoff, ["payload", "body"], "")
    change("long-intent", handoff, ["payload", "intent"], "x" * 201)
    change("not-brian", handoff, ["payload", "on_behalf_of"], "becket")
    change("bad-origin", handoff, ["payload", "origin"], "slack")
    change("bad-due", handoff, ["payload", "due_by"], "Friday")
    change("flag-string", handoff, ["payload", "response_required"], "true")
    change("null-due", handoff, ["payload", "due_by"], None)
    change("null-deadline", handoff, ["deadline"], None)
    change("monday-other-board", monday, ["payload", "board"], "other")
    change("monday-wrong-recipient", monday, ["recipient"], "becket")
    change("monday-wrong-scope", monday, ["scope"], "family.handoff")
    change("update-no-change", update, ["payload", "status"], DELETE)
    change("update-bad-item", update, ["payload", "item_id"], "abc")
    change("payload-no-kind", handoff, ["payload", "kind"], DELETE)
    return cases


DELETE = object()


@pytest.mark.parametrize(("name", "envelope"), variants(), ids=[name for name, _ in variants()])
def test_sc02_models_match_schema(name, envelope) -> None:
    assert pydantic_accepts(envelope) == schema_accepts(envelope)


def test_sc03_unknown_fields_are_refused() -> None:
    handoff, _ = examples()
    for mutated in (dict(handoff, state="delivered"), dict(handoff, payload=dict(handoff["payload"], x=1))):
        assert not pydantic_accepts(mutated)
