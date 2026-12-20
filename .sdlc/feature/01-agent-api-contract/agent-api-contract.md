# Feature 01 — Agent API Contract (AOS-B07)

**Backlog item:** AOS-B07, Monday board *Admin OS Feature Backlog* (`18444769423`)
**Status:** v1 (Monday pickup) specified, ready for Builder Bot; v2 (REST API) parked · **Deploys on:** Railway (`timmeny-admin-os` service)
**Architect:** Architect Bot · **Approver:** Brian Timmeny · **Verifier:** Verifier Bot · **Security review:** Security Bot
**System context:** [architecture.md](../../architecture/architecture.md), [agent-communication-hub.md](../../architecture/agent-communication-hub.md)

## Outcome

Brian can tell Becket or Hamilton (once pilot P1 passes) "don't forget to tell Emma this" and it becomes one event: the message reaches Emma through Admin OS, Emma's answer comes back the same way, Hamilton is signalled for every step as the orchestrator and acknowledges each one, a time-critical step he misses is escalated by a worker, and nothing unauthorized, expired, duplicated, looping, tampered or silently lost gets through.

## Versions

| | v1 — build now | v2 — parked |
|---|---|---|
| Wake-up | Pushed on acceptance: Gmail knock to MetaMuse and signal to Hamilton, sent from Brian's own Gmail (`gmail.send`-only token, wake-only `[Admin OS] knock`); Devin API wake for Devin | Same |
| Pickup | Two private Monday pickup boards, `Agent Pickup: Household` and `Agent Pickup: Engineering` (Devin only on Engineering), one item per envelope ([pickup-v1-monday.md](./pickup-v1-monday.md)) | Postgres and `/agent/v1` over HTTPS ([PR #50](https://github.com/btimmeny/timmeny-admin-os/pull/50), parked) |
| Identity | Each agent's own Monday user | Per-agent bearer tokens |
| Hamilton writes | Day one, on the board, after pilot P1 | When an HTTPS transport exists (Q7) |
| Shared | Envelope, route table, pipeline checks, state machine, Becket's hardening, Hamilton's signal, orchestrator worker, escalation paths, reason codes | Same |

Brian decided the split on 19 December; nothing in v2 is built until he un-parks it.

## Documents in this folder

| Document | Contents |
|---|---|
| [pickup-v1-monday.md](./pickup-v1-monday.md) | **v1:** the Monday pickup board, lifecycle, identity on Monday, Becket's rules on the board, crash recovery, move to v2 |
| [plan.md](./plan.md) | Build sequence, Railway deployment, rollout through pilots P0 and P1, rollback |
| [task.md](./task.md) | Builder Bot task list with tests and done criteria per task |
| [architecture.md](./architecture.md) | Validation pipeline, state machine and decisions (both versions); modules, data model, endpoints and dispatcher (v2) |
| [message-envelope.md](./message-envelope.md) | Canonical envelope, typed payloads, server-assigned fields, error codes |
| [envelope.schema.json](./envelope.schema.json) | Machine-readable JSON Schema (Draft 2020-12) for a submitted envelope |
| [route-permissions.md](./route-permissions.md) | Route-permission table, scope boundaries, deny-by-default rules, pilot gate |
| [agent-routes.yaml](./agent-routes.yaml) | The route table as the configuration file Builder Bot ships at `config/agent-routes.yaml` |
| [outbound-adapters.md](./outbound-adapters.md) | Adapter interface; `pull`, `devin_wake` (Devin), `gmail_signal` (Hamilton), `doorbell_email` (MetaMuse knock from Brian's Gmail), `monday_graphql`, `monday_status`; dead-letter alerts |
| [hamilton-contract.md](./hamilton-contract.md) | Hamilton's signal-and-`ACK` contract, Monday status fallback and bridge identity rules, callable orchestrator worker, pilot P0 (timed signal path, chat closed) and pilot P1 (write path, independent recipient) |
| [monday-boundary.md](./monday-boundary.md) | Monday native webhook inbound and GraphQL outbound boundary |
| [denial-test-matrix.md](./denial-test-matrix.md) | Concrete denial, control, redelivery, race, crash-recovery and operations tests, synthetic records only |

## In scope

v1 builds every item below except the per-agent bearer tokens (item 2) and the HTTPS endpoints, with the Monday pickup board as the carrier and each agent's Monday user as its identity.

1. Envelope schema, validation and persistence.
2. Per-agent bearer tokens, hashed, revocable.
3. Route-permission table loaded from configuration, deny by default.
4. Events with Hamilton as orchestrator of every `family.*` event, and hub-generated orchestrator copies.
5. Message state machine, delivery acknowledgment (fetched is not received, one redelivery), cancel/expiry race rules, and audit of every transition and denial.
6. Outbound adapters: `pull`, `devin_wake`, `gmail_signal`, `doorbell_email` (knocks sent from Brian's Gmail with a `gmail.send`-only token), `monday_graphql`, `monday_status`; dead-letter alerts to Brian.
7. Dispatcher: inline after commit, startup recovery sweep, plus a sweep endpoint for the Railway cron service.
8. Monday webhook intake and Monday write requests via `system:monday`.
9. The denial test matrix as automated tests.
10. Hamilton's authenticated Gmail signal and timestamped `ACK`, and pilot P0 as a runbook executed by Verifier Bot and Brian after deploy; pilot P1 specified now and run once a Hamilton write transport exists.
11. The callable orchestrator worker (`system:orchestrator_worker`) for time-critical misses, and the ids-and-status Monday fallback under its own principal (`system:hamilton_status`).
12. Server-derived `scope`, inherited `data_classification`, computed `hop_count`; Hamilton-only `on_behalf_of: brian`; payload skepticism rules for every recipient.
13. Crash-recovery behaviour and tests: no lost doorbell after a restart, no repeated downstream action.
14. Operations: 16 KB body limit, mail cap, token rotation, Monday webhook signatures, backup and retention policy.

## Out of scope

- Any route not in the table (for example Devin → Monday, Becket → Monday). Adding one is a reviewed change to `config/agent-routes.yaml`.
- Inbound email parsing. Admin OS never reads replies from email.
- Agent-side configuration inside MetaMuse or ChatGPT beyond the contract they must honour (Brian sets up Hamilton's Gmail filter, Dot trigger and instructions, the pickup board and each agent's Monday user himself).
- An MCP endpoint or GPT Action for agents: private custom MCP connectors are not available on Brian's personal Plus/Pro plan, and a GPT Builder Action does not connect to Hamilton's Dot (Custom GPTs are being retired). No `GET /agent/v1/action-schema.yaml`, no `docs/agent-action-openapi.yaml`.
- v2: the REST pickup, per-agent tokens and a Hamilton HTTPS transport (Q7), until Brian un-parks v2.
- Live data. Every test and pilot record is synthetic.

## Plan and tasks

[plan.md](./plan.md) is how this feature gets built, deployed on Railway and rolled out; [task.md](./task.md) is the task list Builder Bot works through and checks off.

## Acceptance criteria

- Every row of the [denial test matrix](./denial-test-matrix.md) is an automated test that passes; every control row proves the denial is not a blanket refusal.
- A denied submission writes no `agent_messages` row, no `agent_deliveries` row, and sends no email; it writes exactly one `agent_denials` row (v1: and the item shows `Hub status = rejected` with its reason).
- v1: an item on the wrong pickup board is rejected `board_mismatch`, a `household` item on the Engineering board `classification_denied`, and the loader refuses any route putting `devin` or `pilot_witness` on the Household board (PK-16–PK-19).
- Every knock and signal is sent from `AGENT_MAIL_FROM` (Brian's Gmail) with subject `[Admin OS] knock <id>` and the fixed wake-only text; the mailer refuses non-allow-listed recipients and any token scope other than `gmail.send` (DB-10–DB-13). Accepted items wake their recipient inline, before any sweep (DW-*).
- v1: an item whose creator does not map to its `Sender` is rejected `sender_mismatch`; the hub never writes `Picked up` or `Hamilton ack`; an edited accepted item becomes `tampered`; `household` items are refused until Q9 and Security Bot's board review (PK-*).
- A message in any `family.*` event that Hamilton did not send or receive has exactly one `orchestrator_copy` delivery to Hamilton.
- The doorbell email body and subject contain the `request_id` and fixed text only (asserted by test against a payload containing a synthetic marker string that must not appear).
- `/agent/v1` refuses with 503 when `AGENT_HUB_ENABLED` is not `true`; no doorbell is sent when `AGENT_MAIL_ENABLED` is not `true`.
- The existing suite (958 tests at the time of writing) passes unchanged.
- Routes marked `gate: pilot_hamilton_write` refuse with `route_gated` until the gate is enabled in configuration by a PR Brian approves.
- No agent tool schema is served and none marks `POST /agent/v1/messages` non-consequential (AS-01–AS-04); `/mcp` and `/gpt` accept no agent token and `/agent/v1` accepts no API key.
- Hamilton's signal and the Monday status line contain no payload value (HS-01, HB-02); a bridge never marks Hamilton's copy fetched or acked (HB-05); only an accepted `ACK` does (HS-03).
- A fetched-but-unacknowledged delivery stays in the inbox and is redelivered once, for Hamilton's copies too (RD-*); every dead letter alerts Brian (OP-01).
- A restart after saving a handoff still sends its doorbell; a worker restart after a downstream action reconciles instead of repeating it (CR-*).
- `on_behalf_of: brian` is refused from anyone but Hamilton (OB-*); a caller cannot set a scope or classification that differs from the server's (SD-*).
- Pilot P0 is recorded with T0–T4 per run and Brian's outcome; P1, when run, passes only on `pilot_witness`'s recorded fetch.
- `system:pilot_denied` can never receive a delivery: the loader refuses to start if gate `pilot_denied_probe` is not `false` or if any route other than R12 names it.

## Open questions for Brian

| # | Question | Default if unanswered |
|---|---|---|
| Q1 | Emma's MetaMuse email address | Emma's route stays configured but her doorbell is skipped (`EMMA_MAIL_ADDRESS` unset → delivery `dead: not_configured`, alerted); she can still poll her inbox |
| Q2 | Retention of agent payload bodies | Payload body redacted (hash kept) 90 days after the event closes |
| Q3 | Should Becket and Emma also check the pickup board (v2: `/agent/v1/inbox`) on a schedule as a safety net behind the pushed knock? | Recommended: yes, every 15 minutes, matching Becket's existing Monday pickup |
| Q4 | ~~Does a ChatGPT Dot event trigger exist that Admin OS could fire?~~ | Superseded: Hamilton's primary path is now a Gmail signal that triggers his Dot; pilot P0 measures whether it fires with his chat closed |
| Q5 | May Hamilton's Monday create requests skip ADR-0006's classification-confidence gate (keeping the duplicate check and verify-by-read)? See [monday-boundary.md §3](./monday-boundary.md#3-outbound-graphql-writes) | Recommended: yes. If no, every Hamilton create returns `needs_human` |
| Q6 | May Hamilton's signals to Brian's own mailbox carry message bodies? | No: ids, status and routing metadata only |
| Q7 | v2 only: which HTTPS transport, if any, gives Hamilton a path to `/agent/v1`? | None; in v1 he uses the pickup board |
| Q8 | Hamilton's acknowledgment deadline and the time-critical window | 15 minutes; deadlines within 4 hours, and every cancel |
| Q9 | Give each agent (Becket, Emma, Hamilton, Devin, `pilot_witness`) and Admin OS its own Monday user on the pickup boards (Devin and `pilot_witness` on Engineering only)? | Required for v1 identity; until done, the hub refuses to start with shared users mapped, and v1 stays synthetic |
| Q10 | How long pickup items stay on the board after they are terminal | 30 days, then deleted; the ledger keeps ids and hashes |
| Q11 | If P0 ends Slow or Fail, run Hamilton's background orchestration on the OpenAI API in Railway (own principal and Monday user, never `hamilton`)? | Not built; the orchestrator worker covers time-critical misses |

## Review feedback folded in

Hamilton's and Becket's review of PR #49 is folded into this revision. Becket's items harden the hub before R3 and block none of R0–R2.

| From | Item | Where |
|---|---|---|
| Hamilton | Replace the GPT Action with `Railway → authenticated Gmail signal → Hamilton Dot → timestamped ACK`, timed with the chat closed, plus a callable worker | [hamilton-contract.md §1–§7](./hamilton-contract.md#1-connection-paths) |
| Hamilton | Monday fallback carries ids and status only; bridge has its own principal and cannot mark Hamilton's copy seen | v2: [hamilton-contract.md §5](./hamilton-contract.md#5-monday-status-fallback-and-bridge-identity-rules), HB-02, HB-05. v1: bodies on the private pickup board by Brian's decision, limited per [pickup-v1-monday.md §5](./pickup-v1-monday.md#5-message-bodies-on-monday-hamiltons-review-item-2); the hub never writes `Hamilton ack` (PK-06) |
| Hamilton | P1 proven by an independent recipient; no blanket non-consequential write | [hamilton-contract.md §8](./hamilton-contract.md#8-pilot-p1--hamilton-write-path), AS-04 |
| Hamilton | Crash after a downstream action before the reply; restart after save before the doorbell | [denial-test-matrix.md §10a](./denial-test-matrix.md#10a-crash-and-duplicate-work--cr), [plan.md §4](./plan.md#4-rollout) drills D1–D2 |
| Becket | Unacked `delivered` trap, same rule for Hamilton's copies | [architecture.md §5.1](./architecture.md#51-fetched-is-not-received-redelivery), RD-* |
| Becket | Authenticated sender ≠ authorized instruction | [message-envelope.md §7](./message-envelope.md#7-authenticated-is-not-authorized) |
| Becket | Server-derived `scope`, `data_classification`, `hop_count` | [architecture.md §4](./architecture.md#4-validation-pipeline), SD-* |
| Becket | `on_behalf_of: brian` only from Hamilton, logged, hearsay | [route-permissions.md §1](./route-permissions.md#1-rules), OB-* |
| Becket | Cancel-after-ack and already-fetched expiry | [architecture.md §5.2](./architecture.md#52-cancel-and-expiry-races), CX-* |
| Becket | `(sender, dedupe_key)` uniqueness and retention | [architecture.md §2](./architecture.md#2-data-model-migration-0015_agent_hub), DU-06, DU-07 |
| Becket | Dead letters, payload size, backups and retention, token rotation, Monday signatures, Gmail limits | [agent-communication-hub.md §9](../../architecture/agent-communication-hub.md#9-operations), OP-*, MW-09 |
| Becket | Escalation Becket → Brian, Hamilton → Brian, Emma → Sherry | [route-permissions.md §2](./route-permissions.md#2-principals), [message-envelope.md §7](./message-envelope.md#7-authenticated-is-not-authorized) |
