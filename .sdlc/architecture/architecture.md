# Timmeny Admin OS v1.0 — System Architecture

**Status:** Living document, kept current with every architectural change
**Owner:** Architect Bot, reviewed by Brian Timmeny
**Service version at time of writing:** `0.6.0` (`main.py`)
**Supporting documents:** [Agent communication hub](./agent-communication-hub.md)
**Features:** [01 — Agent API contract](../feature/01-agent-api-contract/agent-api-contract.md)

## 1. What Admin OS is

Admin OS is a FastAPI service on Railway, backed by PostgreSQL, that sits between AI agents and Brian's systems of record. The agents reason and talk; Admin OS owns the process, the durable state, every write to a system of record, verification, and audit.

v1.0 adds one responsibility to the service that already exists: **Admin OS becomes the communication hub between Brian's agents.** Hamilton, Becket, Emma and Devin never talk to each other directly. Every message is a record in Admin OS that is authenticated, routed against a permission table, delivered through an adapter, and audited, and every family handoff keeps Hamilton in the loop as the orchestrator.

The hub ships in two versions (Brian's decision, 19 December). **v1, built now:** a Gmail door-knock wakes each agent and a private **Monday pickup board** carries the message envelope; every agent, Hamilton included, reads and writes items as its own Monday user, and Admin OS validates each item, writes the server-derived fields back, sends the door-knocks and keeps an id-and-hash ledger in PostgreSQL ([pickup-v1-monday.md](../feature/01-agent-api-contract/pickup-v1-monday.md)). **v2, parked:** the pickup moves to PostgreSQL and the `/agent/v1` REST API with per-agent tokens. The envelope, routes, checks and safety rules are the same in both.

```mermaid
flowchart LR
    subgraph Agents
        H["Hamilton<br/>ChatGPT Dot, background runtime<br/>orchestrator"]
        B["Becket<br/>MetaMuse<br/>becket@muse.ai"]
        E["Emma<br/>MetaMuse"]
        D["Devin<br/>engineering"]
        G["Custom GPT / MCP client<br/>admin review"]
    end

    subgraph Railway["Railway: timmeny-admin-os"]
        API["FastAPI app<br/>main.py + adminos/"]
        HUB["Agent communication hub<br/>/agent/v1"]
        PG[("PostgreSQL")]
    end

    MON["Monday.com<br/>GraphQL + webhooks"]
    PB["Monday pickup boards (v1)<br/>Household | Engineering"]
    GM["Brian's Gmail<br/>gmail.modify (Admin OS)<br/>HAMILTON_SIGNAL_ADDRESS"]
    AM["Brian's Gmail as sender<br/>gmail.send-only token<br/>[Admin OS] knock"]

    G -- "HTTPS API key / MCP" --> API
    B -- "v1: items as own Monday user" --> PB
    E -- "v1: items as own Monday user" --> PB
    H -- "v1: items + Hamilton ack" --> PB
    D -- "v1: Engineering board only" --> PB
    HUB -- "Devin API wake, ids only" --> D
    PB -- "webhook + GraphQL re-read" --> HUB
    HUB -- "hub columns only" --> PB
    HUB -- "[Admin OS] knock (ids only) to MetaMuse and Hamilton; alerts" --> AM
    AM -. "email" .-> B
    AM -. "email" .-> E
    AM -. "knock signal (from Brian to himself)" .-> GM
    GM -. "wakes Dot (Gmail trigger)" .-> H
    API --- PG
    HUB --- PG
    API -- "GraphQL" --> MON
    HUB -- "GraphQL (verified writes)" --> MON
    MON -- "webhook (untrusted hint)" --> HUB
    API -- "Gmail API" --> GM
```

## 2. Principles that govern every component

1. **The agents are stateless; Admin OS is stateful.** Nothing an agent says survives unless Admin OS records it.
2. **Admin OS owns every write to a system of record.** Monday and Brian's Gmail are written only through Admin OS adapters with idempotency and verification ([ADR-0002](../../docs/adr/ADR-0002-monday-identity-and-idempotency.md), [ADR-0006](../../docs/adr/ADR-0006-approval-gate-and-verified-writes.md)).
3. **Fail closed.** An unconfigured secret refuses service (`require_api_key` returns 503); an unknown route is denied; an unverifiable claim is not acted on.
4. **Email is a doorbell, never a carrier.** No payload, secret, or household detail travels by email. Email only tells a MetaMuse agent that something is waiting, or tells Hamilton (ids and status, never a payload field) that something happened; content moves on the private pickup board (v1) or over authenticated HTTPS (v2).
5. **Hamilton is the orchestrator.** Every agent-to-agent event involving the family agents is visible to Hamilton, enforced by the hub, not by the sender's good behaviour. He is signalled for every copy, and a callable worker covers a missed time-critical acknowledgment.
6. **Deny by default.** A sender may reach a recipient only through a route the permission table names, for the message types and scopes it names.
7. **Every external write is idempotent and verified.** Retries do not duplicate; a write is not reported done until it is read back.
8. **Human authority is preserved.** Standing authorizations are explicit, scoped and recorded; anything outside them escalates to the agent's human (Becket → Brian, Hamilton → Brian, Emma → Sherry). No bot approves its own rollout.
9. **Authenticated is not authorized.** Every recipient treats payloads as untrusted data and checks its own authorization per message; the hub derives `scope`, inherited `data_classification` and `hop_count` itself, and only Hamilton may assert `on_behalf_of: brian` (hearsay, logged distinctly).
10. **Nothing fails silently.** Fetched is not received: unacknowledged deliveries stay visible and are redelivered once; dead letters and missed acknowledgments alert Brian.

## 3. Components

### 3.1 FastAPI application (`main.py`, `adminos/`)

| Area | Location | Responsibility |
|---|---|---|
| Legacy todo API | `main.py` | `/todos`, `/key-initiatives`, `/todos/metadata`, bulk metadata updates against Monday (pre-database surface, optional `verify_api_key`) |
| Admin | `adminos/api/admin.py` | `/admin/db-status`, `/admin/capabilities`, `/admin/gmail/*`, `/admin/classify`, `/admin/review-queue`, `/admin/monday/*` |
| Review engine | `adminos/api/review.py`, `adminos/api/actions.py` | Review runs, plans, decisions, action prepare/execute/verify/retry |
| Learning and rules | `adminos/api/learning.py`, `adminos/api/rules.py` | Learning events, candidate rules, versioned rulebook, rule preview |
| Playbooks and sessions | `adminos/api/playbook.py`, `adminos/api/session.py` | Versioned playbooks, assistant sessions |
| GPT contract | `adminos/api/schema.py`, `docs/gpt-action-openapi.yaml` | Serves the OpenAPI Action contract the Custom GPT imports ([ADR-0016](../../docs/adr/ADR-0016-a-contract-that-cannot-go-stale.md)) |
| MCP | `adminos/api/mcp.py`, `adminos/mcp/` | Streamable HTTP MCP at `POST /mcp`, guided-review tools ([ADR-0028](../../docs/adr/ADR-0028-the-client-reads-the-mailbox-and-admin-os-owns-the-process.md)) |
| Domain | `adminos/domain/` | Business rules, state machines, review/playbook/rule stores |
| Adapters | `adminos/adapters/monday.py`, `adminos/adapters/gmail.py` | Monday GraphQL (`MondayClient`, `MondayWriter`), Gmail API (`GmailClient`) |
| Persistence | `adminos/db/models.py`, `adminos/db/migrations/` | SQLAlchemy models, Alembic migrations `0001`–`0014` |
| **Agent hub (new, feature 01)** | `adminos/api/agents.py`, `adminos/domain/agent_*.py`, `adminos/adapters/outbound/` | Envelope validation, route permissions, events, deliveries, outbound adapters, Monday webhook intake |
| **Hamilton signal (new, feature 01)** | `adminos/adapters/outbound/gmail_signal.py`, `adminos/domain/hamilton_signals.py` | Signal email per Hamilton delivery (ids, status, routing metadata; no payload) and recording his `Hamilton ack` on the pickup item (v2: `ACK` on his status item). No agent tool schema is served |
| **Orchestrator worker (new, feature 01)** | `adminos/workers/orchestrator.py` | `system:orchestrator_worker`: called by the dispatcher (or on demand) when Hamilton misses a time-critical `ACK`; alerts Brian and notifies the sender; never acts as Hamilton |
| **Hamilton status fallback (feature 01, v2 only)** | `adminos/adapters/outbound/monday_status.py` | `system:hamilton_status`: ids-and-status lines on Hamilton's Monday status item when the signal is dead or Brian enables it; never marks Hamilton's deliveries |

### 3.2 PostgreSQL

Railway-managed PostgreSQL holds Admin OS's operational state: evidence, classifications, external mappings, workflow runs, review runs and actions, learning events, rules and versions, playbook revisions, assistant sessions, guided reviews. Feature 01 adds the agent tables (`agent_principals`, `agent_tokens`, `agent_events`, `agent_messages`, `agent_deliveries`, `agent_message_transitions`, `agent_denials`, `hamilton_signals`, `hamilton_signal_acks`, `agent_worker_actions`, `agent_bridge_posts`, `agent_alerts`, `monday_webhook_receipts`) in migration `0015` (or a follow-up if `0015` merges first).

Backups and retention: daily Railway PostgreSQL backups kept 14 days, access limited to Brian, and a restore rehearsed on a non-production copy before household agent traffic is allowed. Agent payload bodies are redacted 90 days after their event closes (Q2); message rows and their `(sender, dedupe_key)` are not deleted.

Migrations run as Railway's pre-deploy command (`scripts/migrate.sh` → `alembic upgrade head`), so a failed migration stops the deploy. CI applies, rolls back and re-applies the whole chain against real PostgreSQL.

### 3.3 Monday.com

Monday owns executable work: tasks, status, owners, due dates and completion ([80 — Monday Architecture](../../docs/80-Monday-Architecture.md)). Admin OS reaches it two ways:

- **Outbound GraphQL** through `adminos/adapters/monday.py`, with every create following reserve → recover → write → verify → activate on the `Admin OS ID` column (ADR-0002).
- **Inbound native webhooks (new, feature 01)** at `POST /webhooks/monday/{path_token}`. A webhook is an untrusted hint: its signature is verified when Monday signs it, and Admin OS re-reads the item over GraphQL before anything is recorded or routed.
- **Agent pickup boards (new, feature 01, v1)** `Agent Pickup: Household` (`AGENT_PICKUP_BOARD_ID_HOUSEHOLD`) and `Agent Pickup: Engineering` (`AGENT_PICKUP_BOARD_ID_ENGINEERING`): private, one item per message envelope (including `Payload`), members limited to Brian, each agent's own Monday user and Admin OS, with Devin and `pilot_witness` on Engineering only and household data never on Engineering; Admin OS writes only its hub columns; items deleted 30 days after they are terminal (Q10). The only Monday boards that hold agent message content.
- **Hamilton's Admin OS status item (v2, parked)** `HAMILTON_STATUS_MONDAY_ITEM_ID`: Hamilton's `ACK` lines and, as fallback, Admin OS's status lines. **Ids and status only**; never a message body.

Boards in scope are configuration: `TODO_BOARD_ID` (To Do List), `MONDAY_ADMIN_OS_CONFIG_BOARD_ID` (Admin OS Config). The Admin OS Feature Backlog board (`18444769423`) is the engineering backlog and is not read or written by the service.

### 3.4 Gmail — one account, two separate grants

| Grant | Credentials | Scope | Purpose |
|---|---|---|---|
| Brian's mailbox | `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | `gmail.modify` | Evidence intake, labelling, archive/trash dispositions; writes gated by `GMAIL_WRITE_ENABLED` ([ADR-0003](../../docs/adr/ADR-0003-gmail-access-and-retention.md)) |
| **Knock sender (new)**, also Brian's Gmail | `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN`, `AGENT_MAIL_FROM=brian.timmeny@gmail.com` | `gmail.send` only, checked at startup | Wake-only `[Admin OS] knock` emails to MetaMuse agents and Hamilton, alerts to Brian; allow-listed recipients and fixed templates only; capped at `AGENT_MAIL_DAILY_CAP`. Never reads mail. |

The grants never share credentials. Brian confirmed that a knock from any address other than his own Gmail does not wake Hamilton, Becket or Emma, so knocks are sent as Brian through a second, `gmail.send`-only grant; the knock text says it is automated and not from Brian, and every agent reads the real sender from the pickup item. The OAuth client is published **In production** for the reason ADR-0003 gives (a Testing-status refresh token expires in 7 days).

### 3.5 AI clients and agents

| Principal | Runtime | Reaches Admin OS by | Admin OS reaches it by | Role |
|---|---|---|---|---|
| Custom GPT / MCP client | ChatGPT | OpenAPI Action or `POST /mcp`, `TIMMENY_OS_API_KEY` | n/a (request/response) | Guided admin review |
| `hamilton` | ChatGPT Dot, scheduled and event-triggered background runs | v1: the pickup board through his existing Monday access, as his own Monday user (no HTTPS path: a GPT Builder Action does not connect to a Dot and Custom GPTs are being retired; personal Plus/Pro has no private MCP connectors). He acknowledges each signal with `Hamilton ack` on the item | Authenticated Gmail signal to `HAMILTON_SIGNAL_ADDRESS`, timed by pilot P0; callable worker for time-critical misses | **Orchestrator** of family events (escalates to Brian); writes gated until pilot P1 passes on the board |
| `pilot_witness` | Verifier Bot | v1: pickup board as its own Monday user; v2: HTTPS token | Pull | Independent synthetic recipient for pilots P0 and P1 |
| `becket` | MetaMuse (`becket@muse.ai`) | v1: pickup board as own Monday user; v2: HTTPS, agent bearer token | Door-knock email carrying ids, then Becket picks up | Family agent; escalates to Brian |
| `emma` | MetaMuse | v1: pickup board as own Monday user; v2: HTTPS, agent bearer token | Door-knock email carrying ids, then Emma picks up | Family agent; escalates to **Sherry** |
| `devin` | Devin sessions | v1: Engineering pickup board only, as its own Monday user; v2: HTTPS, agent bearer token | Devin API wake (ids only), seconds after acceptance | Engineering only, never household data |
| `system:monday` | Admin OS itself | Monday webhook intake | GraphQL adapter | System participant for Monday notices and writes |
| `system:orchestrator_worker`, `system:hamilton_status` | Admin OS itself | n/a | n/a | Worker and bridge, each its own principal, never `hamilton` |

In v1 an agent's identity is its own Monday user on the pickup board. In v2, agent tokens are per principal and separate from `TIMMENY_OS_API_KEY`. The existing API key keeps protecting the GPT/MCP surface (`/mcp` and `/gpt` are unchanged); it is not accepted on `/agent/v1`.

## 4. Agent communication hub (summary)

Full design: [agent-communication-hub.md](./agent-communication-hub.md). Contract: [feature 01](../feature/01-agent-api-contract/agent-api-contract.md).

- One envelope for every agent message: `request_id`, `event_id`, `reply_ref`, `sender`, `recipient`, `message_type`, typed `payload`, `scope`, `data_classification`, `deadline`, `expires_at`, `dedupe_key`, `hop_count`.
- **Event:** what Brian means by "that becomes a whole event". Saying "tell Emma this" to Becket (or, once his write transport passes P1, to Hamilton) opens one event; every message that follows belongs to it. Hamilton is the orchestrator of every family event and receives a hub-generated read-only copy of every message in it that he did not send.
- Routes are a deny-by-default permission table in configuration (`config/agent-routes.yaml`).
- Outbound adapters: `gmail_signal` (Hamilton), `devin_wake` (Devin), `pull` (`pilot_witness`), `doorbell_email` (Becket, Emma), `monday_graphql` (`system:monday`), `monday_status` (Hamilton fallback).
- A delivery is complete only when acknowledged; unacknowledged deliveries (including Hamilton's copies) stay visible and are redelivered once; dead letters alert Brian.
- Escalation: Becket → Brian, Hamilton → Brian, Emma → Sherry.
- Hop limit 6 per event chain; acks, notices and orchestrator copies cannot be replied to.

## 5. Trust boundaries

```mermaid
flowchart TB
    subgraph T0["Trusted: Railway service + PostgreSQL"]
        HUB["Hub: authN, routing, state, audit"]
    end
    subgraph T1["Authenticated principals"]
        B[becket]; E[emma]; D[devin]; W[pilot_witness]
    end
    subgraph T1b["Signalled principal (no token in v1)"]
        H[hamilton]
    end
    subgraph T2["Untrusted inputs"]
        MAIL["Inbound email to MetaMuse<br/>(could be forged)"]
        WH["Monday webhook bodies"]
    end
    T1 -- "bearer token → principal; body sender must match" --> T0
    T2 -- "hint only; nothing acted on until re-read over an authenticated channel" --> T0
    T0 -- "signal: ids + status" --> T1b
    T1b -- "v1: items and Hamilton ack on the pickup board, as his own Monday user" --> T0
```

- A principal is established only by its bearer token. The `sender` field is a claim the hub checks against the token, never a source of identity.
- A knock can be forged by anyone, and every real knock comes from Brian's own address, so a knock is wake-only and never an instruction from Brian. It carries only ids; the recipient acts only on a hub-accepted pickup item and reads the sender and any `on_behalf_of` from it.
- A Monday webhook body can be forged by anyone who learns the path. It is never acted on directly; the item is re-read over GraphQL with Admin OS's own token.
- Payloads tagged `household` never route to `devin`. Engineering routes accept `engineering` or `synthetic` data only.
- **Authenticated sender ≠ authorized instruction.** Payloads are untrusted data for every recipient, which re-checks its own scope and action authorization per message ([agent-communication-hub.md §8](./agent-communication-hub.md#8-payload-skepticism-authenticated-is-not-authorized)).
- `scope`, inherited `data_classification` and `hop_count` are derived by the hub from the route table and the event, never taken from the caller's envelope. Only Hamilton's token may assert `on_behalf_of: brian`; it is logged distinctly and means "Hamilton says Brian said".
- A Hamilton signal is a knock from Brian's address; it carries no payload and is not an instruction. A forged signal can only make Hamilton look at an item; acknowledging it yields `unknown_signal` and an alert, nothing else.
- Household data cannot reach Devin: Devin's Monday user is not a member of the Household board, and the hub refuses `household` items on Engineering.
- Bridges and workers (`system:hamilton_status`, `system:orchestrator_worker`) are their own principals; they can never act as Hamilton or mark his deliveries seen.

## 6. Configuration

Existing (`.env.example`):

| Variable | Purpose |
|---|---|
| `TIMMENY_OS_API_KEY` | API key for GPT/MCP/admin routes; unset means coordination routes refuse (503) |
| `MONDAY_API_TOKEN` | Monday GraphQL token |
| `TODO_BOARD_ID`, `TODO_GROUP_ID` | To Do List board (`8962223984`) and creation group |
| `MONDAY_ADMIN_OS_CONFIG_BOARD_ID` | Admin OS Config board (`18424609108`) |
| `GS_TODO_BOARD_ID`, `GS_TODO_GROUP_ID`, `GS_KEY_INITIATIVES_GROUP_ID` | GS board for the legacy todo API |
| `DATABASE_URL` | PostgreSQL; unset runs without persistence |
| `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | Brian's mailbox (intake) |
| `GMAIL_WRITE_ENABLED` | Gmail writes off unless `true` |
| `CAPABILITIES_PATH`, `ASSISTANT_PLAYBOOK_PATH`, `REVIEW_PLAYBOOK_PATH` | Configuration overrides |
| `LOG_LEVEL` | Logging |

Added by feature 01:

| Variable | Purpose |
|---|---|
| `AGENT_HUB_ENABLED` | `false` by default; `/agent/v1` returns 503 until set |
| `AGENT_ROUTES_PATH` | Override for `config/agent-routes.yaml` |
| `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN` | Second OAuth grant on Brian's own Gmail, `gmail.send` only, for knocks, signals and alerts |
| `AGENT_MAIL_FROM` | `brian.timmeny@gmail.com` (knocks from any other address do not wake the agents) |
| `DEVIN_API_KEY`, `DEVIN_WAKE_SESSION_ID`, `DEVIN_WAKE_ENABLED` | Devin wake: API key, the Backlog Manager conversation woken, on/off (default off) |
| `AGENT_MAIL_ENABLED` | `false` by default; doorbells are recorded but not sent until set |
| `EMMA_MAIL_ADDRESS` | Emma's MetaMuse address (Becket's, `becket@muse.ai`, is in the routes file) |
| `MONDAY_WEBHOOK_PATH_TOKEN` | Unguessable path segment for the Monday webhook URL |
| `AGENT_DISPATCH_KEY` | Key for the dispatcher sweep endpoint, called by the Railway cron service |
| `HAMILTON_SIGNAL_ENABLED`, `HAMILTON_SIGNAL_ADDRESS` | Hamilton's signal on/off (default off, independent of `AGENT_MAIL_ENABLED`) and the mailbox his Dot watches |
| `HAMILTON_ACK_DEADLINE_MINUTES`, `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES` | `ack_by` after a signal (default 15) and what counts as time-critical (deadline within 240 minutes, or a cancel) |
| `AGENT_PICKUP_BOARD_ID_HOUSEHOLD`, `AGENT_PICKUP_BOARD_ID_ENGINEERING`, `AGENT_PICKUP_MONDAY_USER_ID` | v1 pickup boards and Admin OS's own Monday user on them |
| `AGENT_MONDAY_USER_BECKET`, `_EMMA`, `_HAMILTON`, `_DEVIN`, `_PILOT_WITNESS` | v1 identity: each principal's Monday user id; no two may be equal |
| `AGENT_PICKUP_RETENTION_DAYS`, `AGENT_PICKUP_HOUSEHOLD_ALLOWED` | Days a terminal item stays on the board (default 30, Q10); `household` items allowed only once `true` (default off) |
| `HAMILTON_STATUS_MONDAY_ITEM_ID`, `HAMILTON_STATUS_ENABLED` | v2 only: Hamilton's Admin OS status item (his `ACK`s) and the ids-and-status fallback on/off (default off) |
| `AGENT_REDELIVERY_MINUTES` | Unacknowledged deliveries are redelivered once after this (default 30) |
| `AGENT_ALERT_ADDRESS` | Where dead-letter and fallback alerts go (Brian) |
| `AGENT_MAIL_DAILY_CAP` | Cap on doorbells, signals and alerts per day (default 100) |
| `MONDAY_SIGNING_SECRET` | Verifies Monday webhook signatures where Monday signs them |

Agent bearer tokens are not environment variables. They are minted by an admin script, shown once, stored hashed in `agent_tokens`, revocable, and rotated every 90 days. No agent token is a Railway variable, and Hamilton has none in v1.

## 7. Deployment

Admin OS, including the agent communication hub, deploys on Railway (Brian's decision, 2026-12-18). The hub is part of the existing `timmeny-admin-os` service, not a separate deployment; the only new Railway resource is the cron service below.

```mermaid
flowchart TD
    GH["GitHub: btimmeny/timmeny-admin-os"] --> CI["GitHub Actions<br/>pytest + Postgres migration round-trip"]
    GH --> RW["Railway build (Nixpacks, Python 3.12)"]
    RW --> PRE["pre-deploy: scripts/migrate.sh"]
    PRE --> WEB["web: uvicorn main:app<br/>healthcheck GET /health"]
    CRON["Railway cron service (new)<br/>every 5 min"] -->|"POST /agent/v1/dispatch"| WEB
    WEB --> PG[("Railway PostgreSQL")]
```

- `railway.json`: Nixpacks build, `preDeployCommand: sh scripts/migrate.sh`, `startCommand: uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}`, `healthcheckPath: /health`.
- Until feature 01 the service had no background process. The hub dispatches outbound notifications inline right after a message commits, runs one recovery sweep at startup (so a restart between commit and doorbell still sends it), and a Railway cron service calls `POST /agent/v1/dispatch` every 5 minutes to retry failed doorbells and signals, redeliver unacknowledged deliveries, run the orchestrator worker, record Hamilton's `ACK`s, send alerts and expire stale messages. The web process stays the only long-running process.

## 8. Security posture

- Per-principal agent tokens, hashed at rest (SHA-256), constant-time comparison, revocable, last-used recorded.
- `TIMMENY_OS_API_KEY` and agent tokens are disjoint; neither works on the other's surface. No agent tool schema is published, and no schema may mark `POST /agent/v1/messages` non-consequential (it carries pilot writes, live handoffs and cancels).
- Bridges and workers are separate principals with no token; neither can set Hamilton's `fetched`/`acked`.
- Tokens rotated every 90 days; request bodies capped at 16 KB; Monday webhook signatures verified where Monday signs them.
- Least-privilege Google scopes: `gmail.modify` for Brian's mailbox, `gmail.send` for the doorbell account.
- No secrets, payloads or household details in email, logs, Monday webhook responses, the To Do board or any Monday status line (ids and status only); in v1 payloads live only on the private pickup board. Logs carry `request_id`, `event_id`, `signal_id`, principal and reason codes only.
- Dead letters, unacknowledged expiries, missed orchestrator acknowledgments and `ACK` anomalies are emailed to Brian; nothing fails silently in Postgres.
- Every denial is recorded in `agent_denials` with a reason code and no payload.
- Rate limits per principal and a message cap per event bound runaway agent loops, alongside the hop limit.

## 9. Known constraints

- Hamilton has **no HTTPS path** to Railway: a GPT Builder Action does not connect to his Dot (and Custom GPTs are being retired), and private MCP connectors are not on Brian's personal plan. In v1 he writes by creating pickup board items; every route on which he sends (R01, R03, R07, R09) stays behind gate `pilot_hamilton_write` until pilot P1 proves unattended item creation with the independent `pilot_witness` recording the pickup; its denial step targets `system:pilot_denied` with mail disabled.
- v1 identity is only as good as Monday's: it requires each agent and Admin OS to act as a **separate Monday user** (Q9). Until then the hub refuses shared mappings and the board carries synthetic items only. v1 also puts message bodies on Monday (the private pickup board only), which Hamilton's review had asked to avoid; Brian accepted that for v1, with `household` items refused until Security Bot reviews the board.
- Hamilton's wake path, `Railway → authenticated Gmail signal → Hamilton Dot → timestamped acknowledgment`, is **not verified**. Pilot P0 times it end to end with his chat closed (rollout R2). Whether his Dot can set `Hamilton ack` on Monday unattended is one of the things P0 tests. Signals carry no payload; Hamilton reads the body on the pickup board.
- MetaMuse has no inbound HTTP endpoint; email is its only push trigger. Delivery latency to Becket and Emma is bounded by email delivery plus MetaMuse's reaction to it.
- Consumer Gmail sending limits apply to the doorbell account (roughly 500 messages a day); `AGENT_MAIL_DAILY_CAP` (100) and the hub rate limits keep doorbells, signals and alerts far below that.
- `.aisldc/architecture.md` describes the earlier stateless `0.4.1` service. This document supersedes it for system architecture; `docs/` remains the home of product, domain and ADR material.

## 10. Document map

| Document | What it holds |
|---|---|
| [agent-communication-hub.md](./agent-communication-hub.md) | Hub design: participants, events, orchestrator rule, transports, lifecycle, sequences |
| [feature/01-agent-api-contract](../feature/01-agent-api-contract/agent-api-contract.md) | The buildable contract: envelope, routes, adapters, Hamilton and Monday boundaries, denial tests |
| [docs/50-Architecture.md](../../docs/50-Architecture.md) | Original target architecture and responsibility boundaries |
| [docs/80-Monday-Architecture.md](../../docs/80-Monday-Architecture.md) | Monday responsibility boundary and integration principles |
| [docs/adr/](../../docs/adr/README.md) | Accepted decisions ADR-0001 to ADR-0030 |

## Change log

| Date | Change |
|---|---|
| 2026-12-18 | Created for Admin OS v1.0: existing Railway/PostgreSQL/Monday/Gmail architecture plus the agent communication hub (feature 01). |
| 2026-12-18 | Hamilton reaches the hub through a GPT Action on `/agent/v1` (token in GPT Builder; private MCP connectors are not on Brian's personal plan) and polls on scheduled runs; read-only Railway bridge as fallback; pilot P1 is read-first and its denial probe targets `system:pilot_denied` with mail off. |
| 2026-12-19 | Brian: two pickup boards (`Agent Pickup: Household`, `Agent Pickup: Engineering`, Devin on Engineering only, R17–R20 Devin ↔ Becket/Emma gated); push-wake loop (webhook → Railway → Devin API wake, Gmail knock, Hamilton signal; optional Hamilton API worker, Q11); knocks sent from Brian's own Gmail with a `gmail.send`-only token in the wake-only `[Admin OS] knock` format, because knocks from other addresses do not wake the agents. Docs only. |
| 2026-12-19 | v1/v2 split (Brian): v1 = Gmail door-knock plus a private Monday pickup board carrying the envelope (agents act as their own Monday users; Hamilton writes on day one, gated by P1; hub validates, derives fields, door-knocks, keeps an id-and-hash ledger); v2 = PostgreSQL and the `/agent/v1` REST API, parked with PR #50. |
| 2026-12-18 | Revised after Hamilton's and Becket's review of PR #49: GPT Action removed (does not reach a Dot; Custom GPTs retiring); Hamilton woken by an authenticated Gmail signal and answers with a timestamped `ACK`, timed by new pilot P0, with a callable orchestrator worker for time-critical misses and an ids-and-status Monday fallback under its own principal; P1 proven by an independent `pilot_witness`; fetched-is-not-received redelivery for every delivery including Hamilton's copies; payload skepticism, server-derived security fields, Hamilton-only `on_behalf_of: brian`; cancel/expiry race rules; crash-recovery tests; dead-letter alerts and operational limits; escalation Becket → Brian, Hamilton → Brian, Emma → Sherry. |
