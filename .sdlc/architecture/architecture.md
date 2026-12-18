# Timmeny Admin OS v1.0 — System Architecture

**Status:** Living document, kept current with every architectural change
**Owner:** Architect Bot, reviewed by Brian Timmeny
**Service version at time of writing:** `0.6.0` (`main.py`)
**Supporting documents:** [Agent communication hub](./agent-communication-hub.md)
**Features:** [01 — Agent API contract](../feature/01-agent-api-contract/agent-api-contract.md)

## 1. What Admin OS is

Admin OS is a FastAPI service on Railway, backed by PostgreSQL, that sits between AI agents and Brian's systems of record. The agents reason and talk; Admin OS owns the process, the durable state, every write to a system of record, verification, and audit.

v1.0 adds one responsibility to the service that already exists: **Admin OS becomes the communication hub between Brian's agents.** Hamilton, Becket, Emma and Devin never talk to each other directly. Every message is a record in Admin OS that is authenticated, routed against a permission table, delivered through an adapter, and audited, and every family handoff keeps Hamilton in the loop as the orchestrator.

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
    GM["Brian's Gmail<br/>gmail.modify"]
    AM["Admin OS mail account<br/>dedicated Gmail, gmail.send"]

    G -- "HTTPS API key / MCP" --> API
    H -- "GPT Action, HTTPS bearer (agent token)" --> HUB
    D -- "HTTPS bearer (agent token)" --> HUB
    B -- "HTTPS bearer: fetch + reply" --> HUB
    E -- "HTTPS bearer: fetch + reply" --> HUB
    HUB -- "doorbell: request_id only" --> AM
    AM -. "email" .-> B
    AM -. "email" .-> E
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
4. **Email is a doorbell, never a carrier.** No payload, secret, or household detail travels by email. Email only tells a MetaMuse agent that something is waiting; the content moves over authenticated HTTPS.
5. **Hamilton is the orchestrator.** Every agent-to-agent event involving the family agents is visible to Hamilton, enforced by the hub, not by the sender's good behaviour.
6. **Deny by default.** A sender may reach a recipient only through a route the permission table names, for the message types and scopes it names.
7. **Every external write is idempotent and verified.** Retries do not duplicate; a write is not reported done until it is read back.
8. **Human authority is preserved.** Standing authorizations are explicit, scoped and recorded; anything outside them escalates to Brian. No bot approves its own rollout.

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
| **Hamilton Action schema (new, feature 01)** | `docs/agent-action-openapi.yaml`, served at `/agent/v1/action-schema.yaml` | GPT Action over `/agent/v1` for Hamilton, agent bearer token only; separate from the admin schema |
| **Hamilton bridge (fallback, feature 01)** | `adminos/workers/hamilton_bridge.py` | Railway cron, read-only token; copies Hamilton's inbox to his Monday item. Built only if pilot P1 needs it |

### 3.2 PostgreSQL

Railway-managed PostgreSQL holds Admin OS's operational state: evidence, classifications, external mappings, workflow runs, review runs and actions, learning events, rules and versions, playbook revisions, assistant sessions, guided reviews. Feature 01 adds the agent tables (`agent_principals`, `agent_tokens`, `agent_events`, `agent_messages`, `agent_deliveries`, `agent_message_transitions`, `agent_denials`, `monday_webhook_receipts`) in migration `0015`.

Migrations run as Railway's pre-deploy command (`scripts/migrate.sh` → `alembic upgrade head`), so a failed migration stops the deploy. CI applies, rolls back and re-applies the whole chain against real PostgreSQL.

### 3.3 Monday.com

Monday owns executable work: tasks, status, owners, due dates and completion ([80 — Monday Architecture](../../docs/80-Monday-Architecture.md)). Admin OS reaches it two ways:

- **Outbound GraphQL** through `adminos/adapters/monday.py`, with every create following reserve → recover → write → verify → activate on the `Admin OS ID` column (ADR-0002).
- **Inbound native webhooks (new, feature 01)** at `POST /webhooks/monday/{path_token}`. A webhook is an untrusted hint: Admin OS re-reads the item over GraphQL before anything is recorded or routed.

Boards in scope are configuration: `TODO_BOARD_ID` (To Do List), `MONDAY_ADMIN_OS_CONFIG_BOARD_ID` (Admin OS Config). The Admin OS Feature Backlog board (`18444769423`) is the engineering backlog and is not read or written by the service.

### 3.4 Gmail — two separate accounts, two separate purposes

| Account | Credentials | Scope | Purpose |
|---|---|---|---|
| Brian's mailbox | `GMAIL_CLIENT_ID`, `GMAIL_CLIENT_SECRET`, `GMAIL_REFRESH_TOKEN` | `gmail.modify` | Evidence intake, labelling, archive/trash dispositions; writes gated by `GMAIL_WRITE_ENABLED` ([ADR-0003](../../docs/adr/ADR-0003-gmail-access-and-retention.md)) |
| **Admin OS mail account (new)** | `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN`, `AGENT_MAIL_FROM` | `gmail.send` only | Doorbell emails to MetaMuse agents. Never reads mail. |

The accounts never share credentials. Brian has no custom domain, so the doorbell sender is a dedicated free Gmail account owned by Brian, published to **In production** on its OAuth consent screen for the same reason ADR-0003 gives (a Testing-status refresh token expires in 7 days).

### 3.5 AI clients and agents

| Principal | Runtime | Reaches Admin OS by | Admin OS reaches it by | Role |
|---|---|---|---|---|
| Custom GPT / MCP client | ChatGPT | OpenAPI Action or `POST /mcp`, `TIMMENY_OS_API_KEY` | n/a (request/response) | Guided admin review |
| `hamilton` | ChatGPT Dot, scheduled and event-triggered background runs | GPT Action on `/agent/v1` (personal Plus/Pro: no private MCP connectors); agent bearer token held in GPT Builder's Action authentication, never in his prompts | Pull: each scheduled run calls `agentInbox(include_copies=true)`; fallback read-only Railway bridge to his Monday item | **Orchestrator** of family events; engineering requester |
| `becket` | MetaMuse (`becket@muse.ai`) | HTTPS, agent bearer token | Doorbell email carrying `request_id`, then Becket pulls | Family agent |
| `emma` | MetaMuse | HTTPS, agent bearer token | Doorbell email carrying `request_id`, then Emma pulls | Family agent |
| `devin` | Devin sessions | HTTPS, agent bearer token | Pull | Engineering only, synthetic data only |
| `system:monday` | Admin OS itself | Monday webhook intake | GraphQL adapter | System participant for Monday notices and writes |

Agent tokens are per principal and separate from `TIMMENY_OS_API_KEY`. The existing API key keeps protecting the GPT/MCP surface (`/mcp` and `/gpt` are unchanged); it is not accepted on `/agent/v1`.

## 4. Agent communication hub (summary)

Full design: [agent-communication-hub.md](./agent-communication-hub.md). Contract: [feature 01](../feature/01-agent-api-contract/agent-api-contract.md).

- One envelope for every agent message: `request_id`, `event_id`, `reply_ref`, `sender`, `recipient`, `message_type`, typed `payload`, `scope`, `data_classification`, `deadline`, `expires_at`, `dedupe_key`, `hop_count`.
- **Event:** what Brian means by "that becomes a whole event". Saying "tell Emma this" to Hamilton or to Becket opens one event; every message that follows belongs to it. Hamilton is the orchestrator of every family event and receives a hub-generated read-only copy of every message in it that he did not send.
- Routes are a deny-by-default permission table in configuration (`config/agent-routes.yaml`).
- Outbound adapters: `pull` (Hamilton, Devin), `doorbell_email` (Becket, Emma), `monday_graphql` (`system:monday`).
- Hop limit 6 per event chain; acks, notices and orchestrator copies cannot be replied to.

## 5. Trust boundaries

```mermaid
flowchart TB
    subgraph T0["Trusted: Railway service + PostgreSQL"]
        HUB["Hub: authN, routing, state, audit"]
    end
    subgraph T1["Authenticated principals"]
        H[hamilton]; B[becket]; E[emma]; D[devin]
    end
    subgraph T2["Untrusted inputs"]
        MAIL["Inbound email to MetaMuse<br/>(could be forged)"]
        WH["Monday webhook bodies"]
    end
    T1 -- "bearer token → principal; body sender must match" --> T0
    T2 -- "hint only; nothing acted on until re-read over an authenticated channel" --> T0
```

- A principal is established only by its bearer token. The `sender` field is a claim the hub checks against the token, never a source of identity.
- A doorbell email can be forged by anyone. It carries only a `request_id`, and fetching that id requires the recipient's token, so a forged doorbell yields a 404 and nothing else.
- A Monday webhook body can be forged by anyone who learns the path. It is never acted on directly; the item is re-read over GraphQL with Admin OS's own token.
- Payloads tagged `household` never route to `devin`. Engineering routes accept `engineering` or `synthetic` data only.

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
| `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN` | OAuth for the dedicated Admin OS Gmail account, `gmail.send` only |
| `AGENT_MAIL_FROM` | The dedicated account's address |
| `AGENT_MAIL_ENABLED` | `false` by default; doorbells are recorded but not sent until set |
| `EMMA_MAIL_ADDRESS` | Emma's MetaMuse address (Becket's, `becket@muse.ai`, is in the routes file) |
| `MONDAY_WEBHOOK_PATH_TOKEN` | Unguessable path segment for the Monday webhook URL |
| `AGENT_DISPATCH_KEY` | Key for the dispatcher sweep endpoint, called by the Railway cron service |
| `HAMILTON_BRIDGE_ENABLED`, `AGENT_TOKEN_HAMILTON`, `HAMILTON_BRIDGE_MONDAY_ITEM_ID` | Path B only: bridge on/off (default off), its read-only Hamilton token, and Hamilton's Monday item |

Agent bearer tokens are not environment variables. They are minted by an admin script, shown once, stored hashed in `agent_tokens`, and revocable.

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
- Until feature 01 the service had no background process. The hub dispatches outbound notifications inline right after a message commits, and a Railway cron service calls `POST /agent/v1/dispatch` every 5 minutes to retry failed doorbells and expire stale messages. The web process stays the only long-running process.

## 8. Security posture

- Per-principal agent tokens, hashed at rest (SHA-256), constant-time comparison, revocable, last-used recorded.
- `TIMMENY_OS_API_KEY` and agent tokens are disjoint; neither works on the other's surface, and Hamilton's Action schema is separate from the admin Action schema. The bridge's token is read-only and refused on every write (`token_read_only`).
- Least-privilege Google scopes: `gmail.modify` for Brian's mailbox, `gmail.send` for the doorbell account.
- No secrets, payloads or household details in email, logs or Monday webhook responses. Logs carry `request_id`, `event_id`, principal and reason codes only.
- Every denial is recorded in `agent_denials` with a reason code and no payload.
- Rate limits per principal and a message cap per event bound runaway agent loops, alongside the hop limit.

## 9. Known constraints

- Hamilton's unattended write path to Railway is **not verified**. Every route on which Hamilton sends to another principal (R01, R03, R07, R09) ships behind gate `pilot_hamilton_write` and stays off until pilot P1 in feature 01 passes and Brian enables it. P1 is read-first: it proves one unattended `agentInbox`/`agentGetMessage` of a synthetic orchestrator copy before testing unattended `agentPostMessage` calls through his GPT Action; its denial step targets the synthetic `system:pilot_denied` (no adapter, gate permanently off) with mail disabled, never a real agent. Hamilton's reads (inbox, fetch, event timeline) are not gated, so he sees every family message from day one.
- If ChatGPT requires a click approval for Action writes in scheduled runs, or scheduled runs cannot call Actions (then a read-only Railway bridge carries his inbox to Monday), Hamilton is read-only on scheduled runs (still receiving every orchestrator copy) and writes only in attended turns.
- MetaMuse has no inbound HTTP endpoint; email is its only push trigger. Delivery latency to Becket and Emma is bounded by email delivery plus MetaMuse's reaction to it.
- Consumer Gmail sending limits apply to the doorbell account (roughly 500 messages a day); the hub rate limits keep traffic far below that.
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
