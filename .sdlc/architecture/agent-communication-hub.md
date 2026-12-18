# Agent Communication Hub

**Status:** Designed for Admin OS v1.0, built by [feature 01](../feature/01-agent-api-contract/agent-api-contract.md)
**Parent:** [architecture.md](./architecture.md)

## 1. The goal in Brian's words

> I can say to Hamilton, "Hey, make sure don't forget to tell Emma this," and that becomes a whole event. I can be in Becket and say, "Hey, don't forget to tell Emma this." It's a whole event, but it'll never leave Hamilton out of the loop as the orchestrator.

The hub exists to make that sentence true for four agents on three different runtimes, none of which can call each other directly, and to let them reach Monday.com through the same controlled path.

## 2. Why a hub, not agent-to-agent links

| Constraint | Consequence |
|---|---|
| MetaMuse (Becket, Emma) has no inbound HTTP endpoint; email is its only push trigger | Something must hold the message and ring a doorbell |
| MetaMuse can make authenticated HTTPS POSTs to authorized endpoints | Becket and Emma can fetch and reply to one authorized endpoint |
| Hamilton is a ChatGPT Dot with scheduled and event-triggered runs | Hamilton reads his inbox through a GPT Action on `/agent/v1` on each run (or, as a fallback, a read-only bridge to his Monday item); nothing can be pushed into it today |
| Hamilton's unattended write path to Railway is unverified | Hamilton's writes ship gated behind a pilot |
| Hamilton must never be left out | One place must see every message, so one place can copy Hamilton |
| Admin OS already owns Monday writes and audit | The hub is a new surface on the same service, not a new service |

A hub on Admin OS satisfies every row. Point-to-point links would need each pair to agree on transport, authentication and audit, and could not guarantee the orchestrator copy.

## 3. Participants

| `agent_id` | Kind | Adapter (how the hub reaches it) | Notes |
|---|---|---|---|
| `hamilton` | agent | `pull` | Orchestrator of every family event; reaches the hub through a GPT Action |
| `becket` | agent | `doorbell_email` → `becket@muse.ai` | Fetches and replies over HTTPS |
| `emma` | agent | `doorbell_email` → `EMMA_MAIL_ADDRESS` | Fetches and replies over HTTPS |
| `devin` | agent | `pull` | Engineering scope, synthetic data only |
| `system:monday` | system | `monday_graphql` | Recipient for Monday write requests; sender of Monday notices |
| `system:pilot` | system | `sink` | Accepts synthetic pilot notices only; used to verify Hamilton's write path |
| `system:pilot_denied` | system | none | Pilot P1 denial target; its only route has a permanently false gate, so nothing is ever delivered |

## 4. Events and the orchestrator rule

An **event** is one piece of coordination Brian started, such as "tell Emma the synthetic school form is due Friday". It has an `event_id`, an orchestrator, a scope, a set of participants, and a life (`open` → `resolved` | `expired` | `cancelled`).

- A `request` or `handoff` without an `event_id` opens a new event. Every reply, ack, notice or follow-up in that conversation carries the same `event_id`.
- **The orchestrator of every event whose scope begins with `family.` is `hamilton`.** It is set by the hub, not chosen by the sender.
- **Orchestrator copy.** When the hub accepts a message in a family event and Hamilton is neither the sender nor the recipient, it creates a second delivery of that message to Hamilton with role `orchestrator_copy`, in the same database transaction. The sender cannot opt out, and a message that cannot be copied is not accepted.
- An orchestrator copy is read-only: it does not count as a hop, cannot be replied to or acked, and does not change the message's state. Hamilton acts on it, if at all, by sending his own message into the event (for example a `notice` to Emma, or a `cancel`).
- Hamilton can read any family event's full timeline with `GET /agent/v1/events/{event_id}`.

### The two scenarios

**Brian to Hamilton: "tell Emma this."** Hamilton sends a `handoff` to `emma`. Hamilton is the sender, so no copy is needed; he sees every reply because replies come back to the sender.

**Brian to Becket: "tell Emma this."** Becket sends a `handoff` to `emma`. The hub opens a family event with Hamilton as orchestrator, delivers to Emma by doorbell, and drops an orchestrator copy into Hamilton's inbox. Emma's reply to Becket is copied to Hamilton too.

```mermaid
sequenceDiagram
    autonumber
    participant B as Becket (MetaMuse)
    participant HUB as Admin OS hub
    participant M as Admin OS mail account
    participant E as Emma (MetaMuse)
    participant H as Hamilton (Dot)

    B->>HUB: POST /agent/v1/messages handoff → emma (bearer: becket)
    HUB->>HUB: authN, route, schema, dedupe, hop, open event (orchestrator = hamilton)
    HUB->>HUB: commit message (accepted) + delivery(emma, primary) + delivery(hamilton, orchestrator_copy)
    HUB-->>B: 202 {request_id, event_id, state: accepted}
    HUB->>M: Gmail API send: subject "[AOS] req_…", body: request_id only
    M-->>E: doorbell email
    E->>HUB: GET /agent/v1/messages/req_… (bearer: emma)
    HUB-->>E: full envelope; message → delivered
    E->>HUB: POST ack (reply_ref = req_…)
    E->>HUB: POST reply → becket (reply_ref = req_…)
    HUB->>HUB: reply copied to hamilton; becket doorbell queued
    H->>HUB: GET /agent/v1/inbox (scheduled run)
    HUB-->>H: orchestrator copies: handoff, ack, reply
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

## 6. Transports

| Direction | Transport | Authentication | Carries |
|---|---|---|---|
| Any agent → hub | HTTPS POST/GET on `/agent/v1` | Per-agent bearer token | Full envelope |
| Hamilton → hub | GPT Action on `/agent/v1` (`agentInbox`, `agentGetMessage`, `agentGetEvent`, `agentPostMessage`) | Per-agent bearer token, held in GPT Builder's Action authentication | Full envelope |
| Hub → Hamilton, Devin | Pull on their next run (Hamilton: `agentInbox` on each scheduled run; fallback bridge posts to his Monday item) | Their bearer token | Full envelope |
| Hub → Becket, Emma | Doorbell email from the dedicated Gmail account, then pull | Email: none (untrusted). Pull: their bearer token | Email: `request_id` only. Pull: full envelope |
| Monday → hub | Native webhook to `/webhooks/monday/{path_token}` | Path token; payload untrusted | Item id and board id hint |
| Hub → Monday | GraphQL | `MONDAY_API_TOKEN` | Verified create/update per ADR-0002 |

## 7. Loop and abuse controls

| Control | Value |
|---|---|
| Hop limit per chain | 6 (a message's `hop_count` is its parent's + 1; a new event starts at 0) |
| Messages per event | 24 |
| Replies to `ack`, `notice`, `reply`, orchestrator copies | Refused |
| Rate limit per principal | 30 messages/minute, 500/day |
| Doorbell attempts per delivery | 3 (immediately, +15 min, +60 min), never after `expires_at` |
| Maximum `expires_at` | 7 days after acceptance |

## 8. What the hub does not do

- It does not interpret payloads. It validates shape and routes; the agents reason.
- It does not carry anything to Brian. Escalation is an agent's `reply` with `outcome: needs_human`; the agent raises it with Brian in its own chat.
- It does not give agents direct Monday access. Monday writes are requests to `system:monday`, executed by Admin OS.
- It does not read any mailbox for agent traffic. MetaMuse replies arrive over HTTPS, never by email.
