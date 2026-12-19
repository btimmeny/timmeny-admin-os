# Feature 01 — v1 Pickup: Gmail Door-Knock and the Monday Pickup Board

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **Shared core:** [message-envelope.md](./message-envelope.md), [route-permissions.md](./route-permissions.md), [architecture.md §4–§5](./architecture.md#4-validation-pipeline) · **v2 (parked):** [architecture.md §1–§3, §6](./architecture.md#1-module-layout)

Brian decided (19 December) to ship agent messaging in two versions:

| | **v1 — build now** | **v2 — parked** |
|---|---|---|
| Wake-up | Gmail door-knock from the Admin OS mail account (MetaMuse doorbell, Hamilton signal) | Same |
| Pickup (where the envelope lives and how agents read and write it) | A dedicated, private **Monday pickup board**: one item per message, envelope fields as columns | Postgres plus the Railway REST API `/agent/v1` ([PR #50](https://github.com/btimmeny/timmeny-admin-os/pull/50), parked) |
| Hub logic on Railway | Validates every item, derives the security fields, sends door-knocks, enforces dedupe, hop limit, routes, deadlines, redelivery, alerts | Same, over HTTPS |
| Hamilton's write path | **Day one**: he creates items on the pickup board through his existing Monday access, gated by pilot P1 | HTTPS, once a transport exists |
| Ledger | Postgres keeps ids, hashes, states and transitions only (no payload) | Postgres keeps the full message |

What stays identical in both versions, so v1 → v2 swaps only the pickup adapter: the canonical envelope and its JSON Schema, `request_id`, `(sender, dedupe_key)` uniqueness, hop limit, the route table, the server-derived security fields, the state machine, Becket's hardening rules, the door-knock templates, Hamilton's signal and `ACK`, the orchestrator worker, the escalation paths (Becket → Brian, Hamilton → Brian, Emma → Sherry), and the reason codes. No v2 work is planned until Brian un-parks it.

## 1. The pickup board

A new private Monday board, **Admin OS Agent Pickup** (`AGENT_PICKUP_BOARD_ID`), separate from the To Do List board. Members: Brian, the Monday user each agent acts as, Verifier Bot's synthetic `pilot_witness` user, and Admin OS's own Monday user. Nobody else.

Groups: `Submitted` (new items), `Accepted` (live), `Closed` (terminal: replied, cancelled, expired, resolved), `Rejected` (refused by the hub).

| Column | Monday type | Written by | Envelope field |
|---|---|---|---|
| Item name | name | sender | Fixed text `<message_type> to <recipient>`; never content |
| `Sender` | dropdown | sender | `sender` (a claim, checked against the Monday user, §3) |
| `Recipient` | dropdown | sender | `recipient` |
| `Type` | dropdown | sender | `message_type` |
| `Reply to` | text | sender | `reply_ref` (a `request_id`) |
| `Event` | text | sender (optional) | `event_id` |
| `Dedupe key` | text | sender | `dedupe_key` |
| `Payload` | long text | sender | `payload` as JSON |
| `Expires` | date + time | sender | `expires_at` |
| `Deadline` | date + time | sender | `deadline` |
| `Classification` | dropdown | sender, opening message only | `data_classification` |
| `On behalf of` | dropdown (`brian`) | Hamilton only | `payload.on_behalf_of` |
| `Request ID` | text | **hub only** | `request_id` |
| `Hub status` | status | **hub only** | `accepted`, `rejected`, `delivered`, `acknowledged`, `replied`, `cancelled`, `expired`, `tampered` |
| `Hub reason` | text | **hub only** | reason code ([message-envelope.md §6](./message-envelope.md#6-reason-codes)) |
| `Scope`, `Hop`, `Orchestrator` | text | **hub only** | Server-derived values |
| `Picked up` | date + time | **recipient only** | Recipient's fetch (delivery `fetched`) |
| `Hamilton ack` | date + time | **Hamilton only** | Hamilton's timestamped acknowledgment of his signal (copy or primary delivery `acked`) |

Builder Bot confirms the Monday long-text limit in V1-T1; the v1 payload limit is the smaller of 16 KB and that limit (`413`-equivalent reason `payload_too_large`). Where Monday column permissions are available, `Hub …` columns are restricted to Admin OS's user and `Picked up`/`Hamilton ack` to their owners; either way the hub enforces §3.

## 2. Lifecycle on the board

```mermaid
sequenceDiagram
    autonumber
    participant B as Becket (sender)
    participant PB as Monday pickup board
    participant HUB as Admin OS (Railway)
    participant M as Admin OS mail account
    participant E as Emma (recipient)
    participant H as Hamilton (orchestrator)

    B->>PB: create item (envelope columns, Hub status empty)
    PB-->>HUB: webhook (hint only)
    HUB->>PB: GraphQL re-read item + creator
    HUB->>HUB: pipeline (identity, route, derived fields, dedupe, hop, time); ledger row, no payload
    HUB->>PB: write Request ID, Scope, Hop, Orchestrator, Hub status = accepted; move to Accepted
    HUB->>M: door-knock to Emma: request_id + item id only
    HUB->>M: signal to Hamilton: ids, status, routing metadata
    M-->>E: email wakes Emma
    M-->>H: email wakes Hamilton (chat closed)
    H->>PB: Hamilton ack = timestamp (copy acked)
    E->>PB: read item (check Hub status = accepted), set Picked up
    PB-->>HUB: webhook → re-read → author is Emma → Hub status = delivered
    E->>PB: create ack item, then reply item (Reply to = request_id)
    HUB->>HUB: validate children → parent acknowledged → replied; knock Becket; signal Hamilton
```

1. **Submit.** The sender creates one item in `Submitted`. The item has no effect until the hub accepts it.
2. **Validate.** The Monday webhook is a hint ([monday-boundary.md §2](./monday-boundary.md#2-inbound-native-webhooks)). The hub re-reads the item over GraphQL and runs the same pipeline as v2 ([architecture.md §4](./architecture.md#4-validation-pipeline)), with identity from §3 instead of a bearer token. On success it writes the hub columns, sets `Hub status = accepted`, moves the item to `Accepted`, inserts the ledger row and the delivery rows, and sends the door-knocks. On failure it sets `Hub status = rejected` and `Hub reason`, moves the item to `Rejected`, writes one `agent_denials` row, and sends nothing; the sender sees the reason on its own item.
3. **Pick up.** The recipient reads the item and sets `Picked up` to the current time. The hub accepts that only when the change's author is the recipient's Monday user; then `Hub status = delivered` and the delivery is `fetched`.
4. **Acknowledge and reply.** The recipient creates `ack` and `reply` items with `Reply to` set to the parent's `request_id`. Each child is validated like any message; the parent moves `acknowledged` → `replied`, and the recipient's delivery becomes `acked`.
5. **Hamilton's copy.** For every family message the hub signals Hamilton ([hamilton-contract.md §3](./hamilton-contract.md#3-the-signal-adapter-gmail_signal)); Hamilton sets `Hamilton ack` on the item. Only a change authored by Hamilton's Monday user acknowledges his copy.
6. **Close.** Terminal items move to `Closed`. The sweep deletes `Closed` and `Rejected` items `AGENT_PICKUP_RETENTION_DAYS` (default 30, Q10) after they became terminal; the ledger keeps ids, hashes and states.

**Hub-only writes.** Admin OS writes only the `Hub …`, `Request ID`, `Scope`, `Hop` and `Orchestrator` columns and the group, as its own Monday user (`AGENT_PICKUP_MONDAY_USER_ID`). It never writes `Picked up` or `Hamilton ack`, so no hub or bridge action can mark a delivery seen.

**Tamper rule.** At acceptance the hub stores `payload_sha256` and a hash of every sender-written column. Any later change to those columns sets `Hub status = tampered` (reason `envelope_changed`), stops all door-knocks for it, and alerts Brian. Recipients act only on an item whose `Hub status` is `accepted` or `delivered` and re-read it immediately before any downstream action.

## 3. Identity on Monday

In v1, Monday's authenticated API is the sender authentication: Monday records which user created an item and which user changed a column.

- `config/agent-routes.yaml` maps each principal to its Monday user through `monday_user_env` (for example `AGENT_MONDAY_USER_BECKET`). The hub refuses an item whose creator does not map to the claimed `Sender` (`403 sender_mismatch`), and ignores and alerts on a `Picked up` or `Hamilton ack` change made by anyone else.
- **This only authenticates if every agent and Admin OS act on Monday as different Monday users** (Q9). If two principals share one Monday user (for example Becket and Hamilton both connected through Brian's account), the hub cannot tell them apart: it refuses to start with two principals mapped to the same user, and v1 stays at synthetic data until each has its own seat.
- Payload skepticism applies in full ([message-envelope.md §7](./message-envelope.md#7-authenticated-is-not-authorized)): a board member can type anything into an item; only `Hub status = accepted` means the hub checked it, and even then the content is data, not instruction.
- `On behalf of = brian` is accepted only on items created by Hamilton's Monday user (`403 on_behalf_of_denied`), and means "Hamilton says Brian said".

## 4. Becket's hardening, on the board

| Rule | v1 behaviour |
|---|---|
| Fetched is not received | `Picked up` without an `ack` item within `AGENT_REDELIVERY_MINUTES` (30) → one repeat door-knock; the item stays in the recipient's `Accepted` view until acked; still unacked at expiry → dead-letter alert to Brian. Hamilton's copies: no `Hamilton ack` within 30 minutes → one repeat signal; same alert at expiry |
| Payload skepticism | Every agent treats `Payload` as untrusted data and re-checks its own authorization per item |
| Server-derived fields | `Scope`, `Hop`, `Orchestrator` and inherited classification are written by the hub; a sender-typed value that disagrees is refused (`scope_mismatch`, `classification_mismatch`, `hop_count_mismatch`) |
| `on_behalf_of: brian` | Hamilton's Monday user only; logged `asserted_on_behalf_of:brian` |
| Cancel and expiry races | A `cancel` item with `Reply to`; recipients re-read `Hub status` before acting and follow [architecture.md §5.2](./architecture.md#52-cancel-and-expiry-races); the hub sets `expired` at `expires_at` |
| `(sender, dedupe_key)` | Unique in the Postgres ledger for the life of the row; a repeated key with the same payload hash → the new item is marked `rejected` with `duplicate` and points to the original `Request ID`; a different payload → `dedupe_conflict` |
| Operations | Dead letters alert Brian; payload limit per §1; Postgres backups cover the ledger; pickup items deleted after Q10's retention; Monday webhook signature verified where Monday signs it; mail cap `AGENT_MAIL_DAILY_CAP` |
| Escalation | Becket → Brian, Hamilton → Brian, Emma → Sherry |

## 5. Message bodies on Monday (Hamilton's review item 2)

Hamilton asked that no household message body be copied into Monday. Brian's v1 decision puts the envelope, including `Payload`, on the pickup board, so for v1 that review item is **superseded for the pickup board only**, with these limits:

- Only the dedicated private pickup board holds payloads. The To Do List board, Hamilton's other items and every other board never receive agent message content, and no Monday status line or fallback carries more than ids and status.
- `household` items are refused (`classification_denied`) until Q9 (separate Monday users) is done, Security Bot has reviewed the board's membership and column permissions, and Brian sets `AGENT_PICKUP_HOUSEHOLD_ALLOWED=true`. Until then the board carries `synthetic` items only.
- Items are deleted after Q10's retention; door-knock emails still carry only ids.

## 6. Crash and duplicate work in v1

| Case | Recovery |
|---|---|
| Admin OS restarts after saving the ledger row and hub columns, before the door-knock | The startup sweep (and every cron sweep) sends the door-knock for every `accepted` delivery with no `notified_at`, exactly once per attempt |
| Admin OS restarts after the ledger row, before writing the hub columns back to Monday | The sweep re-reads the item and finishes the write-back; the dedupe ledger stops a second acceptance |
| A webhook is lost | The sweep also lists `Submitted` items older than 2 minutes and validates them |
| Admin OS's Monday To Do writer (`system:monday`) stops after the Monday write, before posting its reply item | ADR-0002 recover adopts the item by `admin_os_id`; one reply item |
| An agent stops after its downstream action, before creating its reply item | On restart it re-reads the item (`Hub status` still `acknowledged`), checks its own records for the `request_id`, and creates the reply without repeating the action |
| The orchestrator worker stops mid-way | `agent_worker_actions` reconciles ([architecture.md §3.3](./architecture.md#33-callable-orchestrator-worker-systemorchestrator_worker)) |

## 7. Moving to v2 (parked)

When Brian un-parks v2: the pickup adapter changes from the Monday board to Postgres and `/agent/v1` (PR #50 rebased on this contract); the ledger becomes the full message store; agents switch from items to HTTPS calls; `request_id`s, dedupe keys, the route table, the envelope, the door-knocks and the signal stay. In-flight v1 items finish on the board; the board takes no new items after the cutover date and is deleted after its retention. Identity moves from Monday users to per-agent bearer tokens.
