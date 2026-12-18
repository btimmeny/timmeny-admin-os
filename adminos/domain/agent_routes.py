"""The agent route-permission table: loading, validation and authorization.

Deny by default: a (sender, recipient, message_type, scope, classification)
combination is allowed only when config/agent-routes.yaml lists it. Changing
the file is an architecture change and needs Brian's approval on the PR.
"""

import os

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from adminos.config import get_agent_routes_path


DEFAULT_ROUTES_PATH = Path(__file__).resolve().parents[2] / "config" / "agent-routes.yaml"

AGENT_IDS = ("hamilton", "becket", "emma", "devin", "system:monday", "system:pilot", "system:pilot_denied")
MESSAGE_TYPES = ("request", "handoff", "reply", "ack", "notice", "cancel")
SCOPES = (
    "family.coordination",
    "family.handoff",
    "engineering.request",
    "monday.todo",
    "pilot.synthetic",
)
CLASSIFICATIONS = ("household", "engineering", "synthetic")
PRINCIPAL_KINDS = ("agent", "system")
ADAPTERS = ("pull", "doorbell_email", "monday_graphql", "sink", "none")
DENIAL_PROBE = "system:pilot_denied"
DENIAL_PROBE_ROUTE = "R12"
DENIAL_PROBE_GATE = "pilot_denied_probe"
DEVIN = "devin"
HOUSEHOLD = "household"
ENGINEERING_SCOPE = "engineering.request"


class RouteConfigError(ValueError):
    """The route file is malformed or breaks an invariant. The hub must not start."""


@dataclass(frozen=True)
class Principal:
    agent_id: str
    kind: str
    adapter: str
    address: str | None = None
    address_env: str | None = None

    def resolve_address(self) -> str | None:
        if self.address:
            return self.address
        if self.address_env:
            value = os.getenv(self.address_env)
            return value.strip() if value and value.strip() else None
        return None


@dataclass(frozen=True)
class ScopeRule:
    name: str
    orchestrator: str | None
    classifications: tuple[str, ...]


@dataclass(frozen=True)
class Route:
    route_id: str
    sender: str
    recipient: str
    message_types: tuple[str, ...]
    scopes: tuple[str, ...]
    gate: str | None = None


@dataclass(frozen=True)
class Refused:
    status: int
    code: str
    message: str


@dataclass(frozen=True)
class RouteTable:
    gates: dict[str, bool]
    principals: dict[str, Principal]
    scopes: dict[str, ScopeRule]
    routes: tuple[Route, ...]

    def find_route(self, sender: str, recipient: str) -> Route | None:
        for route in self.routes:
            if route.sender == sender and route.recipient == recipient:
                return route
        return None

    def orchestrator_for(self, scope: str) -> str | None:
        rule = self.scopes.get(scope)
        return rule.orchestrator if rule else None

    def authorize(
        self,
        sender: str,
        recipient: str,
        message_type: str,
        scope: str,
        classification: str,
    ) -> Refused | None:
        """Checks 8 to 12 of the validation pipeline, in order. None means allowed."""
        if recipient not in self.principals or recipient == sender:
            return Refused(403, "route_denied", f"{sender} may not send to {recipient}")
        route = self.find_route(sender, recipient)
        if route is None or message_type not in route.message_types:
            return Refused(
                403, "route_denied", f"{sender} may not send {message_type} to {recipient}"
            )
        if scope not in route.scopes:
            return Refused(403, "scope_denied", f"route {route.route_id} does not allow {scope}")
        rule = self.scopes.get(scope)
        if rule is None or classification not in rule.classifications:
            return Refused(
                403, "classification_denied", f"{scope} does not allow {classification} data"
            )
        if route.gate is not None and not self.gates.get(route.gate, False):
            return Refused(403, "route_gated", f"route {route.route_id} is gated by {route.gate}")
        return None


def resolve_routes_path() -> Path:
    override = get_agent_routes_path()
    return Path(override) if override else DEFAULT_ROUTES_PATH


def load_route_table(path: Path | None = None) -> RouteTable:
    target = path or resolve_routes_path()
    try:
        raw = yaml.safe_load(target.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise RouteConfigError(f"Could not read the agent route file {target}.") from exc
    return parse_route_table(raw)


def parse_route_table(raw: Any) -> RouteTable:
    if not isinstance(raw, dict) or raw.get("version") != 1:
        raise RouteConfigError("The agent route file must be a mapping with version: 1.")

    gates = parse_gates(raw.get("gates") or {})
    principals = parse_principals(raw.get("principals"))
    scopes = parse_scopes(raw.get("scopes"), principals)
    routes = parse_routes(raw.get("routes"), principals, scopes, gates)
    check_invariants(scopes, routes)
    check_denial_probe(gates, routes)
    return RouteTable(gates=gates, principals=principals, scopes=scopes, routes=routes)


def parse_gates(raw: Any) -> dict[str, bool]:
    if not isinstance(raw, dict):
        raise RouteConfigError("gates must be a mapping of name to boolean.")
    gates: dict[str, bool] = {}
    for name, value in raw.items():
        if not isinstance(name, str) or not isinstance(value, bool):
            raise RouteConfigError(f"Gate {name!r} must be a boolean.")
        gates[name] = value
    return gates


def parse_principals(raw: Any) -> dict[str, Principal]:
    if not isinstance(raw, dict) or not raw:
        raise RouteConfigError("principals must be a non-empty mapping.")
    principals: dict[str, Principal] = {}
    for agent_id, spec in raw.items():
        if agent_id not in AGENT_IDS:
            raise RouteConfigError(f"Unknown principal {agent_id!r}.")
        if not isinstance(spec, dict):
            raise RouteConfigError(f"Principal {agent_id} must be a mapping.")
        unknown = set(spec) - {"kind", "adapter", "address", "address_env"}
        if unknown:
            raise RouteConfigError(f"Principal {agent_id} has unknown keys {sorted(unknown)}.")
        kind = spec.get("kind")
        adapter = spec.get("adapter")
        if kind not in PRINCIPAL_KINDS:
            raise RouteConfigError(f"Principal {agent_id} has an unknown kind {kind!r}.")
        if adapter not in ADAPTERS:
            raise RouteConfigError(f"Principal {agent_id} has an unknown adapter {adapter!r}.")
        if (kind == "system") != agent_id.startswith("system:"):
            raise RouteConfigError(f"Principal {agent_id} has the wrong kind.")
        if (adapter == "none") != (agent_id == DENIAL_PROBE):
            raise RouteConfigError(f"Only {DENIAL_PROBE} has adapter none, and it has no other.")
        if adapter == "doorbell_email" and not (spec.get("address") or spec.get("address_env")):
            raise RouteConfigError(f"Principal {agent_id} needs an address or address_env.")
        principals[agent_id] = Principal(
            agent_id=agent_id,
            kind=kind,
            adapter=adapter,
            address=spec.get("address"),
            address_env=spec.get("address_env"),
        )
    return principals


def parse_scopes(raw: Any, principals: dict[str, Principal]) -> dict[str, ScopeRule]:
    if not isinstance(raw, dict) or not raw:
        raise RouteConfigError("scopes must be a non-empty mapping.")
    scopes: dict[str, ScopeRule] = {}
    for name, spec in raw.items():
        if name not in SCOPES:
            raise RouteConfigError(f"Unknown scope {name!r}.")
        if not isinstance(spec, dict):
            raise RouteConfigError(f"Scope {name} must be a mapping.")
        orchestrator = spec.get("orchestrator")
        if orchestrator is not None and orchestrator not in principals:
            raise RouteConfigError(f"Scope {name} names an unknown orchestrator {orchestrator!r}.")
        if name.startswith("family.") and orchestrator != "hamilton":
            raise RouteConfigError(f"Scope {name} must be orchestrated by hamilton.")
        classifications = spec.get("classifications")
        if not isinstance(classifications, list) or not classifications:
            raise RouteConfigError(f"Scope {name} must list its classifications.")
        for classification in classifications:
            if classification not in CLASSIFICATIONS:
                raise RouteConfigError(
                    f"Scope {name} lists an unknown classification {classification!r}."
                )
        scopes[name] = ScopeRule(
            name=name, orchestrator=orchestrator, classifications=tuple(classifications)
        )
    return scopes


def parse_routes(
    raw: Any,
    principals: dict[str, Principal],
    scopes: dict[str, ScopeRule],
    gates: dict[str, bool],
) -> tuple[Route, ...]:
    if not isinstance(raw, list):
        raise RouteConfigError("routes must be a list.")
    routes: list[Route] = []
    seen_ids: set[str] = set()
    seen_pairs: set[tuple[str, str]] = set()
    for spec in raw:
        if not isinstance(spec, dict):
            raise RouteConfigError("Every route must be a mapping.")
        route_id = spec.get("id")
        if not isinstance(route_id, str) or route_id in seen_ids:
            raise RouteConfigError(f"Route id {route_id!r} is missing or repeated.")
        seen_ids.add(route_id)
        sender = spec.get("from")
        recipient = spec.get("to")
        for agent_id in (sender, recipient):
            if agent_id not in principals:
                raise RouteConfigError(f"Route {route_id} names an unknown principal {agent_id!r}.")
        if sender == recipient:
            raise RouteConfigError(f"Route {route_id} routes {sender} to itself.")
        if (sender, recipient) in seen_pairs:
            raise RouteConfigError(f"Route {route_id} repeats the pair {sender} -> {recipient}.")
        seen_pairs.add((sender, recipient))
        message_types = spec.get("message_types")
        if not isinstance(message_types, list) or not message_types:
            raise RouteConfigError(f"Route {route_id} must list message_types.")
        for message_type in message_types:
            if message_type not in MESSAGE_TYPES:
                raise RouteConfigError(f"Route {route_id} lists unknown type {message_type!r}.")
        route_scopes = spec.get("scopes")
        if not isinstance(route_scopes, list) or not route_scopes:
            raise RouteConfigError(f"Route {route_id} must list scopes.")
        for scope in route_scopes:
            if scope not in scopes:
                raise RouteConfigError(f"Route {route_id} lists unknown scope {scope!r}.")
        gate = spec.get("gate")
        if gate is not None and gate not in gates:
            raise RouteConfigError(f"Route {route_id} names an unknown gate {gate!r}.")
        routes.append(
            Route(
                route_id=route_id,
                sender=sender,
                recipient=recipient,
                message_types=tuple(message_types),
                scopes=tuple(route_scopes),
                gate=gate,
            )
        )
    return tuple(routes)


def check_invariants(scopes: dict[str, ScopeRule], routes: tuple[Route, ...]) -> None:
    """Household data never routes to or from Devin."""
    engineering = scopes.get(ENGINEERING_SCOPE)
    if engineering is not None and HOUSEHOLD in engineering.classifications:
        raise RouteConfigError(f"{ENGINEERING_SCOPE} must never allow household data.")
    for route in routes:
        if DEVIN not in (route.sender, route.recipient):
            continue
        for scope in route.scopes:
            if HOUSEHOLD in scopes[scope].classifications:
                raise RouteConfigError(
                    f"Route {route.route_id} would let household data reach devin via {scope}."
                )


def check_denial_probe(gates: dict[str, bool], routes: tuple[Route, ...]) -> None:
    """The pilot P1 denial probe can never deliver: its gate stays off and R12 is its only route."""
    if gates.get(DENIAL_PROBE_GATE, False) is not False:
        raise RouteConfigError(f"Gate {DENIAL_PROBE_GATE} must stay false.")
    for route in routes:
        if DENIAL_PROBE not in (route.sender, route.recipient):
            continue
        if route.route_id != DENIAL_PROBE_ROUTE or route.gate != DENIAL_PROBE_GATE:
            raise RouteConfigError(
                f"Only {DENIAL_PROBE_ROUTE}, gated by {DENIAL_PROBE_GATE}, may name {DENIAL_PROBE}."
            )
