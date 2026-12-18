# Feature 01 — Agent API Contract (AOS-B07)

**Backlog item:** AOS-B07, Monday board *Admin OS Feature Backlog* (`18444769423`)
**Status:** Specified, ready for Builder Bot · **Deploys on:** Railway (`timmeny-admin-os` service)
**Architect:** Architect Bot · **Approver:** Brian Timmeny · **Verifier:** Verifier Bot · **Security review:** Security Bot
**System context:** [architecture.md](../../architecture/architecture.md), [agent-communication-hub.md](../../architecture/agent-communication-hub.md)

## Outcome

Brian can tell Hamilton or Becket "don't forget to tell Emma this" and it becomes one event: the message reaches Emma through Admin OS, Emma's answer comes back the same way, Hamilton sees every step as the orchestrator, and nothing unauthorized, expired, duplicated, looping or tampered gets through.

## Documents in this folder

| Document | Contents |
|---|---|
| [plan.md](./plan.md) | Build sequence, Railway deployment, rollout through pilot P1, rollback |
| [task.md](./task.md) | Builder Bot task list with tests and done criteria per task |
| [architecture.md](./architecture.md) | Feature architecture: modules, data model, endpoints, validation pipeline, dispatcher, decisions |
| [message-envelope.md](./message-envelope.md) | Canonical envelope, typed payloads, server-assigned fields, error codes |
| [envelope.schema.json](./envelope.schema.json) | Machine-readable JSON Schema (Draft 2020-12) for a submitted envelope |
| [route-permissions.md](./route-permissions.md) | Route-permission table, scope boundaries, deny-by-default rules, pilot gate |
| [agent-routes.yaml](./agent-routes.yaml) | The route table as the configuration file Builder Bot ships at `config/agent-routes.yaml` |
| [outbound-adapters.md](./outbound-adapters.md) | Adapter interface; `pull`, `doorbell_email` (MetaMuse Doorbell + Pull), `monday_graphql`, `sink` |
| [hamilton-contract.md](./hamilton-contract.md) | Hamilton's MCP contract (`POST /agent/v1/mcp`, connector-held token, scheduled polling, attended-only fallback) and pilot check P1 for the unattended Railway write path |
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
11. Per-agent MCP endpoint `POST /agent/v1/mcp` with tools `agent_inbox`, `agent_get_message`, `agent_get_event`, `agent_post_message` over the same service layer; existing `/mcp` unchanged.

## Out of scope

- Any route not in the table (for example Devin ↔ Becket/Emma, Becket → Monday). Adding one is a reviewed change to `config/agent-routes.yaml`.
- Inbound email parsing. Admin OS never reads replies from email.
- Agent-side configuration inside MetaMuse or ChatGPT beyond the contract they must honour (Brian adds Hamilton's connector and token himself).
- A polling worker for Hamilton; his scheduled runs poll through `agent_inbox`.
- Live data. Every test and pilot record is synthetic.

## Plan and tasks

[plan.md](./plan.md) is how this feature gets built, deployed on Railway and rolled out; [task.md](./task.md) is the task list Builder Bot works through and checks off.

## Acceptance criteria

- Every row of the [denial test matrix](./denial-test-matrix.md) is an automated test that passes; every control row proves the denial is not a blanket refusal.
- A denied submission writes no `agent_messages` row, no `agent_deliveries` row, and sends no email; it writes exactly one `agent_denials` row.
- A message in any `family.*` event that Hamilton did not send or receive has exactly one `orchestrator_copy` delivery to Hamilton.
- The doorbell email body and subject contain the `request_id` and fixed text only (asserted by test against a payload containing a synthetic marker string that must not appear).
- `/agent/v1` refuses with 503 when `AGENT_HUB_ENABLED` is not `true`; no doorbell is sent when `AGENT_MAIL_ENABLED` is not `true`.
- The existing suite (958 tests at the time of writing) passes unchanged.
- Routes marked `gate: pilot_hamilton_write` refuse with `route_gated` until the gate is enabled in configuration by a PR Brian approves.
- Every `agent_post_message` call on `/agent/v1/mcp` returns the same code and writes the same rows as the equivalent `POST /agent/v1/messages`; `/mcp` accepts no agent token and `/agent/v1/mcp` accepts no API key.
- `system:pilot_denied` can never receive a delivery: the loader refuses to start if gate `pilot_denied_probe` is not `false` or if any route other than R12 names it.

## Open questions for Brian

| # | Question | Default if unanswered |
|---|---|---|
| Q1 | Emma's MetaMuse email address | Emma's route stays configured but her doorbell is skipped (`EMMA_MAIL_ADDRESS` unset → delivery `failed: not_configured`); she can still poll her inbox |
| Q2 | Retention of agent payload bodies | Payload body redacted (hash kept) 90 days after the event closes |
| Q3 | Should Becket and Emma also poll `/agent/v1/inbox` on a schedule as a fallback to email? | Recommended: yes, every 15 minutes, matching Becket's existing Monday pickup |
| Q4 | Does a ChatGPT Dot event trigger exist that Admin OS could fire (for example an email to Hamilton)? | Hamilton stays `pull`: each scheduled run calls `agent_inbox(include_copies=true)` on `/agent/v1/mcp`; no Railway polling worker |
| Q5 | May Hamilton's Monday create requests skip ADR-0006's classification-confidence gate (keeping the duplicate check and verify-by-read)? See [monday-boundary.md §3](./monday-boundary.md#3-outbound-graphql-writes) | Recommended: yes. If no, every Hamilton create returns `needs_human` |
