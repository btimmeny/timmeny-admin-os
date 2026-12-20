# Feature 01 — Architecture

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **System:** [agent-communication-hub.md](../../architecture/agent-communication-hub.md) · **v1 pickup:** [pickup-v1-monday.md](./pickup-v1-monday.md)

> **v1 / v2.** v1 (build now) carries the envelope on the Monday pickup board ([pickup-v1-monday.md](./pickup-v1-monday.md)). §4 (validation pipeline), §5 (state machine, redelivery, cancel and expiry races), §3.3 (orchestrator worker), §7 and the decisions apply to **both** versions; in v1 identity comes from the item's Monday user instead of a bearer token (checks 2–5 become "creator maps to an enabled principal"), and a refusal is written to the item as `Hub status = rejected` plus `Hub reason` instead of an HTTP status. §1–§3.2 and §6 (modules, data model, HTTP surface, dispatcher) describe **v2, parked** until Brian un-parks it; v1's ledger and tasks are in [task.md](./task.md#v1--build-now).

## 1. Module layout

New code follows the existing split: routers in `adminos/api/`, rules in `adminos/domain/`, external systems in `adminos/adapters/`.

| Module | Responsibility |
|---|---|
| `adminos/api/agents.py` | Router `prefix="/agent/v1"`: messages, inbox, fetch, events, dispatch |
| `adminos/api/agent_security.py` | `require_agent_principal` dependency: bearer → principal, fail closed |
| `adminos/api/webhooks.py` | `POST /webhooks/monday/{path_token}` (item changes and Hamilton's `ACK` updates) |
| `adminos/domain/agent_envelope.py` | Pydantic models for the envelope and typed payloads ([message-envelope.md](./message-envelope.md)) |
| `adminos/domain/agent_routes.py` | Loads and validates `config/agent-routes.yaml`; `derive_scope(...)`; `authorize(sender, recipient, message_type, scope, classification)` |
| `adminos/domain/agent_messages.py` | Validation pipeline, event creation, orchestrator copy, state machine, denials |
| `adminos/domain/agent_dispatch.py` | Picks due deliveries, calls adapters, retries, redelivery, expiry sweep, startup recovery sweep, dead-letter alerts |
| `adminos/domain/hamilton_signals.py` | Signal ids and nonces, `ACK` parsing and recording (§3.1) |
| `adminos/workers/orchestrator.py` | `orchestrator_fallback(delivery_id)` run as `system:orchestrator_worker` (§3.3) |
| `adminos/adapters/outbound/__init__.py` | `OutboundAdapter` protocol and registry |
| `adminos/adapters/outbound/pull.py`, `devin_wake.py`, `doorbell_email.py`, `gmail_signal.py`, `monday_graphql.py`, `monday_status.py` | Adapters ([outbound-adapters.md](./outbound-adapters.md)) |
| `adminos/adapters/outbound/alerts.py` | Dead-letter and fallback alerts to `AGENT_ALERT_ADDRESS` |
| `adminos/config.py` | New getters for the variables listed in the system architecture §6 |
| `config/agent-routes.yaml` | Route table ([agent-routes.yaml](./agent-routes.yaml)) |
| `scripts/mint_agent_token.py` | Mints a token for a principal, prints it once, stores its SHA-256 |

`/agent/v1` is mounted from `main.py` with `app.include_router(agents_router)` and `app.include_router(webhooks_router)`. The agent token dependency is the only authentication on `/agent/v1`; `require_api_key` is not accepted there, and agent tokens are not accepted by `require_api_key`. There is **no** agent tool schema: no `GET /agent/v1/action-schema.yaml` and no `docs/agent-action-openapi.yaml` ([hamilton-contract.md](./hamilton-contract.md)).

## 2. Data model (migration `0015_agent_hub`)

All ids are the repository's existing `id_column()` string ids except `request_id`, `event_id` and `signal_id`, which are prefixed ULIDs (`req_…`, `evt_…`, `sig_…`) so they sort by time and read clearly in an email subject. If `0015_agent_hub` has already merged when this revision is built, the additions below go in a follow-up migration.

```mermaid
erDiagram
    agent_principals ||--o{ agent_tokens : has
    agent_events ||--o{ agent_messages : contains
    agent_messages ||--o{ agent_deliveries : "delivered as"
    agent_messages ||--o{ agent_message_transitions : "moves through"
    agent_messages |o--o{ agent_messages : "reply_ref"
    agent_deliveries ||--o{ hamilton_signals : "signalled by"
    hamilton_signals ||--o{ hamilton_signal_acks : "acknowledged by"
    agent_deliveries ||--o{ agent_worker_actions : "fallback"
    agent_deliveries ||--o| agent_bridge_posts : "status line"
```

| Table | Columns | Constraints |
|---|---|---|
| `agent_principals` | `agent_id` PK, `kind` (`agent`/`system`), `display_name`, `enabled`, `escalates_to` (`brian`/`sherry`, agents only), `created_at` | Seeded from the routes file at startup (upsert; never deletes) |
| `agent_tokens` | `id`, `agent_id` FK, `token_sha256` (64 hex), `label`, `created_at`, `last_used_at`, `rotate_by`, `revoked_at` | `token_sha256` unique; system principals have no tokens |
| `agent_events` | `event_id` PK, `scope`, `data_classification`, `orchestrator_agent_id` (nullable for non-family scopes), `opened_by`, `status` (`open`/`resolved`/`expired`/`cancelled`), `message_count`, `opened_at`, `closed_at` | `scope` and `data_classification` fixed when the event opens |
| `agent_messages` | `request_id` PK, `event_id` FK, `reply_ref` FK nullable, `sender`, `recipient`, `message_type`, `scope`, `data_classification`, `on_behalf_of` nullable, `payload` JSON, `payload_sha256`, `dedupe_key`, `hop_count`, `deadline`, `expires_at`, `state`, `after_terminal` (bool), `created_at`, `updated_at`, `payload_redacted_at` | `UNIQUE(sender, dedupe_key)`, never dropped; index `(recipient, state)`, `(event_id, created_at)` |
| `agent_deliveries` | `id`, `request_id` FK, `agent_id`, `role` (`primary`/`orchestrator_copy`), `adapter`, `state` (`pending`/`notified`/`fetched`/`acked`/`failed`/`dead`), `attempts`, `attempt_started_at`, `next_attempt_at`, `last_error_code`, `notified_at`, `fetched_at`, `acked_at`, `redelivered_at`, `ack_by` | `UNIQUE(request_id, agent_id, role)`; index `(state, next_attempt_at)` |
| `agent_message_transitions` | `id`, `request_id` FK, `delivery_id` nullable, `from_state`, `to_state`, `actor`, `reason`, `at` | Append-only |
| `agent_denials` | `id`, `at`, `principal` nullable, `claimed_sender`, `recipient`, `message_type`, `reason_code`, `http_status`, `dedupe_key`, `reply_ref` | No payload column, by design |
| `hamilton_signals` | `signal_id` PK, `delivery_id` FK, `channel` (`gmail`/`monday_status`), `nonce_sha256`, `sent_at`, `ack_by`, `time_critical` | |
| `hamilton_signal_acks` | `id`, `signal_id` nullable, `hamilton_ts`, `monday_update_id`, `recorded_at`, `outcome` (`accepted`/`unknown_signal`/`nonce_mismatch`/`duplicate`/`malformed`), `late` | `UNIQUE(monday_update_id)` |
| `agent_worker_actions` | `id`, `delivery_id` FK, `action` (`mark_missed`/`alert_brian`/`notify_sender`), `actor` (`system:orchestrator_worker`), `started_at`, `completed_at`, `result_ref` | `UNIQUE(delivery_id, action)` |
| `agent_bridge_posts` | `id`, `principal` (`system:hamilton_status`), `delivery_id` FK, `monday_update_id`, `posted_at` | `UNIQUE(delivery_id)` |
| `agent_alerts` | `id`, `kind`, `request_id` nullable, `delivery_id` nullable, `reason_code`, `sent_at`, `state` (`pending`/`sent`/`failed`) | `UNIQUE(kind, delivery_id)` |
| `monday_webhook_receipts` | `id`, `received_at`, `board_id`, `item_id`, `event_type`, `body_sha256`, `signature_ok` nullable, `outcome` (`routed`/`ignored`/`self_caused`/`duplicate`/`item_missing`/`ack_recorded`/`bad_signature`), `request_id` nullable | `UNIQUE(body_sha256)` |

`payload_sha256` is SHA-256 over the canonical JSON of `payload` (sorted keys, no whitespace, UTF-8). It decides whether a repeated `dedupe_key` is a replay or a conflict, and survives redaction.

**`dedupe_key` uniqueness and retention.** `(sender, dedupe_key)` is unique for the life of the database: redaction clears `payload` only and keeps `dedupe_key` and `payload_sha256`, and no job deletes `agent_messages` rows. If a purge is ever added, it may not remove a row earlier than 30 days after its `expires_at`. The longest retry horizon is the 7-day maximum `expires_at` (clients and the dispatcher never retry past it), so the dedupe window is always strictly longer than any retry.

## 3. HTTP surface

All `/agent/v1` routes require `Authorization: Bearer <agent token>` and return `application/json`. Request bodies over **16 KB** are refused with `413 payload_too_large` before parsing. Errors use one shape:

```json
{"error": {"code": "route_denied", "message": "becket may not send request to devin", "request_id": null}}
```

| Method and path | Who | Purpose | Success |
|---|---|---|---|
| `POST /agent/v1/messages` | any agent with a token | Submit an envelope (request, handoff, reply, ack, notice, cancel) | `202` receipt; `200` receipt with `duplicate: true` on replay |
| `GET /agent/v1/inbox?limit=25&include_copies=true` | any agent | The caller's **open** deliveries: `pending`, `notified`, and `fetched` but not yet `acked` (flagged `fetched_unacked: true`), oldest first; envelopes are summaries (no `payload.body`) | `200` |
| `GET /agent/v1/messages/{request_id}` | sender, recipient, or event orchestrator | Full envelope, including current `state`. Only a fetch authenticated as the delivery's own principal moves that delivery to `fetched`; only the recipient's first fetch moves the message `accepted → delivered` | `200`; `404` for anyone else; `410` after `expires_at` unless the caller acknowledged it (§5.2) |
| `GET /agent/v1/events/{event_id}` | participants and orchestrator | Event status and message timeline (summaries, delivery states) | `200`; `404` otherwise |
| `POST /agent/v1/dispatch` | Railway cron (`X-Dispatch-Key: AGENT_DISPATCH_KEY`) | Retry due deliveries, redeliver unacked ones, run the orchestrator worker for missed time-critical acks, expire messages, close events, send alerts. Body `{"worker": "orchestrator"}` runs only the worker | `200` counts |
| `POST /webhooks/monday/{path_token}` | Monday | Webhook intake ([monday-boundary.md](./monday-boundary.md)) | `200` |

Receipt:

```json
{
  "request_id": "req_01JFSYNTH00000000000000001",
  "event_id": "evt_01JFSYNTH00000000000000001",
  "state": "accepted",
  "scope": "family.handoff",
  "data_classification": "synthetic",
  "hop_count": 0,
  "orchestrator": "hamilton",
  "duplicate": false
}
```

The receipt echoes the server-derived `scope`, `data_classification` and `hop_count` so a sender sees what the hub recorded.

### 3.1 Hamilton signal adapter

Hamilton has no HTTPS transport in v1 ([hamilton-contract.md §1](./hamilton-contract.md#1-connection-paths)); his adapter is `gmail_signal`.

- **Send.** For each Hamilton delivery (primary or `orchestrator_copy`), insert a `hamilton_signals` row (new `signal_id`, random 10-character nonce stored as SHA-256, `ack_by`, `time_critical`) in the same transaction as the delivery, then send the fixed template of [hamilton-contract.md §3](./hamilton-contract.md#3-the-signal-adapter-gmail_signal) with `DoorbellMailer` (Brian's Gmail, `gmail.send`-only token) to `HAMILTON_SIGNAL_ADDRESS`. No payload field is passed to the adapter.
- **Acknowledge.** An `ACK sig_… <nonce> <RFC 3339>` update on `HAMILTON_STATUS_MONDAY_ITEM_ID`, learned from the Monday webhook or read by the sweep, is re-read over GraphQL and recorded in `hamilton_signal_acks`. `accepted` sets the delivery `acked`; every other outcome raises an alert.
- **Switch.** `HAMILTON_SIGNAL_ENABLED` (default `false`): when off, the adapter returns `RETRY` with `signal_disabled` like `mail_disabled`.

### 3.2 Monday status fallback (`system:hamilton_status`)

When a Hamilton signal delivery goes `dead`, or for every Hamilton delivery when `HAMILTON_STATUS_ENABLED=true`, the `monday_status` adapter posts one update to `HAMILTON_STATUS_MONDAY_ITEM_ID` as principal `system:hamilton_status`, with ids and status only ([hamilton-contract.md §5](./hamilton-contract.md#5-monday-status-fallback-and-bridge-identity-rules)). It receives a `DeliveryView` without payload, writes `agent_bridge_posts`, issues its own `signal_id` and nonce (`channel: monday_status`) so Hamilton's `ACK` works the same way, and never touches `fetched_at` or `acked_at`. Before posting it looks for its own update carrying the `signal_id`, so a retried run does not post twice.

### 3.3 Callable orchestrator worker (`system:orchestrator_worker`)

`orchestrator_fallback(delivery_id)` is invoked by the dispatcher for every time-critical Hamilton delivery not `acked` by `ack_by`, and on demand by `POST /agent/v1/dispatch` `{"worker": "orchestrator"}`. It performs `mark_missed`, `alert_brian` and `notify_sender` ([hamilton-contract.md §6](./hamilton-contract.md#6-time-critical-orchestration-and-the-callable-worker-path-c)). Each action first inserts its `agent_worker_actions` row (`started_at`); a unique-key conflict means it already ran. After the side effect it sets `completed_at`. On restart, a row with `started_at` and no `completed_at` is **reconciled, not repeated**: for `notify_sender` it looks up the notice by its deterministic `dedupe_key` (`orchestrator_worker:notify:<delivery_id>`); for `alert_brian` by `agent_alerts (kind, delivery_id)`; only if the side effect is absent does it perform it. The worker's notice goes through the pipeline (§4) as a system sender on R14–R16.

## 4. Validation pipeline

`POST /agent/v1/messages` runs these checks in this order. The first failure ends the request, writes one `agent_denials` row (except for 503/429/413 infrastructure refusals, which are logged only), and writes nothing else. The order is part of the contract: tests assert the reason code, and the order makes the code deterministic when a request is wrong in more than one way. Messages written by system principals (`system:monday`, `system:orchestrator_worker`) skip checks 1–7 and run the rest.

| # | Check | Failure |
|---|---|---|
| 1 | Hub enabled (`AGENT_HUB_ENABLED`) and database configured | `503 hub_disabled` |
| 2 | Bearer present | `401 missing_token` |
| 3 | SHA-256 of bearer matches an unrevoked `agent_tokens` row (constant-time compare) | `401 invalid_token` |
| 4 | Principal enabled | `403 principal_disabled` |
| 5 | Rate limit for principal | `429 rate_limited` |
| 5a | Body ≤ 16 KB | `413 payload_too_large` |
| 6 | Body matches [envelope.schema.json](./envelope.schema.json) and payload `kind` matches `message_type` | `422 schema_invalid` |
| 7 | `sender` equals the token's principal | `403 sender_mismatch` |
| 8 | Recipient is a known principal and not the sender | `403 route_denied` |
| 9 | A route exists for (sender, recipient) and lists `message_type` | `403 route_denied` |
| 10 | **Scope is server-derived** (table below). If the client sent `scope`, it must equal the derived value | `422 scope_mismatch` |
| 11 | Route lists the derived scope | `403 scope_denied` |
| 12 | **Classification**: a message that joins an event (`reply_ref` or `event_id`) inherits the event's `data_classification`, and a client value must equal it; a message that opens an event must state one and the scope must allow it | `422 classification_mismatch`, `422 classification_required`, `403 classification_denied` |
| 12a | A `synthetic` message contains the literal `SYNTHETIC` in `intent`, `body`, `topic` or `title` | `422 synthetic_marker_missing` |
| 12b | `payload.on_behalf_of` is present only when the sender is `hamilton` | `403 on_behalf_of_denied` |
| 13 | Route gate enabled | `403 route_gated` |
| 14 | `(sender, dedupe_key)` unseen; if seen with same `payload_sha256` → replay | `200` replay, or `409 dedupe_conflict` |
| 15 | `expires_at > now`, `expires_at ≤ now + 7 days`, `deadline ≤ expires_at` | `422 expired_on_arrival`, `422 expiry_too_far`, `422 deadline_after_expiry` |
| 16 | `reply_ref` present for `reply`, `ack`, `cancel` and absent for `request`, `handoff`, `notice` | `422 reply_ref_required`, `422 reply_ref_forbidden` |
| 17 | `reply_ref` exists and the caller may see it | `404 reply_ref_not_found` |
| 18 | Parent is replyable (`request` or `handoff`, not an orchestrator copy) | `422 reply_to_non_replyable` |
| 19 | For `reply`/`ack`: caller is the parent's recipient and `recipient` is the parent's sender. For `cancel`: caller is the parent's sender or the event orchestrator and `recipient` is the parent's recipient | `403 not_party_to_parent`, `422 recipient_mismatch` |
| 20 | `event_id`, if given, equals the parent's event (replies) or names an open event the sender participates in (new messages). An after-terminal report (§5.2) may name a closed event | `422 event_mismatch`, `409 event_closed` |
| 21 | Parent not expired, except an after-terminal report within its window | `410 parent_expired` |
| 22 | Parent state allows the transition (§5) | `409 invalid_state_transition` |
| 23 | Computed `hop_count` ≤ 6 and, if the client sent `hop_count`, equals it | `422 hop_limit_exceeded`, `422 hop_count_mismatch` |
| 24 | Event `message_count` < 24 | `429 event_message_cap` |

For checks 10 and 12 a message with `reply_ref` or `event_id` needs its parent or event; the pipeline loads it at check 10, and an unknown id is reported by check 17 or 20, not earlier.

**Scope derivation (check 10).** The caller never chooses the scope; it only may repeat it.

| Message | Derived scope |
|---|---|
| Has `reply_ref` or `event_id` | The event's scope |
| `handoff` on a family route (R01–R06) | `family.handoff` |
| `request` or `notice` on a family route | `family.coordination` |
| Any message on R07/R08 | `engineering.request` |
| Any message on R09/R10 | `monday.todo` |
| Any message on R11–R13, R16 | `pilot.synthetic` |
| Any message on R17–R20 | `engineering.coordination` |

**Server-derived security fields.** `scope` (check 10), `data_classification` for every message after the first in an event (check 12), `hop_count` (check 23), `orchestrator`, `request_id`, `event_id`, `state` and every timestamp are set by the hub. The only security-relevant value a caller supplies is the opening message's `data_classification`, which the hub cannot infer from free text; it is bounded by the scope (check 12), by the synthetic marker (check 12a), and fixed for the life of the event.

On success, in one transaction: create the event if needed (orchestrator `hamilton` when scope starts with `family.`), insert the message, insert the primary delivery (`next_attempt_at = now`), insert the orchestrator copy when required (with its `hamilton_signals` row), apply the parent's transition, increment `message_count`, write transitions, and record `on_behalf_of` with transition reason `asserted_on_behalf_of:brian` when present. After commit, attempt the primary delivery's adapter inline; failures and crashes are left for the dispatcher (§6).

## 5. State transitions caused by child messages

| Child | Parent must be in | Parent moves to |
|---|---|---|
| `ack` with `status: received` or `accepted` | `delivered` | `acknowledged` |
| `ack` with `status: rejected` | `delivered` | `rejected` |
| `reply` | `delivered`, `acknowledged` | `replied` |
| `cancel` | `accepted`, `delivered`, `acknowledged` | `cancelled` |
| `reply` with `after_terminal: true` (§5.2) | `cancelled` or `expired`, after the recipient acknowledged it | unchanged |

Anything else is `409 invalid_state_transition`. A message moves `accepted → delivered` only when its recipient fetches it. The recipient's `ack`, `reply` or rejection sets its primary delivery `acked`. The dispatcher moves non-terminal messages past `expires_at` to `expired`. An event is `resolved` when no message in it is non-terminal and at least one `reply` exists; `expired` when its last non-terminal message expires; `cancelled` when its opening message is cancelled.

### 5.1 Fetched is not received (redelivery)

A fetch proves the payload left the hub, not that the recipient took it in.

- Every delivery that is not `acked` stays in the recipient's inbox, including `fetched` ones (`fetched_unacked: true`). Fetching without acking never hides a message.
- A delivery `notified` or `fetched` and not `acked` within `AGENT_REDELIVERY_MINUTES` (default 30) of `notified_at` is **redelivered once**: the dispatcher re-sends the doorbell (or signal) with the same `request_id`, sets `redelivered_at`, and writes a `redelivered` transition. The message state does not move backwards; the transition log keeps the history append-only.
- Still not `acked` when the message expires (or, for messages that end at `delivered`, 24 hours after redelivery) → dead-letter alert to Brian.
- The same rule applies to Hamilton's deliveries, primary and `orchestrator_copy`; for him `acked` means an `accepted` `ACK` ([hamilton-contract.md §4](./hamilton-contract.md#4-the-acknowledgment)). For `ack`, `notice` and `reply` messages, a fetch by the recipient counts as `acked` (they cannot be acked), except Hamilton's, which always need an `ACK`.

### 5.2 Cancel and expiry races

| Situation | Rule |
|---|---|
| Cancel arrives before the recipient fetched | Parent `cancelled`; a later fetch returns `200` with `state: cancelled`; the recipient does nothing |
| Cancel after the recipient acked, downstream action not started | Recipient stops, does not act, and sends one `reply` with `after_terminal: true`, `outcome: stopped` |
| Cancel after the recipient acked, downstream action already done or started | Recipient finishes or rolls back what it safely can and sends one `reply` with `after_terminal: true`, `outcome: done`/`partial` describing what happened |
| Message expires before the recipient fetched | Fetch returns `410 expired`; inbox drops it; the recipient never acts |
| Message expires after the recipient fetched, before it acked | Fetch returns `410 expired`; the recipient must not start the downstream action |
| Message expires after the recipient acked | The recipient may still fetch it (`200`, `state: expired`) and, if it had acted, sends one `after_terminal` `reply` within 24 hours of `expires_at` |

- **Check state before acting.** Recipients re-fetch the message immediately before any downstream action and act only if `state` is `delivered` or `acknowledged`.
- An `after_terminal` reply is accepted once per parent, only from the parent's recipient, only if that recipient had sent an `ack` with `received`/`accepted`, within 24 hours of the parent becoming terminal. It does not change the parent's state, is copied to Hamilton like any message, and appears in the timeline as `after_terminal`.
- `system:monday` requests cannot be cancelled (no cancel route to it); an expired Monday request that the adapter already started is reconciled by ADR-0002's recover step and reported with `monday.write_result`.

## 6. Dispatcher

- **Inline:** after commit, the hub calls the adapter for the new primary delivery once. It writes `attempt_started_at` before the call and `notified_at` after.
- **Sweep** (`POST /agent/v1/dispatch`, Railway cron every 5 minutes): select deliveries with `state in (pending, failed)` and `next_attempt_at ≤ now` using `FOR UPDATE SKIP LOCKED`, call the adapter, record the outcome; redeliver unacked deliveries (§5.1); run the orchestrator worker for missed time-critical Hamilton deliveries; read Hamilton's status item for `ACK`s if no webhook covers it; expire messages; close events; send pending alerts.
- **Startup recovery:** the web process runs one sweep at startup (FastAPI lifespan) so a restart does not wait for the next cron tick. A delivery that was committed but never sent is `pending` with `next_attempt_at ≤ now` and is sent by that sweep. A delivery with `attempt_started_at` and no outcome is retried: doorbells and signals are at-least-once (a duplicate carries the same `request_id` or `signal_id` and is harmless); downstream actions are exactly-once by reconciliation (Monday: ADR-0002 recover; worker: §3.3).
- **Backoff** for `doorbell_email` and `gmail_signal`: attempt 1 immediately, 2 at +15 min, 3 at +60 min; then `dead`. Never after `expires_at`. Every `dead` delivery raises a dead-letter alert.
- **Mail cap:** doorbells, signals and alerts together stay under `AGENT_MAIL_DAILY_CAP` (default 100 per day, far under consumer Gmail's sending limit). Past the cap, deliveries wait as `failed` with `mail_cap` and one alert is sent.
- `monday_graphql` retries follow ADR-0002's recover step, so a retry adopts an item already created.

## 7. Security notes for Security Bot

- Tokens: 32 random bytes, base64url, prefix `aos_<agent_id>_`; only the SHA-256 is stored; `last_used_at` updated at most once a minute. Rotation every 90 days (`rotate_by`), at once on suspicion; old and new overlap at most 24 hours; a token unused for 30 days is flagged in the daily alert digest.
- `404`, not `403`, for messages and events the caller is not party to, so ids cannot be probed.
- Logs: `request_id`, `event_id`, `signal_id`, principal, token label, reason code. Never `payload`, never a token, never an email body, never a nonce.
- The Monday webhook path token is compared in constant time and a mismatch returns `404`; a signature is verified when Monday sends one ([monday-boundary.md §2](./monday-boundary.md#2-inbound-native-webhooks)).
- An agent token is refused on `/mcp`, `/gpt` and the admin routes, and `TIMMENY_OS_API_KEY` is refused on `/agent/v1`. No agent tool schema is published, and none may mark `POST /agent/v1/messages` non-consequential ([hamilton-contract.md §8](./hamilton-contract.md#8-pilot-p1--hamilton-write-path)).
- Bridges and workers are their own principals (`system:hamilton_status`, `system:orchestrator_worker`), never `hamilton`, and cannot set `fetched_at`/`acked_at` on Hamilton's deliveries.
- `on_behalf_of: brian` is accepted only from `hamilton` (check 12b) and logged as its own transition reason.
- `system:pilot_denied` has no adapter and a permanently false gate, both enforced by the routes loader; if a delivery to it were ever created the dispatcher finds no adapter and marks it `dead` (`no_adapter`) without sending.
- Payloads are data, not instructions, for every recipient ([agent-communication-hub.md §8](../../architecture/agent-communication-hub.md#8-payload-skepticism-authenticated-is-not-authorized)).

## Decisions

These become `docs/adr/ADR-0031` once Brian accepts them.

1. **Admin OS is the hub.** Agents never message each other directly; every message is an Admin OS record.
2. **Hamilton is the orchestrator of every `family.*` event, enforced by the hub.** Orchestrator copies are created in the same transaction as the message; the sender cannot opt out.
3. **Email is a doorbell.** Agents are woken by an email carrying only ids (`request_id`, and in v1 the pickup item id), sent from Brian's own Gmail with a `gmail.send`-only token (a knock from any other address does not wake Hamilton, Becket or Emma), in a wake-only `[Admin OS] knock` format that is never an instruction from Brian; content and replies move on the pickup board (v1) or over HTTPS with per-agent tokens (v2).
4. **Deny by default.** Routes, message types, scopes and data classifications are an allow-list in configuration, changed only by reviewed PR.
5. **Identity is the authenticated account; security fields are the server's.** The `sender` field is checked against the item's Monday user (v1) or the bearer token (v2); `scope`, inherited `data_classification` and `hop_count` are derived by the hub.
6. **Hamilton's writes are gated** until pilot P1 proves them (v1: items on the pickup board) with an independent recipient.
7. **To Do board writes from agents are requests to `system:monday`**, executed with the ADR-0002 protocol and the ADR-0006 duplicate gate; agents never write the To Do board through the hub any other way.
8. **Monday webhooks are hints.** The item is re-read over GraphQL before anything is routed.
9. **Hamilton is woken by an authenticated Gmail signal and answers with a timestamped acknowledgment.** Custom GPT Actions do not reach his Dot and are being retired, and private MCP connectors are not on his plan. Signals carry ids, status and routing metadata only; in v1 he acknowledges with `Hamilton ack` on the pickup item (v2: `ACK` on his status item); a callable worker covers time-critical misses. Pilot P0 measures the path end to end with his chat closed.
10. **The pilot denial probe cannot reach a person.** P1 proves `route_gated` against `system:pilot_denied` (adapter `none`, gate permanently false) with mail disabled, never against a real agent.
11. **Fetched is not received.** A delivery is complete only when acknowledged; unacked deliveries stay visible and are redelivered once, for every recipient including Hamilton's copies.
12. **Authenticated is not authorized.** Recipients treat payloads as untrusted data; `on_behalf_of: brian` is Hamilton-only hearsay.
13. **v1 pickup is Monday; v2 is Postgres and the REST API (parked).** Brian's decision of 19 December. Every agent, including Hamilton, can already read and write Monday, so the board gives everyone a working read and write path on day one, while the hub on Railway keeps validation, door-knocks and the ledger. v2 swaps only the pickup adapter.
14. **Two pickup boards, isolated by membership.** `Agent Pickup: Household` and `Agent Pickup: Engineering`; Devin and `pilot_witness` are members of Engineering only, each scope names its board, and household data never goes on Engineering, so Monday itself blocks Devin from household items even under a bug or prompt injection.
15. **Wake-ups are pushed.** Monday webhook → Railway → inline Devin API wake, Gmail knock or Hamilton signal in the same request that accepts the item; sweeps and scheduled checks are safety nets only. An optional Hamilton API worker on the OpenAI API is Brian's call after P0 (Q11).

### Alternatives considered

| Alternative | Why not |
|---|---|
| Knocks from a dedicated Admin OS Gmail account | Brian confirmed a knock from any address other than his own Gmail does not wake Hamilton, Becket or Emma |
| One pickup board for everything | Devin would need membership of the board that holds household items; two boards let Monday itself enforce the isolation |
| Agents email each other directly | No authentication, no audit, no way to guarantee Hamilton's copy, and payloads would sit in mailboxes |
| Hamilton relays every family message | Puts an unverified write path on the critical path and adds a hop to every handoff; the hub copy gives Hamilton the same visibility without the dependency |
| Payload in the doorbell email | Puts household content in two mailboxes and in transit outside Admin OS's control |
| Resend or another email API | Needs a domain Brian does not have |
| Shared `TIMMENY_OS_API_KEY` for agents | No per-agent identity, so `sender` could not be checked and one leak exposes every route |
| A per-agent MCP endpoint (`/agent/v1/mcp`) with a Custom MCP Connector | Private custom MCP connectors are limited to Business and Enterprise/Edu workspaces; Brian's plan is personal Plus/Pro |
| A GPT Builder Action for Hamilton (`/agent/v1/action-schema.yaml`) | Does not connect to Hamilton's Dot, and Custom GPTs are being retired; a single non-consequential `agentPostMessage` would also have let live handoffs and cancels run without confirmation |
| Hamilton on the existing `/mcp` or admin Action | Authenticated by `TIMMENY_OS_API_KEY`, so no per-agent identity, and it would open the admin tools to Hamilton |
| A bridge that reads as `hamilton` | Its reads would mark Hamilton's copies as seen when Hamilton saw nothing; bridges are their own principals |
| Message bodies on Hamilton's Monday item | Copies household content into Monday; the status line carries ids and status only |
| Hamilton's `ACK` by email reply | The knock sender would have to read Brian's mail; it is `gmail.send` only |
| v1 on the REST API straight away | Hamilton has no HTTPS transport, so he would have no write path; Brian chose the Monday pickup for v1 and parked the API for v2 |
| v1 pickup on Hamilton's status item, ids only | Recipients would still need the API to read bodies; superseded by the full-envelope pickup board |
| Moving a fetched-but-unacked message back to `accepted` | Rewrites history; keeping it in the inbox and redelivering once gives the same safety with an append-only log |
| P1 proved by Hamilton reading back his own notice | Proves storage, not delivery; an independent `pilot_witness` must fetch and ack |
| P1 denial step aimed at `emma` | A gate failure would deliver a pilot message, and a doorbell once mail is on, to a real family agent |
