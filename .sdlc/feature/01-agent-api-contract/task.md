# Feature 01 — Tasks

**Feature:** [agent-api-contract.md](./agent-api-contract.md) · **Plan:** [plan.md](./plan.md)

Builder Bot works these in order, one PR each, and checks each box when its PR merges. "Tests" names the rows of the [denial test matrix](./denial-test-matrix.md) the PR must add; every PR also keeps the existing suite and the migration round-trip green. If a task merged before this revision, its follow-up PR adds the revised rows.

## Build

- [ ] **T1 — Schema and tokens.** Migration `0015_agent_hub` (or a follow-up migration if `0015` already merged) with the tables in [architecture.md §2](./architecture.md#2-data-model-migration-0015_agent_hub), including `hamilton_signals`, `hamilton_signal_acks`, `agent_worker_actions`, `agent_bridge_posts`, `agent_alerts`, the delivery `acked` state and the `on_behalf_of`/`after_terminal`/`rotate_by` columns; SQLAlchemy models in `adminos/db/models.py`; `scripts/mint_agent_token.py` (prints the token once, stores SHA-256, sets `rotate_by` = +90 days; no read-only tokens). *Tests:* migration upgrade/downgrade in CI; mint script stores only the hash. *Done when:* `alembic upgrade head` and `downgrade 0014` both pass on PostgreSQL.
- [ ] **T2 — Route table.** Ship [agent-routes.yaml](./agent-routes.yaml) as `config/agent-routes.yaml`; loader, `derive_scope()` and `authorize()` in `adminos/domain/agent_routes.py`; `AGENT_ROUTES_PATH` override; principals upserted at startup with `escalates_to`; loader guards for `system:pilot_denied`, `system:hamilton_status` (no routes) and `system:orchestrator_worker` (notice only, never to `hamilton`). *Tests:* `RT-01`–`RT-10`. *Done when:* an invalid file stops startup.
- [ ] **T3 — Envelope models.** Pydantic models in `adminos/domain/agent_envelope.py` matching [envelope.schema.json](./envelope.schema.json) and [message-envelope.md](./message-envelope.md). *Tests:* `SC-01`–`SC-04`.
- [ ] **T4 — Submit.** `require_agent_principal` in `adminos/api/agent_security.py`; `POST /agent/v1/messages` running the 24-step pipeline in [architecture.md §4](./architecture.md#4-validation-pipeline) (16 KB limit, derived scope, inherited classification, synthetic marker, Hamilton-only `on_behalf_of`); events, orchestrator copies, transitions, denials ledger, rate limit; `AGENT_HUB_ENABLED` switch. *Tests:* `AU-*`, `RO-*`, `DL-01`–`DL-04`, `DU-*`, `HP-*`, `ST-*`, `SD-*`, `OB-*`, `OR-01`–`OR-07`, `OR-09`. *Done when:* a denied request writes exactly one denial row and nothing else.
- [ ] **T5 — Read endpoints.** `GET /agent/v1/inbox` (open deliveries, `fetched_unacked`), `GET /agent/v1/messages/{request_id}` (fetch moves `accepted → delivered` only for the recipient; only the delivery's own principal sets `fetched`), `GET /agent/v1/events/{event_id}`; after-terminal replies and cancel/expiry rules of [architecture.md §5.2](./architecture.md#52-cancel-and-expiry-races). *Tests:* `FE-*`, `OR-08`, `OR-10`, `DL-05`, `DL-07`, `CX-*`.
- [ ] **T6 — Adapters and dispatcher.** `OutboundAdapter` protocol and registry in `adminos/adapters/outbound/`; `pull`; inline dispatch after commit with `attempt_started_at`; startup recovery sweep; `POST /agent/v1/dispatch` with `X-Dispatch-Key`; redelivery once after `AGENT_REDELIVERY_MINUTES`; expiry and event closing; a delivery whose principal has no registered adapter goes `dead` (`no_adapter`); document the Railway cron command in the PR. *Tests:* `DS-*`, `DL-06`, `RT-08`, `RD-01`–`RD-05`, `RD-08`, `RD-09`.
- [ ] **T7 — Doorbell email and alerts.** `DoorbellMailer` in `adminos/adapters/outbound/doorbell_email.py` using `AGENT_MAIL_*`, `gmail.send`, the fixed template in [outbound-adapters.md §4](./outbound-adapters.md#4-doorbell_email--becket-and-emma-metamuse-doorbell--pull); retry schedule; `AGENT_MAIL_ENABLED` switch; `AGENT_MAIL_DAILY_CAP`; alerts in `adminos/adapters/outbound/alerts.py` per [outbound-adapters.md §8](./outbound-adapters.md#8-alerts--dead-letters-and-fallbacks). *Tests:* `DB-*`, `OP-*`.
- [ ] **T8 — Monday boundary.** `POST /webhooks/monday/{path_token}` with signature verification where Monday signs, and the `monday_graphql` adapter per [monday-boundary.md](./monday-boundary.md). *Tests:* `MW-*`, `MO-*`.
- [ ] **T10 — Hamilton signal and `ACK`.** `gmail_signal` adapter and `adminos/domain/hamilton_signals.py` per [architecture.md §3.1](./architecture.md#31-hamilton-signal-adapter) and [hamilton-contract.md §3–§4](./hamilton-contract.md#3-the-signal-adapter-gmail_signal); `ACK` intake from the status item (webhook step 6a, or sweep); `HAMILTON_SIGNAL_*` and `HAMILTON_ACK_DEADLINE_MINUTES` getters. No agent tool schema, no `docs/agent-action-openapi.yaml`. *Tests:* `HS-*`, `AS-*`, `RD-06`, `RD-07`, `MW-10`.
- [ ] **T11 — Orchestrator worker and Monday status fallback.** `adminos/workers/orchestrator.py` per [architecture.md §3.3](./architecture.md#33-callable-orchestrator-worker-systemorchestrator_worker) (dispatcher call and `{"worker": "orchestrator"}`); `monday_status` adapter as `system:hamilton_status` per [§3.2](./architecture.md#32-monday-status-fallback-systemhamilton_status), ids and status only, `HAMILTON_STATUS_ENABLED`. *Tests:* `OW-*`, `HB-*`.
- [ ] **T12 — Crash recovery.** Fault-injection tests for restart after save before the doorbell, after Gmail accepted before the outcome, after a downstream Monday write before the reply, and after a worker side effect before completion; reconciliation paths in the adapters and worker where a test fails. *Tests:* `CR-*`, `DS-04`.
- [ ] **T9 — Documentation.** `.env.example` entries; README API section for `/agent/v1`, Hamilton's signal and `ACK` format, MetaMuse standing-authorization text (payload skepticism, escalation Becket → Brian, Emma → Sherry); `docs/adr/ADR-0031` from the [decisions](./architecture.md#decisions) Brian accepted; update `.sdlc/architecture/architecture.md` if anything changed during the build.

## Rollout

These are run by Verifier Bot and approved by Brian; Builder Bot does not perform them. Stages are defined in [plan.md §4](./plan.md#4-rollout).

- [ ] **R0** — Security Bot review of T1–T12 complete.
- [ ] **R1** — Hub on in Railway; denial smoke set passes; restart drill D1 passes; test tokens revoked.
- [ ] **R2** — Pilot P0 with `AGENT_MAIL_ENABLED=false` and `HAMILTON_SIGNAL_ENABLED=true`: `Railway → authenticated Gmail signal → Hamilton Dot → timestamped ACK`, Hamilton's chat closed, T0–T4 timed per run; worker takeover on a missed time-critical `ACK`; forged signal ignored. Brian records **Pass**, **Slow**, **No-ack** or **Fail**.
- [ ] **R3** — Doorbell on; synthetic Becket → Emma handoff completes with Hamilton's copy signalled and `ACK`ed; redelivery of a fetched-but-unacked handoff observed; D2 evidence attached.
- [ ] **R4** — Only after Q7 and pilot P1 pass with `pilot_witness` recording the fetch: Brian merges the gate PR; synthetic "tell Emma this" from Hamilton and from Becket verified; Monday webhook registered.

## Waiting on Brian

- [ ] Q1 — Emma's MetaMuse address.
- [ ] Q2 — Payload retention (default 90 days after event close).
- [ ] Q3 — Becket and Emma also poll every 15 minutes (recommended).
- [ ] Q5 — Hamilton's Monday creates skip the classification-confidence gate (recommended).
- [ ] Q6 — Whether Hamilton's signals to Brian's own mailbox may carry message bodies (default: no).
- [ ] Q7 — Which transport, if any, gives Hamilton a write path (default: none; Hamilton's writes stay gated).
- [ ] Q8 — `HAMILTON_ACK_DEADLINE_MINUTES` (default 15) and `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES` (default 240).
- [ ] Before R2: Gmail filter for `AGENT_MAIL_FROM`, Hamilton's Dot signal trigger and instructions, and his Admin OS status item on Monday.
- [ ] Dedicated Gmail account and OAuth client for doorbells, signals and alerts.
- [ ] Before household data: Railway PostgreSQL backups on and one restore rehearsed.
