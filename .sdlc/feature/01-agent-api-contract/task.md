# Feature 01 — Tasks

**Feature:** [agent-api-contract.md](./agent-api-contract.md) · **Plan:** [plan.md](./plan.md) · **v1 pickup:** [pickup-v1-monday.md](./pickup-v1-monday.md)

Builder Bot works the v1 tasks in order, one PR each, and checks each box when its PR merges. "Tests" names the rows of the [denial test matrix](./denial-test-matrix.md) the PR must add; every PR also keeps the existing suite and the migration round-trip green. v2 is parked: no v2 task starts until Brian un-parks it.

## v1 — build now

- [ ] **V1-T1 — Pickup boards and identity map.** A script (`scripts/create_pickup_board.py`, dry-run by default) that creates or checks both boards' groups, columns and membership (Devin and `pilot_witness` on Engineering only) ([pickup-v1-monday.md §1](./pickup-v1-monday.md#1-the-pickup-boards)); startup check of the board schema; `monday_user_env` per principal and the refusal to start when two principals share a Monday user; the loader's `pickup_board` checks; confirm Monday's long-text limit and record it. *Tests:* `PK-01`, `PK-02`, `PK-19`, `RT-11`.
- [ ] **V1-T2 — Ledger.** Migration `0015_agent_pickup`: `agent_principals`, `agent_events`, `agent_pickup_messages` (`request_id`, `monday_item_id` unique, sender, recipient, type, scope, classification, `on_behalf_of`, `dedupe_key`, `payload_sha256`, `envelope_sha256`, hop, deadline, expiry, state, `after_terminal`; **no payload**; `UNIQUE(sender, dedupe_key)`), `agent_deliveries` (with `acked`), `agent_message_transitions`, `agent_denials`, `hamilton_signals`, `hamilton_signal_acks`, `agent_worker_actions`, `agent_alerts`, `monday_webhook_receipts`. *Done when:* `alembic upgrade head` and `downgrade 0014` pass on PostgreSQL.
- [ ] **V1-T3 — Shared core.** Ship [agent-routes.yaml](./agent-routes.yaml) as `config/agent-routes.yaml` with its loader guards; envelope models matching [envelope.schema.json](./envelope.schema.json); the pipeline checks of [architecture.md §4](./architecture.md#4-validation-pipeline) as a transport-independent function (identity supplied by the caller). Lift what fits from PR #50. *Tests:* `RT-*`, `SC-*`, `RO-*`, `DL-01`–`DL-04`, `DU-*`, `HP-*`, `ST-*`, `SD-*`, `OB-*`, `OR-01`–`OR-07`, `OR-09`, run through the pickup intake.
- [ ] **V1-T4 — Pickup intake and write-back.** Webhooks on both pickup boards (signature where Monday signs it, re-read over GraphQL), creator and change-author mapping, pipeline, hub-column write-back as Admin OS's Monday user, groups, `Picked up` and `Hamilton ack` handling, tamper detection, the board check (`board_mismatch`), `after_terminal` and cancel/expiry rules. *Tests:* `PK-*`, `CX-*`, `MW-*`.
- [ ] **V1-T5 — Push wake, door-knock, Hamilton signal, alerts.** `DoorbellMailer` sending as Brian (`AGENT_MAIL_FROM`, `gmail.send`-only token, scope checked at startup, recipient allow-list), wake-only `[Admin OS] knock` template with `request_id` and pickup item id only; `devin_wake` (Devin API, ids only); every adapter called inline right after acceptance; `gmail_signal` for every Hamilton delivery; alerts to Brian; `AGENT_MAIL_ENABLED`, `HAMILTON_SIGNAL_ENABLED`, `AGENT_MAIL_DAILY_CAP`. *Tests:* `DB-*`, `DW-*`, `HS-*`, `OP-*`.
- [ ] **V1-T6 — Sweep.** `POST /agent/v1/dispatch` (`X-Dispatch-Key`) and a startup sweep: retries, `Submitted` items missed by the webhook, one redelivery after `AGENT_REDELIVERY_MINUTES`, missed time-critical Hamilton acknowledgments → orchestrator worker, expiry, event closing, alerts, pickup item deletion after `AGENT_PICKUP_RETENTION_DAYS`. Document the Railway cron command in the PR. *Tests:* `DS-*`, `RD-*`, `OW-*`, `PK-10`.
- [ ] **V1-T7 — Crash recovery.** The v1 cases of [pickup-v1-monday.md §6](./pickup-v1-monday.md#6-crash-and-duplicate-work-in-v1). *Tests:* `PK-09`, `CR-03`–`CR-05`, `CR-07`.
- [ ] **V1-T8 — Documentation.** `.env.example`; README section on the pickup board, door-knock and Hamilton's signal; MetaMuse and Hamilton standing-authorization text (payload skepticism, check-before-act, escalation Becket → Brian, Hamilton → Brian, Emma → Sherry); `docs/adr/ADR-0031` from the [decisions](./architecture.md#decisions) Brian accepted.

## Rollout

Run by Verifier Bot and approved by Brian; Builder Bot does not perform them. Stages are defined in [plan.md §4](./plan.md#4-rollout).

- [ ] **R0** — Security Bot review of V1-T1–V1-T7 and of the pickup board's membership and column permissions.
- [ ] **R1** — Hub on; denial smoke set on the board passes; restart drill D1 passes.
- [ ] **R2** — Pilot P0 (signal → Dot → `Hamilton ack`, chat closed, timed) and pilot P1 (Hamilton creates items unattended; `pilot_witness` records the pickup). Brian records both outcomes.
- [ ] **R3** — Door-knock on; synthetic Becket → Emma handoff completes on the board with Hamilton's copy acknowledged; redelivery observed; D2 evidence attached.
- [ ] **R4** — Brian merges the gate PR after P1 Pass; synthetic "tell Emma this" from Hamilton and from Becket verified; `household` only after Q9, Security Bot's board review and Brian's approval.

## v2 — parked

Not started until Brian un-parks v2. [PR #50](https://github.com/btimmeny/timmeny-admin-os/pull/50) holds the first REST hub build and will be rebased on this contract then. The v2 tasks are the REST equivalents of v1, specified in [architecture.md](./architecture.md):

- T1 schema and per-agent tokens · T2 route table · T3 envelope models · T4 `POST /agent/v1/messages` · T5 inbox, fetch and events · T6 adapters and dispatcher · T7 doorbell and alerts · T8 Monday boundary · T10 Hamilton signal with `ACK` on his status item · T11 orchestrator worker and Monday status fallback (`system:hamilton_status`) · T12 crash recovery · T9 docs. Rows `AU-*`, `FE-*`, `AS-*`, `HB-*` and `CR-01`/`CR-02`/`CR-06` belong to v2.

## Waiting on Brian

- [ ] Q1 — Emma's MetaMuse address.
- [ ] Q2 — v2 payload retention in Postgres (default 90 days after event close).
- [ ] Q3 — Becket and Emma also poll the pickup board every 15 minutes (recommended; Becket already polls Monday on that schedule).
- [ ] Q5 — Hamilton's Monday To Do creates skip the classification-confidence gate (recommended).
- [ ] Q6 — Whether Hamilton's signals may carry message bodies (default: no; he reads them on the board).
- [ ] Q7 — v2 only: which HTTPS transport, if any, Hamilton uses.
- [ ] Q8 — `HAMILTON_ACK_DEADLINE_MINUTES` (default 15) and `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES` (default 240).
- [ ] Q9 — A separate Monday user for each agent (Devin included) and for Admin OS on the pickup boards (required before R3 for Becket and Emma, and before any `household` item).
- [ ] Q10 — Pickup item retention after an item is terminal (default 30 days).
- [ ] Q11 — After P0: whether to add the optional Hamilton API worker (OpenAI API on Railway).
- [ ] Before R1: create both pickup boards with the right members and register their webhooks; Devin API key and wake session; a `gmail.send`-only OAuth grant on Brian's own Gmail for knocks, signals and alerts.
- [ ] Before R2: Gmail filter `from:me subject:"[Admin OS] knock"`, Hamilton's Dot signal trigger and instructions (knock guardrail, rule 1).
- [ ] Before household data: Railway PostgreSQL backups on and one restore rehearsed.
