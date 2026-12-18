# Feature 01 — Architecture

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **System:** [agent-communication-hub.md](../../architecture/agent-communication-hub.md)

## 1. Module layout

New code follows the existing split: routers in `adminos/api/`, rules in `adminos/domain/`, external systems in `adminos/adapters/`.

| Module | Responsibility |
|---|---|
| `adminos/api/agents.py` | Router `prefix="/agent/v1"`: messages, inbox, fetch, events, dispatch |
| `adminos/api/agent_security.py` | `require_agent_principal` dependency: bearer → principal, fail closed |
| `docs/agent-action-openapi.yaml` | OpenAPI 3.1 schema for Hamilton's GPT Action over the four `/agent/v1` routes he uses, served at `GET /agent/v1/action-schema.yaml` (§3.1) |
| `adminos/workers/hamilton_bridge.py` | Path B only: Railway cron worker that reads Hamilton's inbox with a read-only token and posts entries to his Monday item (§3.2); built only if P1 phase A needs it |
| `adminos/api/webhooks.py` | `POST /webhooks/monday/{path_token}` |
| `adminos/domain/agent_envelope.py` | Pydantic models for the envelope and typed payloads ([message-envelope.md](./message-envelope.md)) |
| `adminos/domain/agent_routes.py` | Loads and validates `config/agent-routes.yaml`; `authorize(sender, recipient, message_type, scope, classification)` |
| `adminos/domain/agent_messages.py` | Validation pipeline, event creation, orchestrator copy, state machine, denials |
| `adminos/domain/agent_dispatch.py` | Picks due deliveries, calls adapters, retries, expiry sweep |
| `adminos/adapters/outbound/__init__.py` | `OutboundAdapter` protocol and registry |
| `adminos/adapters/outbound/pull.py`, `sink.py`, `doorbell_email.py`, `monday_graphql.py` | Adapters ([outbound-adapters.md](./outbound-adapters.md)) |
| `adminos/config.py` | New getters for the variables listed in the system architecture §6 |
| `config/agent-routes.yaml` | Route table ([agent-routes.yaml](./agent-routes.yaml)) |
| `scripts/mint_agent_token.py` | Mints a token for a principal, prints it once, stores its SHA-256 |

`/agent/v1` is mounted from `main.py` with `app.include_router(agents_router)` and `app.include_router(webhooks_router)`. The agent token dependency is the only authentication on `/agent/v1`; `require_api_key` is not accepted there, and agent tokens are not accepted by `require_api_key`.

## 2. Data model (migration `0015_agent_hub`)

All ids are the repository's existing `id_column()` string ids except `request_id` and `event_id`, which are prefixed ULIDs (`req_…`, `evt_…`) so they sort by time and read clearly in an email subject.

```mermaid
erDiagram
    agent_principals ||--o{ agent_tokens : has
    agent_events ||--o{ agent_messages : contains
    agent_messages ||--o{ agent_deliveries : "delivered as"
    agent_messages ||--o{ agent_message_transitions : "moves through"
    agent_messages |o--o{ agent_messages : "reply_ref"
```

| Table | Columns | Constraints |
|---|---|---|
| `agent_principals` | `agent_id` PK, `kind` (`agent`/`system`), `display_name`, `enabled`, `created_at` | Seeded from the routes file at startup (upsert; never deletes) |
| `agent_tokens` | `id`, `agent_id` FK, `token_sha256` (64 hex), `label`, `read_only` (bool, default `false`), `created_at`, `last_used_at`, `revoked_at` | `token_sha256` unique; system principals have no tokens |
| `agent_events` | `event_id` PK, `scope`, `orchestrator_agent_id` (nullable for non-family scopes), `opened_by`, `status` (`open`/`resolved`/`expired`/`cancelled`), `message_count`, `opened_at`, `closed_at` | |
| `agent_messages` | `request_id` PK, `event_id` FK, `reply_ref` FK nullable, `sender`, `recipient`, `message_type`, `scope`, `data_classification`, `payload` JSON, `payload_sha256`, `dedupe_key`, `hop_count`, `deadline`, `expires_at`, `state`, `created_at`, `updated_at`, `payload_redacted_at` | `UNIQUE(sender, dedupe_key)`; index `(recipient, state)`, `(event_id, created_at)` |
| `agent_deliveries` | `id`, `request_id` FK, `agent_id`, `role` (`primary`/`orchestrator_copy`), `adapter`, `state` (`pending`/`notified`/`fetched`/`failed`/`dead`), `attempts`, `next_attempt_at`, `last_error_code`, `notified_at`, `fetched_at` | `UNIQUE(request_id, agent_id, role)`; index `(state, next_attempt_at)` |
| `agent_message_transitions` | `id`, `request_id` FK, `from_state`, `to_state`, `actor`, `reason`, `at` | Append-only |
| `agent_denials` | `id`, `at`, `principal` nullable, `claimed_sender`, `recipient`, `message_type`, `reason_code`, `http_status`, `dedupe_key`, `reply_ref` | No payload column, by design |
| `monday_webhook_receipts` | `id`, `received_at`, `board_id`, `item_id`, `event_type`, `body_sha256`, `outcome` (`routed`/`ignored`/`self_caused`/`duplicate`/`item_missing`), `request_id` nullable | `UNIQUE(body_sha256)` |

`payload_sha256` is SHA-256 over the canonical JSON of `payload` (sorted keys, no whitespace, UTF-8). It decides whether a repeated `dedupe_key` is a replay or a conflict, and survives redaction.

## 3. HTTP surface

All `/agent/v1` routes require `Authorization: Bearer <agent token>` and return `application/json`. Errors use one shape:

```json
{"error": {"code": "route_denied", "message": "becket may not send request to devin", "request_id": null}}
```

| Method and path | Who | Purpose | Success |
|---|---|---|---|
| `POST /agent/v1/messages` | any agent | Submit an envelope (request, handoff, reply, ack, notice, cancel) | `202` receipt; `200` receipt with `duplicate: true` on replay |
| `GET /agent/v1/inbox?limit=25&include_copies=true` | any agent | Deliveries for the caller in `pending`/`notified`, oldest first; envelopes are summaries (no `payload.body`) | `200` |
| `GET /agent/v1/messages/{request_id}` | sender, recipient, or event orchestrator | Full envelope. First fetch by the recipient moves the message `accepted → delivered` and the delivery to `fetched` | `200`; `404` for anyone else; `410` after `expires_at` |
| `GET /agent/v1/events/{event_id}` | participants and orchestrator | Event status and message timeline (summaries) | `200`; `404` otherwise |
| `GET /agent/v1/action-schema.yaml` | anyone (no secrets in it) | Hamilton's GPT Action schema (§3.1), served like `/gpt/action-schema.yaml`; works with the hub off | `200` `application/yaml` |
| `POST /agent/v1/dispatch` | Railway cron (`X-Dispatch-Key: AGENT_DISPATCH_KEY`) | Retry due deliveries, expire messages, close events | `200` counts |
| `POST /webhooks/monday/{path_token}` | Monday | Webhook intake ([monday-boundary.md](./monday-boundary.md)) | `200` |

Receipt:

```json
{
  "request_id": "req_01JFSYNTH00000000000000001",
  "event_id": "evt_01JFSYNTH00000000000000001",
  "state": "accepted",
  "hop_count": 0,
  "orchestrator": "hamilton",
  "duplicate": false
}
```

### 3.1 Hamilton's GPT Action schema

Brian's ChatGPT plan is personal Plus/Pro, where private custom MCP connectors are not available, so Hamilton calls the REST routes above through a GPT Action ([hamilton-contract.md](./hamilton-contract.md)). The Action needs no new route: only a schema.

- **Schema.** `docs/agent-action-openapi.yaml`, OpenAPI 3.1, `servers` the production host, `security: [AgentBearer: []]` with `AgentBearer: {type: http, scheme: bearer}`. Operations: `agentInbox` (`GET /agent/v1/inbox`), `agentGetMessage` (`GET /agent/v1/messages/{request_id}`), `agentGetEvent` (`GET /agent/v1/events/{event_id}`), `agentPostMessage` (`POST /agent/v1/messages`, request body [envelope.schema.json](./envelope.schema.json), `x-openai-isConsequential: false`). Response schemas are the receipt, inbox, envelope and timeline bodies of §3 and the error body of [message-envelope.md §6](./message-envelope.md#6-reason-codes).
- **Served** at `GET /agent/v1/action-schema.yaml` from the running commit, like `/gpt/action-schema.yaml`, so an import is current. A test asserts its paths and parameters match the FastAPI routes.
- **Separate from the admin schema.** `docs/gpt-action-openapi.yaml` stays on `ApiKeyAuth` (`TIMMENY_OS_API_KEY`) and gains no agent operation; the agent schema has no admin operation. One Action has one credential, and agent tokens and the API key are disjoint.
- **Authentication.** GPT Builder's API Key / Bearer setting holds `aos_hamilton_<random>` (label `hamilton-action`). Pipeline checks 1–4 apply unchanged. `/mcp` is untouched.

### 3.2 Hamilton bridge worker (fallback)

Built and switched on only if pilot P1 phase A shows that Hamilton's scheduled runs cannot call his Action ([hamilton-contract.md §1](./hamilton-contract.md#1-connection-paths)).

- **Runs** as a Railway cron service every 5 minutes (`python -m adminos.workers.hamilton_bridge`), only when `HAMILTON_BRIDGE_ENABLED=true`.
- **Reads** `GET /agent/v1/inbox?include_copies=true` and `GET /agent/v1/messages/{request_id}` as `hamilton`, with `AGENT_TOKEN_HAMILTON`: a token minted `--read-only`, label `hamilton-bridge`. It fetches each entry (marking that delivery `fetched`) and posts one Monday update per entry on item `HAMILTON_BRIDGE_MONDAY_ITEM_ID` with `request_id`, `event_id`, `delivery_role`, sender, `message_type`, intent and body, using the existing `MONDAY_API_TOKEN` client. Before posting it looks for an update on the item that already carries the `request_id`, so a retried run does not post twice.
- **Never writes to the hub.** Check 4a refuses `POST /agent/v1/messages` from any read-only token (`403 token_read_only`), so the bridge cannot send as Hamilton even if its code or variable is misused.
- **Data boundary.** It copies message bodies into Monday. It carries `synthetic` messages only until Security Bot reviews it and Brian approves household traffic; until then it skips any entry whose `data_classification` is not `synthetic` and leaves it unfetched.

## 4. Validation pipeline

`POST /agent/v1/messages` runs these checks in this order. The first failure ends the request, writes one `agent_denials` row (except for 503/429 infrastructure refusals, which are logged only), and writes nothing else. The order is part of the contract: tests assert the reason code, and the order makes the code deterministic when a request is wrong in more than one way.

| # | Check | Failure |
|---|---|---|
| 1 | Hub enabled (`AGENT_HUB_ENABLED`) and database configured | `503 hub_disabled` |
| 2 | Bearer present | `401 missing_token` |
| 3 | SHA-256 of bearer matches an unrevoked `agent_tokens` row (constant-time compare) | `401 invalid_token` |
| 4 | Principal enabled | `403 principal_disabled` |
| 4a | Token is not `read_only` | `403 token_read_only` |
| 5 | Rate limit for principal | `429 rate_limited` |
| 6 | Body matches [envelope.schema.json](./envelope.schema.json) and payload `kind` matches `message_type` | `422 schema_invalid` |
| 7 | `sender` equals the token's principal | `403 sender_mismatch` |
| 8 | Recipient is a known principal and not the sender | `403 route_denied` |
| 9 | A route exists for (sender, recipient) and lists `message_type` | `403 route_denied` |
| 10 | Route lists `scope` | `403 scope_denied` |
| 11 | Scope allows `data_classification` | `403 classification_denied` |
| 12 | Route gate enabled | `403 route_gated` |
| 13 | `(sender, dedupe_key)` unseen; if seen with same `payload_sha256` → replay | `200` replay, or `409 dedupe_conflict` |
| 14 | `expires_at > now`, `expires_at ≤ now + 7 days`, `deadline ≤ expires_at` | `422 expired_on_arrival`, `422 expiry_too_far`, `422 deadline_after_expiry` |
| 15 | `reply_ref` present for `reply`, `ack`, `cancel` and absent for `request`, `handoff`, `notice` | `422 reply_ref_required`, `422 reply_ref_forbidden` |
| 16 | `reply_ref` exists and the caller may see it | `404 reply_ref_not_found` |
| 17 | Parent is replyable (`request` or `handoff`, not an orchestrator copy) | `422 reply_to_non_replyable` |
| 18 | For `reply`/`ack`: caller is the parent's recipient and `recipient` is the parent's sender. For `cancel`: caller is the parent's sender or the event orchestrator and `recipient` is the parent's recipient | `403 not_party_to_parent`, `422 recipient_mismatch` |
| 19 | `event_id`, if given, equals the parent's event (replies) or names an open event the sender participates in (new requests) | `422 event_mismatch`, `409 event_closed` |
| 20 | Parent not expired | `410 parent_expired` |
| 21 | Parent state allows the transition (§5) | `409 invalid_state_transition` |
| 22 | Computed `hop_count` ≤ 6 and, if the client sent `hop_count`, equals it | `422 hop_limit_exceeded`, `422 hop_count_mismatch` |
| 23 | Event `message_count` < 24 | `429 event_message_cap` |

On success, in one transaction: create the event if needed (orchestrator `hamilton` when scope starts with `family.`), insert the message, insert the primary delivery, insert the orchestrator copy when required, apply the parent's transition, increment `message_count`, write transitions. After commit, attempt the primary delivery's adapter inline; failures are left for the dispatcher.

## 5. State transitions caused by child messages

| Child | Parent must be in | Parent moves to |
|---|---|---|
| `ack` with `status: received` or `accepted` | `delivered` | `acknowledged` |
| `ack` with `status: rejected` | `delivered` | `rejected` |
| `reply` | `delivered`, `acknowledged` | `replied` |
| `cancel` | `accepted`, `delivered`, `acknowledged` | `cancelled` |

Anything else is `409 invalid_state_transition`. A message moves `accepted → delivered` only when its recipient fetches it. The dispatcher moves non-terminal messages past `expires_at` to `expired`. An event is `resolved` when no message in it is non-terminal and at least one `reply` exists; `expired` when its last non-terminal message expires; `cancelled` when its opening message is cancelled.

## 6. Dispatcher

- Inline: after commit, the hub calls the adapter for the new primary delivery once.
- Sweep (`POST /agent/v1/dispatch`, Railway cron every 5 minutes): select deliveries with `state in (pending, failed)` and `next_attempt_at ≤ now` using `FOR UPDATE SKIP LOCKED`, call the adapter, record the outcome; expire messages; close events.
- Backoff for `doorbell_email`: attempt 1 immediately, 2 at +15 min, 3 at +60 min; then `dead`. Never after `expires_at`.
- `monday_graphql` retries follow ADR-0002's recover step, so a retry adopts an item already created.

## 7. Security notes for Security Bot

- Tokens: 32 random bytes, base64url, prefix `aos_<agent_id>_`; only the SHA-256 is stored; `last_used_at` updated at most once a minute.
- `404`, not `403`, for messages and events the caller is not party to, so ids cannot be probed.
- Logs: `request_id`, `event_id`, principal, reason code. Never `payload`, never a token, never an email body.
- The Monday webhook path token is compared in constant time and a mismatch returns `404`.
- Request logs record the token's `label` (`hamilton-action`, `hamilton-bridge`) with the principal, so pilot P1 can tell Hamilton's own calls from the bridge's. Never the `Authorization` header.
- An agent token is refused on `/mcp`, `/gpt` and the admin routes, and `TIMMENY_OS_API_KEY` is refused on `/agent/v1`; Hamilton's Action schema and the admin schema are separate files with separate credentials.
- `AGENT_TOKEN_HAMILTON` is the only agent token ever held as a Railway variable, exists only on path B, and is `read_only`; revoking it does not affect Hamilton's Action token.
- `system:pilot_denied` has no adapter and a permanently false gate, both enforced by the routes loader; if a delivery to it were ever created the dispatcher finds no adapter and marks it `dead` (`no_adapter`) without sending.

## Decisions

These become `docs/adr/ADR-0031` once Brian accepts them.

1. **Admin OS is the hub.** Agents never message each other directly; every message is an Admin OS record.
2. **Hamilton is the orchestrator of every `family.*` event, enforced by the hub.** Orchestrator copies are created in the same transaction as the message; the sender cannot opt out.
3. **Email is a doorbell.** MetaMuse agents are woken by an email carrying only `request_id`, sent from a dedicated Gmail account with `gmail.send`; content and replies move over HTTPS with per-agent tokens.
4. **Deny by default.** Routes, message types, scopes and data classifications are an allow-list in configuration, changed only by reviewed PR.
5. **Identity is the token.** The `sender` field is checked against the token, never trusted.
6. **Hamilton's writes are pilot-gated** until pilot P1 proves the unattended write path and Brian enables the gate.
7. **Monday writes from agents are requests to `system:monday`**, executed with the ADR-0002 protocol and the ADR-0006 duplicate gate; agents never hold a Monday token.
8. **Monday webhooks are hints.** The item is re-read over GraphQL before anything is routed.
9. **Hamilton reaches the hub through a GPT Action.** Brian's personal Plus/Pro plan has no private custom MCP connectors, so Hamilton's Action calls the `/agent/v1` REST routes with his bearer token stored in GPT Builder, and polls with `agentInbox` on his scheduled runs. A read-only Railway bridge to his Monday item is the fallback only if scheduled runs cannot call the Action; it never writes.
10. **The pilot denial probe cannot reach a person.** P1 proves `route_gated` against `system:pilot_denied` (adapter `none`, gate permanently false) with mail disabled, never against a real agent.

### Alternatives considered

| Alternative | Why not |
|---|---|
| Agents email each other directly | No authentication, no audit, no way to guarantee Hamilton's copy, and payloads would sit in mailboxes |
| Hamilton relays every family message | Puts an unverified write path on the critical path and adds a hop to every handoff; the hub copy gives Hamilton the same visibility without the dependency |
| Payload in the doorbell email | Puts household content in two mailboxes and in transit outside Admin OS's control |
| Resend or another email API | Needs a domain Brian does not have |
| Shared `TIMMENY_OS_API_KEY` for agents | No per-agent identity, so `sender` could not be checked and one leak exposes every route |
| A per-agent MCP endpoint (`/agent/v1/mcp`) with a Custom MCP Connector | Private custom MCP connectors are limited to Business and Enterprise/Edu workspaces; Brian's plan is personal Plus/Pro |
| Hamilton on the existing `/mcp` or admin Action | Authenticated by `TIMMENY_OS_API_KEY`, so no per-agent identity, and it would open the admin tools to Hamilton |
| Hamilton's token in his instructions | The raw token would sit in a prompt Hamilton can read back and repeat; GPT Builder's Action authentication keeps it out of his context |
| A bridge that also writes as Hamilton | Messages would carry Hamilton's identity without proving Hamilton sent them; the bridge's token is read-only |
| Bridge by email to Hamilton | Needs `AGENT_MAIL_ENABLED`, which stays off through P1; Monday is already Hamilton's authenticated surface |
| P1 denial step aimed at `emma` | A gate failure would deliver a pilot message, and a doorbell once mail is on, to a real family agent |
