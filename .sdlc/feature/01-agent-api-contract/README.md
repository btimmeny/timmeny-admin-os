# Feature 01 — Agent API Contract (AOS-B07)

**Backlog item:** AOS-B07, Monday board *Admin OS Feature Backlog* (`18444769423`)
**Status:** Specified, ready for Builder Bot
**Architect:** Architect Bot · **Approver:** Brian Timmeny · **Verifier:** Verifier Bot · **Security review:** Security Bot
**System context:** [architecture.md](../../architecture/architecture.md), [agent-communication-hub.md](../../architecture/agent-communication-hub.md)

## Outcome

Brian can tell Hamilton or Becket "don't forget to tell Emma this" and it becomes one event: the message reaches Emma through Admin OS, Emma's answer comes back the same way, Hamilton sees every step as the orchestrator, and nothing unauthorized, expired, duplicated, looping or tampered gets through.

## Documents in this folder

| Document | Contents |
|---|---|
| [architecture.md](./architecture.md) | Feature architecture: modules, data model, endpoints, validation pipeline, dispatcher, decisions |
| [message-envelope.md](./message-envelope.md) | Canonical envelope, typed payloads, server-assigned fields, error codes |
| [envelope.schema.json](./envelope.schema.json) | Machine-readable JSON Schema (Draft 2020-12) for a submitted envelope |
| [route-permissions.md](./route-permissions.md) | Route-permission table, scope boundaries, deny-by-default rules, pilot gate |
| [agent-routes.yaml](./agent-routes.yaml) | The route table as the configuration file Builder Bot ships at `config/agent-routes.yaml` |
| [outbound-adapters.md](./outbound-adapters.md) | Adapter interface; `pull`, `doorbell_email` (MetaMuse Doorbell + Pull), `monday_graphql`, `sink` |
| [hamilton-contract.md](./hamilton-contract.md) | Hamilton's HTTPS contract and pilot check P1 for the unattended Railway write path |
| [monday-boundary.md](./monday-boundary.md) | Monday native webhook inbound and GraphQL outbound boundary |
| [denial-test-matrix.md](./denial-test-matrix.md) | Concrete denial and control tests, synthetic records only |

## In scope

1. Envelope schema, validation and persistence.
2. Per-agent bearer tokens, hashed, revocable.
3. Route-permission table loaded from configuration, deny by default.
4. Events with Hamilton as orchestrator of every `family.*` event, and hub-generated orchestrator copies.
5. Message state machine and audit of every transition and denial.
6. Outbound adapters: `pull`, `doorbell_email`, `monday_graphql`, `sink`.
7. Dispatcher: inline after commit, plus a sweep endpoint for the Railway cron service.
8. Monday webhook intake and Monday write requests via `system:monday`.
9. The denial test matrix as automated tests.
10. Hamilton pilot check P1 as a runbook executed by Verifier Bot and Brian after deploy.

## Out of scope

- Any route not in the table (for example Devin ↔ Becket/Emma, Becket → Monday). Adding one is a reviewed change to `config/agent-routes.yaml`.
- Inbound email parsing. Admin OS never reads replies from email.
- Agent-side configuration inside MetaMuse or ChatGPT beyond the contract they must honour.
- Live data. Every test and pilot record is synthetic.

## Build order for Builder Bot

Each step is one PR with its tests; each leaves `pytest` green and the hub disabled by default (`AGENT_HUB_ENABLED=false`).

| Step | Deliverable | Tests from the matrix |
|---|---|---|
| 1 | Migration `0015_agent_hub`, models, token mint script `scripts/mint_agent_token.py` | Migration round-trip in CI |
| 2 | `config/agent-routes.yaml` + loader `adminos/domain/agent_routes.py` (startup refuses an invalid file) | `RT-*` |
| 3 | Envelope models `adminos/domain/agent_envelope.py` matching `envelope.schema.json` | `SC-*` |
| 4 | `require_agent_principal` in `adminos/api/agent_security.py`; `POST /agent/v1/messages` with the full validation pipeline; events and orchestrator copies; denials ledger | `AU-*`, `RO-*`, `DL-*`, `DU-*`, `HP-*`, `ST-*`, `OR-*` |
| 5 | Inbox, fetch, event timeline endpoints | `FE-*` |
| 6 | Adapter interface, `pull`, `sink`, dispatcher, `POST /agent/v1/dispatch` | `DS-*` |
| 7 | `doorbell_email` adapter `adminos/adapters/outbound/doorbell_email.py` | `DB-*` |
| 8 | Monday webhook intake and `monday_graphql` adapter | `MW-*`, `MO-*` |
| 9 | `.env.example`, README API section, `docs/adr/ADR-0031` from the decisions in [architecture.md](./architecture.md#decisions) | — |

## Acceptance criteria

- Every row of the [denial test matrix](./denial-test-matrix.md) is an automated test that passes; every control row proves the denial is not a blanket refusal.
- A denied submission writes no `agent_messages` row, no `agent_deliveries` row, and sends no email; it writes exactly one `agent_denials` row.
- A message in any `family.*` event that Hamilton did not send or receive has exactly one `orchestrator_copy` delivery to Hamilton.
- The doorbell email body and subject contain the `request_id` and fixed text only (asserted by test against a payload containing a synthetic marker string that must not appear).
- `/agent/v1` refuses with 503 when `AGENT_HUB_ENABLED` is not `true`; no doorbell is sent when `AGENT_MAIL_ENABLED` is not `true`.
- The existing suite (958 tests at the time of writing) passes unchanged.
- Routes marked `gate: pilot_hamilton_write` refuse with `route_gated` until the gate is enabled in configuration by a PR Brian approves.

## Open questions for Brian

| # | Question | Default if unanswered |
|---|---|---|
| Q1 | Emma's MetaMuse email address | Emma's route stays configured but her doorbell is skipped (`EMMA_MAIL_ADDRESS` unset → delivery `failed: not_configured`); she can still poll her inbox |
| Q2 | Retention of agent payload bodies | Payload body redacted (hash kept) 90 days after the event closes |
| Q3 | Should Becket and Emma also poll `/agent/v1/inbox` on a schedule as a fallback to email? | Recommended: yes, every 15 minutes, matching Becket's existing Monday pickup |
| Q4 | Does a ChatGPT Dot event trigger exist that Admin OS could fire (for example an email to Hamilton)? | Hamilton stays `pull` on its scheduled runs |
| Q5 | May Hamilton's Monday create requests skip ADR-0006's classification-confidence gate (keeping the duplicate check and verify-by-read)? See [monday-boundary.md §3](./monday-boundary.md#3-outbound-graphql-writes) | Recommended: yes. If no, every Hamilton create returns `needs_human` |
