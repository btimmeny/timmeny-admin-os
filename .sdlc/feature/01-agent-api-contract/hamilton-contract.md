# Feature 01 — Hamilton HTTPS Contract and Pilot P1

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **Routes:** R01–R04, R07–R11 in [route-permissions.md](./route-permissions.md)

Hamilton is a ChatGPT Dot with scheduled and event-triggered background runs. He verifies his own results and can write without a click when the write is authorized and the runtime permits it. His unattended write path to Railway is **not verified**, so every route on which he writes to another principal ships behind gate `pilot_hamilton_write` until pilot P1 passes.

## 1. Credentials

| Item | Value |
|---|---|
| Base URL | The Railway service URL, `https://<railway-host>` |
| Authentication | `Authorization: Bearer aos_hamilton_<random>` minted with `scripts/mint_agent_token.py hamilton` |
| Storage | Hamilton's runtime secret storage. Never in a prompt, a chat, a file Hamilton can read back, or a Monday item |
| Rotation | Mint a new token, update Hamilton, revoke the old one (`revoked_at`); both work during the overlap |

The token works only on `/agent/v1`; it is not `TIMMENY_OS_API_KEY` and does not open `/mcp` or the admin APIs.

## 2. Endpoints Hamilton uses

| Call | When | Gated |
|---|---|---|
| `GET /agent/v1/inbox?include_copies=true` | Start of every run | No |
| `GET /agent/v1/messages/{request_id}` | For each inbox entry | No |
| `GET /agent/v1/events/{event_id}` | To see a whole family event | No |
| `POST /agent/v1/messages` to `system:pilot` | Pilot P1 only | No (R11) |
| `POST /agent/v1/messages` to becket, emma, devin, `system:monday` | Handoffs, requests, acks, replies, notices, cancels | Yes, until P1 passes |

## 3. Run loop

1. `GET /agent/v1/inbox`. Entries come oldest first with `delivery_role`.
2. For each `primary` entry: fetch it, then (once the gate is on) `ack` it, act, and `reply` if `response_required`. Use `dedupe_key = "hamilton:<message_type>:<reply_ref or local id>"` so a retried run cannot duplicate.
3. For each `orchestrator_copy` entry: fetch it. This marks only the copy as fetched; it never changes the message's state or counts as the recipient's fetch. Hamilton cannot reply to or ack a copy (`reply_to_non_replyable` / `not_party_to_parent`). If he needs to act he sends a new message into the event (`event_id` set): a `notice` to a participant, or a `cancel` of the copied request as orchestrator.
4. For "tell Emma this" from Brian in Hamilton's own chat: `POST` a `handoff` to `emma`, `scope: family.handoff`, `origin: hamilton_chat`, `on_behalf_of: brian`.
5. Retry a `POST` only on `429`, `503` or a network failure, with the same body and `dedupe_key`. A `200` with `duplicate: true` means the earlier attempt landed.

## 4. Responses Hamilton must handle

| Response | Meaning for Hamilton |
|---|---|
| `202` receipt | Accepted; keep the `request_id` |
| `200` `duplicate: true` | Already accepted earlier; treat as success |
| `403 route_gated` | Pilot not passed; tell Brian, do not retry |
| `401` | Token missing or wrong; stop and tell Brian |
| Any other `4xx` | Final; report the code, do not retry |

## 5. Pilot P1 — unattended Railway write path

**Question it answers:** can a background Hamilton run, with no human click, authenticate to Admin OS on Railway, write a message, read it back and confirm it, retry safely, and be refused when it should be?

**Preconditions (Verifier Bot):**

- Feature 01 deployed with `AGENT_HUB_ENABLED=true`, `AGENT_MAIL_ENABLED=false`, `gates.pilot_hamilton_write: false`.
- Hamilton's token minted by Brian and placed in Hamilton's secret storage by Brian.
- Nothing but synthetic data: `scope: pilot.synthetic`, `data_classification: synthetic`, recipient `system:pilot`.

**Steps (a scheduled Hamilton run Brian sets up and does not attend):**

| # | Hamilton does | Expected |
|---|---|---|
| 1 | `POST /agent/v1/messages` a `notice` to `system:pilot`, `topic: "pilot-P1"`, `body: "SYNTHETIC pilot P1 <nonce>"`, `dedupe_key: "hamilton:pilot:p1:<nonce>"` | `202`, `state: accepted`, `request_id` returned |
| 2 | `GET /agent/v1/messages/{request_id}` | `200`, body matches what was sent, `state: delivered` (the sink consumed it) |
| 3 | Repeat step 1 with the identical body | `200`, `duplicate: true`, same `request_id` |
| 4 | `POST` a `handoff` to `emma` with synthetic content | `403 route_gated` (proves the gate holds) |
| 5 | Record the `request_id`, the nonce and each status code in Hamilton's run output | Output is readable by Brian after the run |

**Verifier Bot checks (database and logs, synthetic records only):**

- Exactly one `agent_messages` row with `sender = hamilton`, `recipient = system:pilot`, the nonce in its body, `created_at` inside the scheduled run window.
- One `agent_denials` row `route_gated` for step 4; no `agent_messages` row for it; no email sent.
- No Hamilton chat interaction recorded between the run's start and step 5 (confirmed by Brian).

**Pass:** three scheduled runs on different days pass all steps, and if Hamilton has an event-triggered run type, at least one of the three is event-triggered.

**After a pass:** Verifier Bot attaches the evidence to the backlog item; a PR setting `gates.pilot_hamilton_write: true` is opened and **Brian** approves and merges it. No bot approves or merges the gate change, including the one that opened it.

**On failure:** the gate stays off. Hamilton still receives every family message and orchestrator copy by reading; only his outbound messages wait. Becket ↔ Emma handoffs are unaffected.
