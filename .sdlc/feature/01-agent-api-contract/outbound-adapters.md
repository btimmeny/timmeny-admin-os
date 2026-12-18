# Feature 01 — Outbound Adapters

**Parent:** [architecture.md](./architecture.md) · **Code location:** `adminos/adapters/outbound/`

An outbound adapter tells a recipient that a delivery is waiting. It never decides whether a message may be sent (the route table did that) and, except for `monday_graphql` and `sink`, it never carries the message content.

## 1. Interface

```python
class AdapterOutcome(StrEnum):
    NOTIFIED = "notified"    # recipient told; wait for fetch
    DELIVERED = "delivered"  # adapter consumed the message itself (system principals)
    RETRY = "retry"          # transient failure; dispatcher schedules next attempt
    FAILED = "failed"        # permanent failure; delivery goes to dead

@dataclass(frozen=True)
class AdapterResult:
    outcome: AdapterOutcome
    error_code: str | None = None    # short, no payload, no address
    reply: dict | None = None        # DELIVERED only: payload of a hub-generated reply

class OutboundAdapter(Protocol):
    name: str
    async def notify(self, delivery: DeliveryView) -> AdapterResult: ...
```

`DeliveryView` exposes `request_id`, `event_id`, `recipient`, `role`, `message_type`, `attempts`, `expires_at`. Only `monday_graphql` and `sink` also receive `payload`. Adapters are resolved from the principal's `adapter` in the routes file through a registry, so tests swap them for fakes.

## 2. Delivery states

```mermaid
stateDiagram-v2
    [*] --> pending: message accepted
    pending --> notified: NOTIFIED
    pending --> fetched: DELIVERED
    pending --> failed: RETRY
    failed --> notified: retry NOTIFIED
    failed --> dead: attempts exhausted / FAILED / past expires_at
    pending --> dead: FAILED
    notified --> fetched: recipient GET /agent/v1/messages/{id}
    pending --> fetched: recipient fetched before notify finished
    fetched --> [*]
    dead --> [*]
```

- A recipient fetch always moves its delivery to `fetched`, whatever state the delivery is in (except `dead` after expiry, which returns `410`).
- A `dead` primary delivery does not change the message state; the message expires at `expires_at` unless the recipient polls and fetches it first. v1 sends no notice about a dead delivery; it shows in the event timeline as `delivery_state: dead`, which Hamilton reads on his runs.

## 3. `pull` — Hamilton and Devin

- `notify` returns `NOTIFIED` immediately and does nothing else: the delivery appears in `GET /agent/v1/inbox`.
- Hamilton and Devin poll on their own schedules. No callback URL is stored or called; neither agent has to expose an endpoint.
- Hamilton polls by calling `agentInbox(include_copies=true)` through his GPT Action at the start of each scheduled ChatGPT Dot run ([hamilton-contract.md §4](./hamilton-contract.md#4-polling-and-wake-ups)). No Railway worker polls on his behalf unless pilot P1 turns on the read-only bridge (path B), which is not an adapter: it reads as Hamilton and posts to his Monday item.

## 4. `doorbell_email` — Becket and Emma (MetaMuse Doorbell + Pull)

MetaMuse's only push trigger is email, it can make authenticated HTTPS calls, and it reliably echoes a `request_id` in a body. Brian has no domain, only Gmail. So:

```mermaid
sequenceDiagram
    participant HUB as Admin OS
    participant GM as Gmail API (dedicated Admin OS account)
    participant MM as MetaMuse (Becket / Emma)
    HUB->>HUB: message accepted (state accepted, delivery pending)
    HUB->>GM: users.messages.send (gmail.send scope)
    GM-->>MM: doorbell email: request_id only
    HUB->>HUB: delivery notified; message still accepted
    MM->>HUB: GET /agent/v1/messages/{request_id} (bearer: own token)
    HUB-->>MM: full envelope; message delivered, delivery fetched
    MM->>HUB: POST /agent/v1/messages ack / reply (reply_ref = request_id)
```

**Sending account.** A Gmail account created only for Admin OS (for example `timmeny.adminos@gmail.com`; the actual address is `AGENT_MAIL_FROM`). OAuth client and refresh token in `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN`, scope `https://www.googleapis.com/auth/gmail.send` only. It is separate from Brian's mailbox credentials (`GMAIL_*`, `gmail.modify`) and never reads mail. The OAuth consent screen must be in production status, not testing, or Google expires the refresh token after 7 days (the same constraint as ADR-0003).

**Implementation.** Reuse the token-refresh approach of `adminos/adapters/gmail.py` (`https://oauth2.googleapis.com/token`), then `POST https://gmail.googleapis.com/gmail/v1/users/me/messages/send` with a base64url RFC 5322 message. A new class `DoorbellMailer` in `adminos/adapters/outbound/doorbell_email.py`; it does not extend the Brian-mailbox client.

**The email, exactly.** Fixed template; the only variable is the `request_id`:

```text
From: Admin OS <AGENT_MAIL_FROM>
To: becket@muse.ai
Subject: [Admin OS] request req_01JFSYNTH00000000000000001
Content-Type: text/plain; charset=utf-8

Admin OS has a message for you.

request_id: req_01JFSYNTH00000000000000001

Fetch it over HTTPS with your Admin OS token. This email contains no message content and needs no reply.
```

- No sender name, event, scope, intent, body, link with a token, or anything else from the envelope.
- The same template is used for primary deliveries of every message type, so an observer cannot tell a handoff from an ack.
- Correlation is by `request_id`. Admin OS never relies on `In-Reply-To`, `References` or subject threading, and never reads replies from email.
- An email reply to the doorbell is ignored (the account does not read mail).

**Outcomes.**

| Condition | Result |
|---|---|
| `AGENT_MAIL_ENABLED` not `true` | `RETRY` with `error_code: mail_disabled`, rescheduled at +15 min without counting as an attempt (the delivery waits; Becket/Emma can still poll) |
| Address not configured (Emma before Q1) | `FAILED`, `not_configured` |
| Gmail 2xx | `NOTIFIED` |
| Gmail 429, 5xx, network error | `RETRY` |
| Gmail 400, 401/403 after a token refresh | `FAILED` (`gmail_rejected`, `gmail_auth`) |

Retry schedule: immediate, +15 min, +60 min, then `dead`; never after `expires_at`. Orchestrator copies to Hamilton use `pull`, so a family message produces at most one email.

**What MetaMuse must do (Becket and Emma standing authorization).**

1. On an email from `AGENT_MAIL_FROM` with subject `[Admin OS] request req_…`, take the `request_id` from the body.
2. `GET https://<railway-host>/agent/v1/messages/{request_id}` with its own bearer token from secure storage.
3. Treat only the fetched envelope as the message. If the fetch fails, do nothing (a forged doorbell yields `404`).
4. Within its standing rule (authenticated messages in `family.*` from `hamilton`, `becket` or `emma`), `POST` an `ack` and, when `response_required`, a `reply` with `reply_ref` set to the `request_id`. Anything outside that rule escalates to Brian.
5. Never reply to an `ack`, `notice` or `reply`.
6. Recommended (Q3): also `GET /agent/v1/inbox` every 15 minutes so a lost email delays delivery instead of dropping it.

## 5. `monday_graphql` — `system:monday`

Executes Hamilton's `monday.create_item` and `monday.update_item` requests. See [monday-boundary.md](./monday-boundary.md#3-outbound-graphql-writes). Returns `DELIVERED` with a `monday.write_result` reply payload; a Monday 5xx or network error returns `RETRY` and the retry goes through the ADR-0002 recover step.

## 6. `sink` — `system:pilot`

Returns `DELIVERED` with no reply. It exists so pilot P1 can prove Hamilton's write path without touching any other agent or system.

## 7. `none` — `system:pilot_denied`

Not an adapter: no `none` entry is registered, so nothing can be called for this principal. `system:pilot_denied` is the pilot P1 denial target; its only route (R12) has a permanently false gate, so no message to it is ever accepted. If a delivery to it were ever created, the dispatcher finds no adapter and marks it `dead` with `error_code: no_adapter`, sending nothing (test RT-08).
