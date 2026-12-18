# Feature 01 — Tasks

**Feature:** [agent-api-contract.md](./agent-api-contract.md) · **Plan:** [plan.md](./plan.md)

Builder Bot works these in order, one PR each, and checks each box when its PR merges. "Tests" names the rows of the [denial test matrix](./denial-test-matrix.md) the PR must add; every PR also keeps the existing suite and the migration round-trip green.

## Build

- [ ] **T1 — Schema and tokens.** Migration `0015_agent_hub` with the tables in [architecture.md §2](./architecture.md#2-data-model-migration-0015_agent_hub); SQLAlchemy models in `adminos/db/models.py`; `scripts/mint_agent_token.py` (prints the token once, stores SHA-256). *Tests:* migration upgrade/downgrade in CI; mint script stores only the hash. *Done when:* `alembic upgrade head` and `downgrade 0014` both pass on PostgreSQL.
- [ ] **T2 — Route table.** Ship [agent-routes.yaml](./agent-routes.yaml) as `config/agent-routes.yaml`; loader and `authorize()` in `adminos/domain/agent_routes.py`; `AGENT_ROUTES_PATH` override; principals upserted at startup; loader guards for `system:pilot_denied` (gate `pilot_denied_probe` must be `false`, R12 its only route, adapter `none`). *Tests:* `RT-01`–`RT-07`. *Done when:* an invalid file stops startup.
- [ ] **T3 — Envelope models.** Pydantic models in `adminos/domain/agent_envelope.py` matching [envelope.schema.json](./envelope.schema.json) and [message-envelope.md](./message-envelope.md). *Tests:* `SC-01`–`SC-03`.
- [ ] **T4 — Submit.** `require_agent_principal` in `adminos/api/agent_security.py`; `POST /agent/v1/messages` running the 23-step pipeline in [architecture.md §4](./architecture.md#4-validation-pipeline); events, orchestrator copies, transitions, denials ledger, rate limit; `AGENT_HUB_ENABLED` switch. *Tests:* `AU-*`, `RO-*` (including `RO-14`–`RO-16`), `DL-01`–`DL-04`, `DU-*`, `HP-*`, `ST-*`, `OR-01`–`OR-07`, `OR-09`. *Done when:* a denied request writes exactly one denial row and nothing else.
- [ ] **T5 — Read endpoints.** `GET /agent/v1/inbox`, `GET /agent/v1/messages/{request_id}` (fetch moves `accepted → delivered` only for the recipient), `GET /agent/v1/events/{event_id}`. *Tests:* `FE-*`, `OR-08`, `OR-10`, `DL-05`, `DL-07`.
- [ ] **T6 — Adapters and dispatcher.** `OutboundAdapter` protocol and registry in `adminos/adapters/outbound/`; `pull` and `sink`; inline dispatch after commit; `POST /agent/v1/dispatch` with `X-Dispatch-Key`; expiry and event closing; a delivery whose principal has no registered adapter goes `dead` (`no_adapter`); document the Railway cron command in the PR. *Tests:* `DS-*`, `DL-06`, `RT-08`.
- [ ] **T7 — Doorbell email.** `DoorbellMailer` in `adminos/adapters/outbound/doorbell_email.py` using `AGENT_MAIL_*`, `gmail.send`, the fixed template in [outbound-adapters.md §4](./outbound-adapters.md#4-doorbell_email--becket-and-emma-metamuse-doorbell--pull); retry schedule; `AGENT_MAIL_ENABLED` switch. *Tests:* `DB-*`.
- [ ] **T8 — Monday boundary.** `POST /webhooks/monday/{path_token}` and the `monday_graphql` adapter per [monday-boundary.md](./monday-boundary.md). *Tests:* `MW-*`, `MO-*`.
- [ ] **T10 — Hamilton's Action schema and read-only tokens.** `docs/agent-action-openapi.yaml` and `GET /agent/v1/action-schema.yaml` per [architecture.md §3.1](./architecture.md#31-hamiltons-gpt-action-schema); `agent_tokens.read_only`, `mint_agent_token.py --label --read-only`, pipeline check 4a; token label in request logs. `docs/gpt-action-openapi.yaml` and `/mcp` unchanged. Can be built any time after T5. *Tests:* `AS-*`, `AU-09`–`AU-11`.
- [ ] **T11 — Hamilton bridge (only if P1 phase A needs it).** `adminos/workers/hamilton_bridge.py` per [architecture.md §3.2](./architecture.md#32-hamilton-bridge-worker-fallback), Railway cron service, `HAMILTON_BRIDGE_ENABLED`, `AGENT_TOKEN_HAMILTON`, `HAMILTON_BRIDGE_MONDAY_ITEM_ID`. Not built unless Brian asks for it after phase A. *Tests:* `HB-*`.
- [ ] **T9 — Documentation.** `.env.example` entries; README API section for `/agent/v1` and Hamilton's Action (schema URL, Bearer API key in GPT Builder); `docs/adr/ADR-0031` from the [decisions](./architecture.md#decisions) Brian accepted; update `.sdlc/architecture/architecture.md` if anything changed during the build.

## Rollout

These are run by Verifier Bot and approved by Brian; Builder Bot does not perform them. Stages are defined in [plan.md §4](./plan.md#4-rollout).

- [ ] **R0** — Security Bot review of T1–T9 complete.
- [ ] **R1** — Hub on in Railway; denial smoke set passes; test tokens revoked.
- [ ] **R2** — Pilot P1 through Hamilton's GPT Action with `AGENT_MAIL_ENABLED=false`, read-first: phase A (one unattended inbox/fetch of a synthetic orchestrator copy) passes before phase B; then **Pass** on three scheduled write runs, or **Attended-only** / **Bridge read-only** recorded and Brian decides on the gate PR. Denial step targets `system:pilot_denied` only.
- [ ] **R3** — Doorbell on; synthetic Becket → Emma handoff completes with Hamilton's copy.
- [ ] **R4** — Brian merges the gate PR; synthetic "tell Emma this" from Hamilton and from Becket verified; Monday webhook registered.

## Waiting on Brian

- [ ] Q1 — Emma's MetaMuse address.
- [ ] Q2 — Payload retention (default 90 days after event close).
- [ ] Q3 — Becket and Emma also poll every 15 minutes (recommended).
- [ ] Q4 — Whether a ChatGPT Dot event trigger exists for Hamilton (default: scheduled runs poll `agentInbox`; no polling worker).
- [ ] Hamilton's Action imported from `/agent/v1/action-schema.yaml` with his `hamilton-action` token as a Bearer API key in GPT Builder, and "Always allow" set for `agentPostMessage` (before R2).
- [ ] Q5 — Hamilton's Monday creates skip the classification-confidence gate (recommended).
- [ ] Dedicated Gmail account and OAuth client for the doorbell.
