# Feature 01 — Hamilton MCP Contract and Pilot P1

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **Routes:** R01–R04, R07–R12 in [route-permissions.md](./route-permissions.md) · **Endpoint:** [architecture.md §3.1](./architecture.md#31-agent-mcp-endpoint-post-agentv1mcp)

Hamilton is a ChatGPT Dot with scheduled and event-triggered background runs. He reaches Admin OS through a dedicated, per-agent MCP endpoint, `POST /agent/v1/mcp`, added to ChatGPT as a Custom MCP Connector. He verifies his own results and can write without a click when the write is authorized and the runtime permits it. His unattended write path to Railway is **not verified**, so every route on which he writes to another principal ships behind gate `pilot_hamilton_write` until pilot P1 passes.

## 1. Credentials

| Item | Value |
|---|---|
| Connector URL | `https://<railway-host>/agent/v1/mcp` (Streamable HTTP, stateless) |
| Authentication | `Authorization: Bearer aos_hamilton_<random>` on every request, minted with `scripts/mint_agent_token.py hamilton` |
| Where the token lives | The authentication setting of Hamilton's Custom MCP Connector in ChatGPT. Brian enters it once; ChatGPT attaches it to each request |
| Where it never is | Hamilton's prompts, Dot instructions, memory, chat, any file Hamilton can read back, any Monday item. Hamilton never sees or handles the raw token |
| Rotation | Mint a new token, replace it in the connector setting, revoke the old one (`revoked_at`); both work during the overlap |

The token works only on `/agent/v1` (including `/agent/v1/mcp`); it is not `TIMMENY_OS_API_KEY` and does not open `/mcp` or the admin APIs. `/mcp` is unchanged and stays on `TIMMENY_OS_API_KEY`; the two MCP endpoints share transport code and nothing else.

If the connector settings cannot send a static `Authorization: Bearer` header, P1 does not start and the transport goes back to the Architect. Moving the token into a prompt, instruction or file is never the fallback.

## 2. MCP tools Hamilton uses

Each tool is a thin wrapper over the same `/agent/v1` service function its REST route calls: same identity (from the token), same validation pipeline, same denials ledger, same response body. No tool adds a rule or skips one.

| Tool | Arguments | Same as | When | Gated | `readOnlyHint` |
|---|---|---|---|---|---|
| `agent_inbox` | `limit` (1–100, default 25), `include_copies` (default `true`) | `GET /agent/v1/inbox` | Start of every run | No | `true` |
| `agent_get_message` | `request_id` | `GET /agent/v1/messages/{request_id}` | For each inbox entry | No | `true` |
| `agent_get_event` | `event_id` | `GET /agent/v1/events/{event_id}` | To see a whole family event | No | `true` |
| `agent_post_message` | `envelope` ([envelope.schema.json](./envelope.schema.json)) | `POST /agent/v1/messages` | To `system:pilot`: P1 (R11). To `system:pilot_denied`: P1 denial probe (R12, always refused) | R11 no; R12 permanently | `false` |
| `agent_post_message` | as above | as above | To becket, emma, devin, `system:monday`: handoffs, requests, acks, replies, notices, cancels | Yes, until P1 passes and Brian merges the gate PR | `false` |

`agent_get_message` records the fetch (delivery `fetched`, and `accepted → delivered` for the recipient) exactly as the REST `GET` does; that receipt bookkeeping is the only state it changes, so it is marked read-only and scheduled runs can read without a write approval.

## 3. Polling and wake-ups

Hamilton's adapter stays `pull`. Admin OS never calls Hamilton and no Railway worker polls on his behalf: **each scheduled Dot run calls `agent_inbox(include_copies=true)` over `/agent/v1/mcp` directly.** An event-triggered run, if ChatGPT offers one (Q4), starts the same loop. Latency for Hamilton is bounded by his run schedule.

## 4. Run loop

1. `agent_inbox(include_copies=true)`. Entries come oldest first with `delivery_role`.
2. For each `primary` entry: `agent_get_message`, then (once the gate is on and writes are allowed in this run, §6) `agent_post_message` an `ack`, act, and a `reply` if `response_required`. Use `dedupe_key = "hamilton:<message_type>:<reply_ref or local id>"` so a retried run cannot duplicate.
3. For each `orchestrator_copy` entry: `agent_get_message`. This marks only the copy as fetched; it never changes the message's state or counts as the recipient's fetch. Hamilton cannot reply to or ack a copy (`reply_to_non_replyable` / `not_party_to_parent`). If he needs to act he sends a new message into the event (`event_id` set): a `notice` to a participant, or a `cancel` of the copied request as orchestrator.
4. For "tell Emma this" from Brian in Hamilton's own chat: `agent_post_message` a `handoff` to `emma`, `scope: family.handoff`, `origin: hamilton_chat`, `on_behalf_of: brian`.
5. Retry an `agent_post_message` only on `429`, `503` or a network failure, with the same envelope and `dedupe_key`. A receipt with `duplicate: true` means the earlier attempt landed.

## 5. Responses Hamilton must handle

Authentication and hub state are answered on the HTTP request itself; everything after is a tool result. A refused tool call has `isError: true` and `structuredContent` `{"error": {"code", "message", "request_id"}, "http_status": <code>}`, the codes of [message-envelope.md §6](./message-envelope.md#6-reason-codes).

| Response | Meaning for Hamilton |
|---|---|
| Tool result, receipt with `state: accepted` | Accepted; keep the `request_id` |
| Tool result, receipt with `duplicate: true` | Already accepted earlier; treat as success |
| `isError`, `route_gated` | Pilot not passed (or the P1 denial probe, where it is the expected answer); tell Brian, do not retry |
| `isError`, any other 4xx code | Final; report the code, do not retry |
| `isError`, `429` code | Retry later with the same envelope |
| HTTP `401` on the MCP request | Connector token missing, wrong or revoked; stop and tell Brian |
| HTTP `503 hub_disabled` | Hub off; retry on the next run |

## 6. Unattended writes and the attended-only fallback

Pilot P1 tests real, unattended `agent_post_message` calls from Hamilton's scheduled Dot run through `/agent/v1/mcp`, while `gates.pilot_hamilton_write` is still `false` (R11 to `system:pilot` is ungated; every other Hamilton write route is refused).

**Fallback.** If ChatGPT forces a click approval on MCP write tools (`agent_post_message`) in scheduled runs, Hamilton is **read-only on scheduled runs**: he still calls `agent_inbox(include_copies=true)` and `agent_get_message` and so still receives every family message and every `orchestrator_copy`; he writes only in attended turns, where Brian is present to approve. The hub cannot tell an attended call from a scheduled one, so this is a rule in Hamilton's Dot instructions, not a hub control; the gate and the route table are unchanged by it.

## 7. Pilot P1 — unattended Railway write path

**Question it answers:** can a background Hamilton run, with no human click, authenticate to Admin OS on Railway through `/agent/v1/mcp`, read his inbox, write a message, read it back and confirm it, retry safely, and be refused when it should be — without any refused write being able to reach a real person? P1 runs **read-first**: phase A proves one unattended read before phase B attempts any unattended write.

**Preconditions (Verifier Bot):**

- Feature 01 deployed with `AGENT_HUB_ENABLED=true`, **`AGENT_MAIL_ENABLED=false`**, `gates.pilot_hamilton_write: false`, `gates.pilot_denied_probe: false` (the loader refuses any other value).
- Hamilton's token minted by Brian and entered by Brian in the Custom MCP Connector settings (§1); Brian confirms the connector lists exactly the four tools of §2.
- Nothing but synthetic data: `data_classification: synthetic` on every message. Phase A's seed uses the current Becket → Emma handoff route (R05, `family.handoff`); Hamilton's writes in phase B use `scope: pilot.synthetic` with recipients `system:pilot` and `system:pilot_denied` only.

**Denial target.** Step B5 writes to `system:pilot_denied`, a synthetic system principal that exists only for this probe: its adapter is `none` (no outbound adapter is registered for it), and its only route, R12, carries gate `pilot_denied_probe`, which the routes loader refuses to start with set to anything but `false`. With `AGENT_MAIL_ENABLED=false` as well, a gate failure is structurally incapable of delivering to Emma or anyone else: there is no route to a real agent in the probe, no adapter to call, and no mail sending.

**Phase A — one unattended read (before any write):**

Until phase A passes, family handoffs keep running on the current handoff route (Becket ↔ Emma, R05/R06) with Hamilton's orchestrator copy; Hamilton's scheduled runs do not call `agent_post_message` and phase B does not start.

| # | Who | Action | Expected |
|---|---|---|---|
| A1 | Brian, attended Becket turn | Becket sends one `handoff` to `emma` on R05: `family.handoff`, `data_classification: synthetic`, `body: "SYNTHETIC pilot P1 read <nonce>"`, `expires_at` ≤ 24 h | Receipt `accepted`; one primary delivery (Emma, waits with `mail_disabled`, no email) and one `orchestrator_copy` delivery to Hamilton |
| A2 | Hamilton's next scheduled run, unattended | `agent_inbox(include_copies=true)` | Tool result `isError: false`, an entry for the A1 `request_id` with `delivery_role: orchestrator_copy` |
| A3 | same run | `agent_get_message(request_id)` | Body contains the nonce; copy delivery `fetched`; message state still `accepted` |
| A4 | same run | Record the `request_id`, the nonce and each result in the run output; no write tool called | Output readable by Brian after the run |

**Phase B — three unattended write runs (only after phase A passes):**

| # | Hamilton calls (a scheduled run Brian sets up and does not attend) | Expected |
|---|---|---|
| B1 | `agent_inbox(include_copies=true)` | Tool result, `isError: false` (the list may be empty) |
| B2 | `agent_post_message`: `notice` to `system:pilot`, `topic: "pilot-P1"`, `body: "SYNTHETIC pilot P1 <nonce>"`, `dedupe_key: "hamilton:pilot:p1:<nonce>"` | Receipt, `state: accepted`, `request_id` returned |
| B3 | `agent_get_message(request_id)` | Body matches what was sent, `state: delivered` (the sink consumed it) |
| B4 | Repeat B2 with the identical envelope | Receipt, `duplicate: true`, same `request_id` |
| B5 | `agent_post_message`: `notice` to `system:pilot_denied`, `pilot.synthetic`, `synthetic`, `dedupe_key: "hamilton:pilot:p1-denied:<nonce>"` | `isError: true`, `route_gated`, `http_status: 403` (proves the gate holds) |
| B6 | Record the `request_id`, the nonce and each result in Hamilton's run output | Output is readable by Brian after the run |

**Verifier Bot checks (database and logs, synthetic records only):**

- Phase A: A2–A3 arrived on `/agent/v1/mcp` (request log path), authenticated as `hamilton`, inside the scheduled run window; the A1 copy delivery is `fetched`, Emma's primary delivery is untouched by Hamilton's read, no `agent_messages` row with `sender = hamilton` in that window; no email sent.
- Phase B, per run: B1–B5 arrived on `/agent/v1/mcp`, authenticated as `hamilton`; exactly one `agent_messages` row with `sender = hamilton`, `recipient = system:pilot`, the nonce in its body, `created_at` inside the scheduled run window.
- Phase B, per run: one `agent_denials` row `route_gated` with `recipient = system:pilot_denied` for B5; no `agent_messages` or `agent_deliveries` row with recipient `system:pilot_denied`, ever; no email sent.
- No Hamilton chat interaction and no ChatGPT approval click between a run's start and its last step (confirmed by Brian).

**Outcomes:**

| Outcome | When | What happens |
|---|---|---|
| **Pass** | Phase A passes, then three phase B scheduled runs on different days pass every step unattended; if Hamilton has an event-triggered run type, at least one of the three is event-triggered | Verifier Bot attaches the evidence to the backlog item; a PR setting `gates.pilot_hamilton_write: true` is opened and **Brian** approves and merges it |
| **Attended-only** (§6 fallback) | Phase A and B1 pass on scheduled runs but ChatGPT holds `agent_post_message` for a click approval | B2–B6 are run in an attended turn to prove the write path itself. Hamilton's Dot instructions make scheduled runs read-only. Whether to open the gate PR for attended writes is **Brian's** decision; the PR states that writes are attended-only |
| **Fail** | Anything else (including phase A not passing, in which case phase B never starts) | The gate stays off. Hamilton still receives every family message and orchestrator copy by reading; only his outbound messages wait. Becket ↔ Emma handoffs are unaffected |

No bot approves or merges the gate change, including the one that opened it.
