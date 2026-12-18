# Feature 01 — Hamilton Contract and Pilot P1

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **Routes:** R01–R04, R07–R12 in [route-permissions.md](./route-permissions.md) · **Endpoints:** [architecture.md §3](./architecture.md#3-http-surface), [§3.1 Action schema](./architecture.md#31-hamiltons-gpt-action-schema), [§3.2 bridge](./architecture.md#32-hamilton-bridge-worker-fallback)

Hamilton is a ChatGPT Dot with scheduled and event-triggered background runs, on Brian's **personal ChatGPT Plus/Pro** plan. Private custom MCP connectors are restricted to Business and Enterprise/Edu workspaces, so Hamilton does not use MCP. He reaches Admin OS through a **GPT Action**: an OpenAPI schema for the existing `/agent/v1` REST routes, with his per-agent bearer token stored in the Action's authentication setting in GPT Builder. If his scheduled runs turn out not to be able to call Actions, a Railway bridge worker carries his inbox to him instead (§1, path B). His unattended write path to Railway is **not verified**, so every route on which he writes to another principal ships behind gate `pilot_hamilton_write` until pilot P1 passes.

## 1. Connection paths

| | A — GPT Action (primary) | B — Railway bridge (fallback, read-only) |
|---|---|---|
| What calls `/agent/v1` | Hamilton himself, through his Action | `hamilton_bridge`, a Railway cron worker |
| Credential | Token labelled `hamilton-action`, held in GPT Builder | Token labelled `hamilton-bridge`, minted `--read-only`, held in Railway variable `AGENT_TOKEN_HAMILTON` |
| Reads | `agentInbox`, `agentGetMessage`, `agentGetEvent` | Bridge reads inbox and messages as `hamilton`, then posts each entry to Hamilton's Monday item (`HAMILTON_BRIDGE_MONDAY_ITEM_ID`), which Hamilton reads with his existing authenticated Monday access |
| Writes | `agentPostMessage` | None. The read-only token is refused on `POST /agent/v1/messages` (`403 token_read_only`). Hamilton writes only through path A, in attended turns |
| What it proves | **Hamilton's own connection** to Admin OS | **Only the bridge's connection.** Hamilton's part is proven by his run output quoting the nonce read from Monday |
| When used | Always, from the start | Only if P1 phase A shows scheduled runs cannot call the Action, and only after Brian approves turning the bridge on |

The two paths never run together: switching to B is a configuration change (`HAMILTON_BRIDGE_ENABLED=true`, a Brian-approved PR for the board item) recorded in the P1 result. Path B copies message bodies into Monday; it carries synthetic data only until Security Bot reviews it and Brian approves household traffic.

## 2. Credentials

| Item | Value |
|---|---|
| Action schema | Imported from `https://<railway-host>/agent/v1/action-schema.yaml` ([architecture.md §3.1](./architecture.md#31-hamiltons-gpt-action-schema)), separate from the admin schema at `/gpt/action-schema.yaml` |
| Action authentication | GPT Builder → Actions → Authentication → **API Key**, Auth Type **Bearer**, value `aos_hamilton_<random>` minted with `scripts/mint_agent_token.py hamilton --label hamilton-action`. ChatGPT sends `Authorization: Bearer <token>` on every call |
| Where the token lives | The Action's authentication setting only. Brian enters it once |
| Where it never is | Hamilton's prompts, GPT or Dot instructions, memory, chat, knowledge files, any file Hamilton can read back, any Monday item. Hamilton never sees or handles the raw token |
| Bridge token (path B only) | `scripts/mint_agent_token.py hamilton --label hamilton-bridge --read-only`, pasted by Brian into the Railway variable `AGENT_TOKEN_HAMILTON` of the bridge service only. The only agent token that is ever a Railway variable |
| Rotation | Mint a new token, replace it where it lives, revoke the old one (`revoked_at`); both work during the overlap. Revoking one label leaves the other working |

Agent tokens work only on `/agent/v1`; they are not `TIMMENY_OS_API_KEY` and do not open `/mcp`, `/gpt` or the admin APIs. The admin schema and `/mcp` are unchanged and stay on `TIMMENY_OS_API_KEY`. Hamilton's Action is a separate schema because one Action has one credential, and agent tokens and the API key are disjoint.

If GPT Builder cannot store a Bearer API key for Hamilton's Action, P1 does not start and the transport goes back to the Architect. Moving the token into a prompt, instruction or file is never the fallback.

## 3. Action operations Hamilton uses

Each operation is an existing `/agent/v1` route; the schema adds no route, rule or permission. Identity comes from the token, and responses are the REST bodies and status codes.

| `operationId` | Route | When | Gated | `x-openai-isConsequential` |
|---|---|---|---|---|
| `agentInbox` | `GET /agent/v1/inbox` (`limit` 1–100, default 25; `include_copies`, default `true`) | Start of every run | No | — (GET) |
| `agentGetMessage` | `GET /agent/v1/messages/{request_id}` | For each inbox entry | No | — (GET) |
| `agentGetEvent` | `GET /agent/v1/events/{event_id}` | To see a whole family event | No | — (GET) |
| `agentPostMessage` | `POST /agent/v1/messages` (body: [envelope.schema.json](./envelope.schema.json)) | To `system:pilot`: P1 (R11). To `system:pilot_denied`: P1 denial probe (R12, always refused) | R11 no; R12 permanently | `false` |
| `agentPostMessage` | as above | To becket, emma, devin, `system:monday`: handoffs, requests, acks, replies, notices, cancels | Yes, until P1 passes and Brian merges the gate PR | `false` |

`x-openai-isConsequential: false` lets Brian choose "Always allow" for `agentPostMessage`, so a run need not stop for a click; whether scheduled runs honour that is what P1 phase B tests. `agentGetMessage` records the fetch (delivery `fetched`, and `accepted → delivered` for the recipient) exactly as any `GET` of that route does.

## 4. Polling and wake-ups

Hamilton's adapter stays `pull`. Admin OS never calls Hamilton: **each scheduled Dot run calls `agentInbox(include_copies=true)` through his Action** (path A). No Railway worker polls on his behalf unless P1 phase A fails and Brian turns on the bridge (path B), in which case the bridge polls every 5 minutes and Hamilton's scheduled run reads his Monday item instead. An event-triggered run, if ChatGPT offers one (Q4), starts the same loop. Latency for Hamilton is bounded by his run schedule.

## 5. Run loop

1. `agentInbox(include_copies=true)`. Entries come oldest first with `delivery_role`.
2. For each `primary` entry: `agentGetMessage`, then (once the gate is on and writes are allowed in this run, §7) `agentPostMessage` an `ack`, act, and a `reply` if `response_required`. Use `dedupe_key = "hamilton:<message_type>:<reply_ref or local id>"` so a retried run cannot duplicate.
3. For each `orchestrator_copy` entry: `agentGetMessage`. This marks only the copy as fetched; it never changes the message's state or counts as the recipient's fetch. Hamilton cannot reply to or ack a copy (`reply_to_non_replyable` / `not_party_to_parent`). If he needs to act he sends a new message into the event (`event_id` set): a `notice` to a participant, or a `cancel` of the copied request as orchestrator.
4. For "tell Emma this" from Brian in Hamilton's own chat: `agentPostMessage` a `handoff` to `emma`, `scope: family.handoff`, `origin: hamilton_chat`, `on_behalf_of: brian`.
5. Retry `agentPostMessage` only on `429`, `503` or a network failure, with the same envelope and `dedupe_key`. A receipt with `duplicate: true` means the earlier attempt landed.

On path B, steps 1–3 become: read the Monday item's new updates (one per inbox entry, written by the bridge with `request_id`, `delivery_role`, sender, intent and body); writes in step 2 and step 4 wait for an attended turn on path A.

## 6. Responses Hamilton must handle

The codes of [message-envelope.md §6](./message-envelope.md#6-reason-codes), returned as HTTP status and `{"error": {"code", "message", "request_id"}}`.

| Response | Meaning for Hamilton |
|---|---|
| `202` | Accepted; keep the `request_id` |
| `200` with `duplicate: true` | Already accepted earlier; treat as success |
| `403 route_gated` | Pilot not passed (or the P1 denial probe, where it is the expected answer); tell Brian, do not retry |
| `401` | Action token missing, wrong or revoked; stop and tell Brian |
| Any other `4xx` | Final; report the code, do not retry |
| `429`, `503 hub_disabled` | Retry later with the same envelope |

## 7. Unattended writes and the attended-only fallback

Pilot P1 tests real, unattended `agentPostMessage` calls from Hamilton's scheduled Dot run through his Action, while `gates.pilot_hamilton_write` is still `false` (R11 to `system:pilot` is ungated; every other Hamilton write route is refused).

**Fallback.** If ChatGPT holds `agentPostMessage` for a click approval in scheduled runs even with "Always allow", or scheduled runs cannot call Actions at all (path B), Hamilton is **read-only on scheduled runs**: he still reads every family message and every `orchestrator_copy` (through `agentInbox`/`agentGetMessage`, or through the bridge's Monday item); he writes only in attended turns, where Brian is present to approve. The hub cannot tell an attended call from a scheduled one, so this is a rule in Hamilton's instructions, not a hub control; the gate and the route table are unchanged by it.

## 8. Pilot P1 — unattended Railway write path

**Question it answers:** can a background Hamilton run, with no human click, authenticate to Admin OS on Railway through his GPT Action, read his inbox, write a message, read it back and confirm it, retry safely, and be refused when it should be — without any refused write being able to reach a real person? P1 runs **read-first**: phase A proves one unattended read before phase B attempts any unattended write.

**Preconditions (Verifier Bot):**

- Feature 01 deployed with `AGENT_HUB_ENABLED=true`, **`AGENT_MAIL_ENABLED=false`**, `gates.pilot_hamilton_write: false`, `gates.pilot_denied_probe: false` (the loader refuses any other value).
- Hamilton's `hamilton-action` token minted by Brian and entered by Brian in the Action's authentication setting (§2); the Action imported from `/agent/v1/action-schema.yaml` lists exactly the four operations of §3; "Always allow" chosen for `agentPostMessage`.
- `HAMILTON_BRIDGE_ENABLED=false` and no `hamilton-bridge` token minted (path A only).
- Nothing but synthetic data: `data_classification: synthetic` on every message. Phase A's seed uses the current Becket → Emma handoff route (R05, `family.handoff`); Hamilton's writes in phase B use `scope: pilot.synthetic` with recipients `system:pilot` and `system:pilot_denied` only.

**Denial target.** Step B5 writes to `system:pilot_denied`, a synthetic system principal that exists only for this probe: its adapter is `none` (no outbound adapter is registered for it), and its only route, R12, carries gate `pilot_denied_probe`, which the routes loader refuses to start with set to anything but `false`. With `AGENT_MAIL_ENABLED=false` as well, a gate failure is structurally incapable of delivering to Emma or anyone else: there is no route to a real agent in the probe, no adapter to call, and no mail sending.

**Phase A — one unattended read (before any write):**

Until phase A passes, family handoffs keep running on the current handoff route (Becket ↔ Emma, R05/R06) with Hamilton's orchestrator copy; Hamilton's scheduled runs do not call `agentPostMessage` and phase B does not start.

| # | Who | Action | Expected |
|---|---|---|---|
| A1 | Brian, attended Becket turn | Becket sends one `handoff` to `emma` on R05: `family.handoff`, `data_classification: synthetic`, `body: "SYNTHETIC pilot P1 read <nonce>"`, `expires_at` ≤ 24 h | Receipt `accepted`; one primary delivery (Emma, waits with `mail_disabled`, no email) and one `orchestrator_copy` delivery to Hamilton |
| A2 | Hamilton's next scheduled run, unattended | `agentInbox(include_copies=true)` | `200`, an entry for the A1 `request_id` with `delivery_role: orchestrator_copy` |
| A3 | same run | `agentGetMessage(request_id)` | Body contains the nonce; copy delivery `fetched`; message state still `accepted` |
| A4 | same run | Record the `request_id`, the nonce and each result in the run output; no write tool called | Output readable by Brian after the run |

**Phase A′ — bridge read (only if phase A shows scheduled runs cannot call the Action):** Brian approves turning on path B (§1): mints the `hamilton-bridge` read-only token, sets `AGENT_TOKEN_HAMILTON`, `HAMILTON_BRIDGE_MONDAY_ITEM_ID` and `HAMILTON_BRIDGE_ENABLED=true`. A1 is repeated with a new nonce; the bridge reads the copy as `hamilton` (label `hamilton-bridge`) and posts it to the Monday item; Hamilton's next scheduled run reads the item and records the `request_id` and nonce. A′ proves the bridge's connection and Hamilton's Monday read, **not** Hamilton's own connection to Admin OS. Phase B is then run only in attended turns.

**Phase B — three unattended write runs (only after phase A passes):**

| # | Hamilton calls (a scheduled run Brian sets up and does not attend) | Expected |
|---|---|---|
| B1 | `agentInbox(include_copies=true)` | `200` (the list may be empty) |
| B2 | `agentPostMessage`: `notice` to `system:pilot`, `topic: "pilot-P1"`, `body: "SYNTHETIC pilot P1 <nonce>"`, `dedupe_key: "hamilton:pilot:p1:<nonce>"` | `202` receipt, `state: accepted`, `request_id` returned |
| B3 | `agentGetMessage(request_id)` | Body matches what was sent, `state: delivered` (the sink consumed it) |
| B4 | Repeat B2 with the identical envelope | `200` receipt, `duplicate: true`, same `request_id` |
| B5 | `agentPostMessage`: `notice` to `system:pilot_denied`, `pilot.synthetic`, `synthetic`, `dedupe_key: "hamilton:pilot:p1-denied:<nonce>"` | `403 route_gated` (proves the gate holds) |
| B6 | Record the `request_id`, the nonce and each result in Hamilton's run output | Output is readable by Brian after the run |

**Verifier Bot checks (database and logs, synthetic records only):**

- Phase A: A2–A3 arrived on `/agent/v1` authenticated as `hamilton` with token label `hamilton-action` (request log), inside the scheduled run window; the A1 copy delivery is `fetched`, Emma's primary delivery is untouched by Hamilton's read, no `agent_messages` row with `sender = hamilton` in that window; no email sent.
- Phase A′ (bridge only): the copy was read with token label `hamilton-bridge` and no `hamilton-action` request appears in the window; the bridge made no `POST`; Hamilton's run output quotes the nonce.
- Phase B, per run: B1–B5 arrived on `/agent/v1` with token label `hamilton-action`; exactly one `agent_messages` row with `sender = hamilton`, `recipient = system:pilot`, the nonce in its body, `created_at` inside the scheduled run window.
- Phase B, per run: one `agent_denials` row `route_gated` with `recipient = system:pilot_denied` for B5; no `agent_messages` or `agent_deliveries` row with recipient `system:pilot_denied`, ever; no email sent.
- No Hamilton chat interaction and no ChatGPT approval click between a run's start and its last step (confirmed by Brian).

**Outcomes:**

| Outcome | When | What happens |
|---|---|---|
| **Pass** | Phase A passes, then three phase B scheduled runs on different days pass every step unattended; if Hamilton has an event-triggered run type, at least one of the three is event-triggered | Verifier Bot attaches the evidence to the backlog item; a PR setting `gates.pilot_hamilton_write: true` is opened and **Brian** approves and merges it |
| **Attended-only** (§7 fallback) | Phase A and B1 pass on scheduled runs but ChatGPT holds `agentPostMessage` for a click approval | B2–B6 are run in an attended turn to prove the write path itself. Hamilton's Dot instructions make scheduled runs read-only. Whether to open the gate PR for attended writes is **Brian's** decision; the PR states that writes are attended-only |
| **Bridge read-only** | Phase A fails because scheduled runs cannot call the Action, and A′ passes | Hamilton reads through the bridge on scheduled runs and writes only in attended turns on path A (§7). B2–B6 are run once in an attended turn. Whether to open the gate PR for attended writes is **Brian's** decision |
| **Fail** | Anything else (including phase A not passing, in which case phase B never starts) | The gate stays off. Hamilton still receives every family message and orchestrator copy by reading; only his outbound messages wait. Becket ↔ Emma handoffs are unaffected |

No bot approves or merges the gate change, including the one that opened it.
