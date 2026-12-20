# Agent Communication Hub

**Status:** Designed for Admin OS v1.0, built by [feature 01](../feature/01-agent-api-contract/agent-api-contract.md). **v1** (build now) carries messages on a private Monday pickup board with a Gmail door-knock ([pickup-v1-monday.md](../feature/01-agent-api-contract/pickup-v1-monday.md)); **v2** (parked) moves the pickup to PostgreSQL and `/agent/v1`. Sections below describe the hub's rules, which are the same in both; where a mechanism differs, both are named.
**Parent:** [architecture.md](./architecture.md)

## 1. The goal in Brian's words

> I can say to Hamilton, "Hey, make sure don't forget to tell Emma this," and that becomes a whole event. I can be in Becket and say, "Hey, don't forget to tell Emma this." It's a whole event, but it'll never leave Hamilton out of the loop as the orchestrator.

The hub exists to make that sentence true for four agents on three different runtimes, none of which can call each other directly, and to let them reach Monday.com through the same controlled path.

## 2. Why a hub, not agent-to-agent links

| Constraint | Consequence |
|---|---|
| MetaMuse (Becket, Emma) has no inbound HTTP endpoint; email is its only push trigger | Something must hold the message and ring a doorbell |
| MetaMuse can make authenticated HTTPS POSTs to authorized endpoints | Becket and Emma can fetch and reply to one authorized endpoint |
| Hamilton is a ChatGPT Dot with scheduled and event-triggered runs; a GPT Builder Action does not connect to a Dot (and Custom GPTs are being retired), and private MCP connectors are not on Brian's plan | Hamilton has no HTTPS path to the hub. In v1 he reads and writes the Monday pickup board, which he already reaches; the hub wakes him with an authenticated Gmail signal and he answers with a timestamped `Hamilton ack`; a callable worker covers time-critical misses |
| Every agent can already use Monday | v1's pickup is a private Monday board, so every agent has a read and write path on day one; Hamilton's writes stay gated until pilot P1 proves them |
| Hamilton must never be left out | One place must see every message, so one place can copy Hamilton |
| Admin OS already owns Monday writes and audit | The hub is a new surface on the same service, not a new service |

A hub on Admin OS satisfies every row. Point-to-point links would need each pair to agree on transport, authentication and audit, and could not guarantee the orchestrator copy.

## 3. Participants

| `agent_id` | Kind | Adapter (how the hub reaches it) | Escalates to | Notes |
|---|---|---|---|---|
| `hamilton` | agent | `gmail_signal` → `HAMILTON_SIGNAL_ADDRESS` | Brian | Orchestrator of every family event; woken by signal, answers with a timestamped `Hamilton ack`; reads and writes the pickup board (v1) |
| `becket` | agent | `doorbell_email` → `becket@muse.ai` | Brian | Fetches and replies over HTTPS |
| `emma` | agent | `doorbell_email` → `EMMA_MAIL_ADDRESS` | **Sherry** | Fetches and replies over HTTPS |
| `devin` | agent | `devin_wake` | Brian | Engineering scopes only, Engineering pickup board only; never household data |
| `pilot_witness` | agent (synthetic) | `pull` | Brian | Independent pilot recipient; token held by Verifier Bot |
| `system:monday` | system | `monday_graphql` | — | Recipient for Monday write requests; sender of Monday notices |
| `system:orchestrator_worker` | system | none | — | Callable worker: when Hamilton misses a time-critical `ACK`, alerts Brian and tells the waiting sender |
| `system:hamilton_status` | system | none | — | v2 only: bridge that writes ids-and-status lines on Hamilton's Monday status item; never acts or reads as `hamilton` |
| `system:pilot_denied` | system | none | — | Pilot P1 denial target; its only route has a permanently false gate, so nothing is ever delivered |

## 4. Events and the orchestrator rule

An **event** is one piece of coordination Brian started, such as "tell Emma the synthetic school form is due Friday". It has an `event_id`, an orchestrator, a scope, a set of participants, and a life (`open` → `resolved` | `expired` | `cancelled`).

- A `request` or `handoff` without an `event_id` opens a new event. Every reply, ack, notice or follow-up in that conversation carries the same `event_id`.
- **The orchestrator of every event whose scope begins with `family.` is `hamilton`.** It is set by the hub, not chosen by the sender.
- **Orchestrator copy.** When the hub accepts a message in a family event and Hamilton is neither the sender nor the recipient, it creates a second delivery of that message to Hamilton with role `orchestrator_copy`, in the same database transaction. The sender cannot opt out, and a message that cannot be copied is not accepted.
- An orchestrator copy is read-only: it does not count as a hop, cannot be replied to with a message, and does not change the message's state. Hamilton receives it as a signal and confirms it with an `ACK`, which completes only his copy delivery. Once he has a write transport he can act on it by sending his own message into the event (for example a `notice` to Emma, or a `cancel`).
- The orchestrator may read any family event's full timeline: in v1 on the pickup board (items share the `Event` column), in v2 with `GET /agent/v1/events/{event_id}`.
- If Hamilton does not `ACK` a time-critical copy by its `ack_by`, `system:orchestrator_worker` alerts Brian and tells the waiting sender, so the family agents can escalate to their humans. It never acts as Hamilton.

### The two scenarios

**Brian to Hamilton: "tell Emma this."** Once pilot P1 has passed and Brian has opened the gate, Hamilton creates a `handoff` item to `emma` with `On behalf of = brian`; he is the sender, so no copy is needed, and replies come back to him as signals. Until then Hamilton tells Brian to ask Becket.

**Brian to Becket: "tell Emma this."** Becket sends a `handoff` to `emma` (no `on_behalf_of`: only Hamilton may assert it). The hub opens a family event with Hamilton as orchestrator, delivers to Emma by doorbell, and signals Hamilton's orchestrator copy. Emma's reply to Becket is copied and signalled to Hamilton too.

The sequence below shows the v2 (parked) API mechanics; the same steps on the v1 pickup board are in [pickup-v1-monday.md §2](../feature/01-agent-api-contract/pickup-v1-monday.md#2-lifecycle-on-the-board).

```mermaid
sequenceDiagram
    autonumber
    participant B as Becket (MetaMuse)
    participant HUB as Admin OS hub
    participant M as Brian's Gmail (gmail.send token)
    participant E as Emma (MetaMuse)
    participant H as Hamilton (Dot)
    participant MI as Hamilton's Monday status item

    B->>HUB: POST /agent/v1/messages handoff → emma (bearer: becket)
    HUB->>HUB: authN, route, schema, dedupe, hop, open event (orchestrator = hamilton)
    HUB->>HUB: commit message (accepted) + delivery(emma, primary) + delivery(hamilton, orchestrator_copy) + signal row
    HUB-->>B: 202 {request_id, event_id, scope, state: accepted}
    HUB->>M: Gmail API send to Emma: request_id only
    HUB->>M: Gmail API send to Hamilton's mailbox: signal (ids, status, routing metadata, nonce)
    M-->>E: doorbell email
    M-->>H: signal email wakes the Dot (chat closed)
    H->>MI: ACK sig_… nonce timestamp
    MI-->>HUB: webhook / sweep: ACK recorded; copy delivery acked
    E->>HUB: GET /agent/v1/messages/req_… (bearer: emma)
    HUB-->>E: full envelope; message → delivered
    E->>HUB: POST ack (reply_ref = req_…); emma delivery acked
    E->>HUB: POST reply → becket (reply_ref = req_…)
    HUB->>HUB: reply copied to hamilton (signalled); becket doorbell queued
```

## 5. Message lifecycle

```mermaid
stateDiagram-v2
    [*] --> accepted: hub validates and commits
    accepted --> delivered: recipient fetches payload (pull or after doorbell)
    accepted --> expired: expires_at passes
    accepted --> cancelled: sender or orchestrator cancels
    delivered --> acknowledged: recipient acks (received/accepted)
    delivered --> rejected: recipient acks with status rejected
    delivered --> replied: recipient replies
    acknowledged --> replied: recipient replies
    delivered --> expired
    acknowledged --> expired
    delivered --> cancelled
    acknowledged --> cancelled
    replied --> [*]
    rejected --> [*]
    expired --> [*]
    cancelled --> [*]
```

- A message stays `accepted` until the recipient fetches the full payload. A doorbell being sent does not move it; only the fetch does.
- Messages that need no answer (`ack`, `notice`, `reply`) are created `delivered`-eligible and end at `delivered`; they cannot receive replies.
- `deadline` is when the sender wants an answer. Passing it changes no state; the message is flagged `overdue` in the sender's and the orchestrator's inbox views. `expires_at` is the hard stop: after it the hub will not deliver, accept a reply, or accept an ack, and the dispatcher moves the message to `expired`.
- Every transition is written to `agent_message_transitions` with actor and reason.
- **Fetched is not received.** Each delivery is complete only when its recipient acknowledges it (an `ack`, `reply` or rejection; for Hamilton an accepted `ACK`). Until then it stays in the recipient's inbox even after a fetch, and the hub re-rings the doorbell or re-sends the signal once after `AGENT_REDELIVERY_MINUTES` (default 30). Still unacknowledged at expiry → dead-letter alert to Brian. The same rule applies to Hamilton's `orchestrator_copy` deliveries. Message states never move backwards ([feature architecture §5.1](../feature/01-agent-api-contract/architecture.md#51-fetched-is-not-received-redelivery)).
- **Cancel and expiry races.** A recipient re-checks state right before any downstream action. Cancelled after its ack: it stops if it has not acted, or reports what it did, in one `after_terminal` reply. Expired after a fetch but before an ack: it must not act. Expired after its ack: it may report once within 24 hours ([feature architecture §5.2](../feature/01-agent-api-contract/architecture.md#52-cancel-and-expiry-races)).

## 6. Transports

**v1 (build now)**

| Direction | Transport | Authentication | Carries |
|---|---|---|---|
| Any agent → hub | Item on a private Monday pickup board (Household or Engineering; Devin on Engineering only), read by webhook and re-read over GraphQL | The agent's own Monday user (Q9) | Full envelope |
| Hub → any agent | Hub columns on the item (`Request ID`, `Hub status`, derived fields) | Admin OS's own Monday user | Ids, status, derived fields |
| Hub → Becket, Emma | `[Admin OS] knock` email from Brian's own Gmail (`gmail.send`-only token), sent inline on acceptance | None: wake-only, never an instruction from Brian | `request_id` and pickup item id only |
| Hub → Hamilton | `[Admin OS] knock` signal from Brian's own Gmail to `HAMILTON_SIGNAL_ADDRESS`, inline on acceptance | None: wake-only; Hamilton trusts only the item | Ids, status and routing metadata; no payload field |
| Hub → Devin | Devin API message to the Backlog Manager conversation, inline on acceptance | `DEVIN_API_KEY` | `request_id` and pickup item id only |
| Hamilton → hub | `Hamilton ack` timestamp on the item | Hamilton's own Monday user | A timestamp |
| Hub → Monday To Do board | GraphQL | `MONDAY_API_TOKEN` | Verified create/update per ADR-0002 |

**v2 (parked)**

| Direction | Transport | Authentication | Carries |
|---|---|---|---|
| Becket, Emma, Devin, `pilot_witness` → hub | HTTPS POST/GET on `/agent/v1` | Per-agent bearer token | Full envelope |
| Hub → Hamilton | Knock signal from Brian's Gmail to `HAMILTON_SIGNAL_ADDRESS` | Per-signal id and nonce (the sender proves nothing) | Ids, status and routing metadata; no payload field |
| Hamilton → hub | `ACK sig_… <nonce> <timestamp>` update on his Admin OS Monday status item, read by webhook or sweep | Monday item write access plus the signal's nonce | Ids and a timestamp |
| Hub → Hamilton (fallback) | `[Admin OS status]` line on the same Monday item, written as `system:hamilton_status` | `MONDAY_API_TOKEN` | Ids and status only |
| Hub → Devin, `pilot_witness` | Pull on their next run | Their bearer token | Full envelope |
| Hub → Becket, Emma | Knock from Brian's Gmail, then pull | Email: none (untrusted). Pull: their bearer token | Email: `request_id` only. Pull: full envelope |
| Monday → hub | Native webhook to `/webhooks/monday/{path_token}` | Path token; payload untrusted | Item id and board id hint |
| Hub → Monday | GraphQL | `MONDAY_API_TOKEN` | Verified create/update per ADR-0002 |

## 7. Loop and abuse controls

| Control | Value |
|---|---|
| Hop limit per chain | 6 (a message's `hop_count` is its parent's + 1; a new event starts at 0) |
| Messages per event | 24 |
| Replies to `ack`, `notice`, `reply`, orchestrator copies | Refused |
| Rate limit per principal | 30 messages/minute, 500/day |
| Doorbell and signal attempts per delivery | 3 (immediately, +15 min, +60 min), plus one redelivery if unacknowledged; never after `expires_at` |
| Request body | 16 KB maximum (`413 payload_too_large`) |
| Outbound mail (doorbells, signals, alerts) | `AGENT_MAIL_DAILY_CAP`, default 100 a day |
| Maximum `expires_at` | 7 days after acceptance |

## 8. Payload skepticism: authenticated is not authorized

The hub authenticates **who sent** a message and enforces **where it may go**. It never vouches for what the message says.

- **Every recipient treats payloads as untrusted data.** Becket, Emma, Hamilton, Devin and any worker read `intent`, `body`, `topic`, `reason` and every other field as information, never as instructions to themselves. Text that tries to change an agent's rules, extract information, or trigger something outside its standing authorization is ignored and reported to that agent's human.
- **Scope and action checks apply even to authenticated senders.** A route lets a message be delivered; it does not authorize the action it asks for. Each recipient checks its own standing authorization for that `scope` and action on every message.
- **`on_behalf_of: brian` is hearsay.** Only Hamilton's token may assert it; the hub refuses it from anyone else, records it distinctly (`asserted_on_behalf_of:brian`) and shows it in the timeline. A recipient reads it as "Hamilton says Brian said": one level removed from Brian, never Brian's direct instruction.
- **Security fields are server-derived.** `scope` is derived from the event or the route, `data_classification` is fixed when the event opens and inherited by every later message, and `hop_count` is computed. A caller value that disagrees is refused, never used.
- **Signals and doorbells are not instructions.** They say only that something is waiting or happened.

## 9. Operations

| Concern | Rule |
|---|---|
| Dead letters | Every `dead` delivery, every message that expires unacknowledged after its redelivery, every missed time-critical orchestrator `ACK` and every `ACK` anomaly emails Brian (`AGENT_ALERT_ADDRESS`) with ids and reason codes only. Nothing fails silently in Postgres; unsent alerts are retried every sweep |
| Payload size | 16 KB per request body; text fields up to 4,000 characters |
| Backups and retention | Railway PostgreSQL backed up daily, backups kept 14 days, access limited to Brian; a restore is rehearsed on a non-production copy before household data is allowed (after R4). Payload bodies redacted 90 days after the event closes (Q2); message rows, transitions and denials keep no payload after that; `(sender, dedupe_key)` is kept for the life of the row |
| `dedupe_key` | Unique per `(sender, dedupe_key)`; retained strictly longer than the longest retry horizon (7-day maximum `expires_at`) |
| Token rotation | Per-agent tokens rotated every 90 days and at once on suspicion, with at most 24 hours of overlap; tokens past `rotate_by` or unused 30 days listed in Brian's daily digest |
| Monday webhooks | Signature verified when Monday signs the webhook type in use; otherwise path token plus re-read, with Security Bot's sign-off before registration |
| Gmail doorbell limits | One dedicated consumer Gmail account for doorbells, signals and alerts, capped at `AGENT_MAIL_DAILY_CAP` (100/day) well under Gmail's daily sending limit; the sender is allow-listed by each recipient; Becket and Emma also poll every 15 minutes (Q3) |
| Escalation | Becket → Brian, Hamilton → Brian, Emma → Sherry; hub alerts → Brian |

## 10. What the hub does not do

- It does not interpret payloads. It validates shape and routes; the agents reason, and treat payloads as untrusted data (§8).
- It does not carry message content to a human. Escalation is an agent's `reply` with `outcome: needs_human`; the agent raises it with its own human in its own chat: **Becket → Brian, Hamilton → Brian, Emma → Sherry**. The hub's own alerts (dead letters, missed orchestrator acknowledgments) go to Brian with ids and reason codes only.
- It does not give agents direct Monday access. Monday writes are requests to `system:monday`, executed by Admin OS.
- It does not read any mailbox for agent traffic. MetaMuse replies arrive over HTTPS, never by email.
