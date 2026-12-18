# Feature 01 — Denial Test Matrix

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **Test file:** `tests/test_agent_hub.py` (plus `tests/test_agent_routes.py`, `tests/test_agent_mcp.py`, `tests/test_doorbell_email.py`, `tests/test_monday_webhook.py`)

Every row is an automated pytest case. All records are synthetic. No test reaches Gmail, Monday, MetaMuse or ChatGPT: adapters are replaced with recording fakes and HTTP is mocked the way the existing suite mocks Monday and Gmail.

## 1. Fixtures

| Fixture | Value |
|---|---|
| Clock | Frozen at `2026-12-18T20:00:00Z` |
| Tokens | `TOK_HAMILTON = "aos_hamilton_SYNTHETIC0000000000000000000000000000000000"`, likewise `TOK_BECKET`, `TOK_EMMA`, `TOK_DEVIN`; `TOK_REVOKED` for becket with `revoked_at` set |
| Routes | The shipped `agent-routes.yaml`; gate `pilot_hamilton_write` **on** unless the row says off; gate `pilot_denied_probe` always off (the loader refuses anything else) |
| Base envelope `H1` | becket → emma `handoff`, `family.handoff`, `synthetic`, intent `"SYNTHETIC-0001 form due Friday"`, `expires_at` `+2 days`, `deadline` `+1 day`, `dedupe_key` `"becket:handoff:synthetic-0001"` |
| `H1_accepted` | `H1` submitted; `request_id` `R1`; state `accepted` |
| `H1_delivered` | `H1_accepted` fetched by emma; state `delivered` |
| Fakes | `FakeDoorbell` records `(to, subject, body)`; `FakeMonday` records GraphQL calls |
| MCP client | `mcp_call(token, method, params, accept="application/json")` posts one JSON-RPC message to `/agent/v1/mcp` with `Authorization: Bearer <token>` |

"Nothing written" in the tables below means: no new `agent_messages`, `agent_deliveries`, `agent_events` row, no transition, and `FakeDoorbell` unchanged.

## 2. Authentication — `AU`

| Id | Case | Request | Expected |
|---|---|---|---|
| AU-01 | Missing token | `H1`, no `Authorization` | `401 missing_token`; one denial; nothing written |
| AU-02 | Wrong scheme | `Authorization: Basic …` | `401 missing_token` |
| AU-03 | Tampered token | `TOK_BECKET` with its last character changed | `401 invalid_token`; denial has `principal = null`, `claimed_sender = becket` |
| AU-04 | Revoked token | `TOK_REVOKED` | `401 invalid_token` |
| AU-05 | API key used as agent token | `Bearer <TIMMENY_OS_API_KEY>` | `401 invalid_token` |
| AU-06 | Agent token on the API-key surface | `TOK_HAMILTON` as `X-API-Key` on `POST /mcp` | `401` (existing behaviour unchanged) |
| AU-07 | Disabled principal | `TOK_EMMA`, emma `enabled = false` | `403 principal_disabled` |
| AU-08 | Hub off | `AGENT_HUB_ENABLED` unset | `503 hub_disabled`; no denial row |
| AU-C1 | Control | `H1` with `TOK_BECKET` | `202`, state `accepted` |

## 3. Unauthorized sender and disallowed route — `RO`

| Id | Case | Request | Expected |
|---|---|---|---|
| RO-01 | Unauthorized sender (spoof) | `H1` with `sender: becket` sent with `TOK_DEVIN` | `403 sender_mismatch`; nothing written |
| RO-02 | Unauthorized sender (system) | `sender: system:monday` with `TOK_HAMILTON` | `403 sender_mismatch` |
| RO-03 | Disallowed route | `TOK_BECKET`, becket → devin `request`, `engineering.request` | `403 route_denied` |
| RO-04 | Disallowed route | `TOK_DEVIN`, devin → emma `notice`, `family.coordination` | `403 route_denied` |
| RO-05 | Disallowed type on allowed pair | `TOK_DEVIN`, devin → hamilton `request` | `403 route_denied` |
| RO-06 | Disallowed route to Monday | `TOK_BECKET`, becket → system:monday `monday.create_item` | `403 route_denied` |
| RO-07 | Self message | `TOK_EMMA`, emma → emma `notice` | `403 route_denied` |
| RO-08 | Unknown recipient | recipient `"brian"` | `422 schema_invalid` |
| RO-09 | Scope not on route | `TOK_HAMILTON`, hamilton → devin with `family.handoff` | `403 scope_denied` |
| RO-10 | Household to Devin | `TOK_HAMILTON`, hamilton → devin `engineering.request`, `household` | `403 classification_denied` |
| RO-11 | Household in pilot | hamilton → system:pilot `notice`, `pilot.synthetic`, `household` | `403 classification_denied` |
| RO-12 | Gate off | gate off; `TOK_HAMILTON`, hamilton → emma `handoff` | `403 route_gated`; no email |
| RO-13 | Pilot route not gated | gate off; hamilton → system:pilot `notice`, synthetic | `202` |
| RO-14 | Pilot denial probe | gate off; `TOK_HAMILTON`, hamilton → system:pilot_denied `notice`, `pilot.synthetic`, synthetic | `403 route_gated`; one denial with recipient `system:pilot_denied`; nothing written; `FakeDoorbell` unchanged |
| RO-15 | Probe independent of Hamilton's gate | gate **on**; same request as RO-14 | `403 route_gated` |
| RO-16 | Probe reachable only by R12 | `TOK_BECKET`, becket → system:pilot_denied `notice`, `pilot.synthetic`, synthetic | `403 route_denied` |
| RO-C1 | Control | gate on; hamilton → devin `request`, `engineering.request`, `synthetic` | `202`; delivery to devin `notified` via `pull` |

## 4. Deadline and expiry — `DL`

| Id | Case | Request | Expected |
|---|---|---|---|
| DL-01 | Expired on arrival | `H1` with `expires_at` = now − 1 s | `422 expired_on_arrival` |
| DL-02 | Expiry too far | `expires_at` = now + 7 days + 1 s | `422 expiry_too_far` |
| DL-03 | Deadline after expiry | `deadline` = `expires_at` + 1 min | `422 deadline_after_expiry` |
| DL-04 | Reply to expired parent | `H1_delivered`, clock advanced past its `expires_at`; emma `reply` to `R1` | `410 parent_expired` |
| DL-05 | Fetch after expiry | clock past `expires_at`; emma `GET /messages/R1` | `410 expired`; state `expired` after sweep |
| DL-06 | Sweep expires | `H1_accepted`, clock past expiry, `POST /agent/v1/dispatch` | message `expired`; delivery `dead`; event `expired`; no email |
| DL-07 | Deadline passing is not expiry | clock past `deadline`, before `expires_at` | state unchanged; inbox shows `overdue: true`; reply still `202` |
| DL-C1 | Control | `expires_at` = now + 7 days exactly | `202` |

## 5. Duplicate `dedupe_key` — `DU`

| Id | Case | Request | Expected |
|---|---|---|---|
| DU-01 | Replay | `H1` submitted twice | second `200`, `duplicate: true`, same `request_id`; one message, one doorbell |
| DU-02 | Conflict | `H1` again with a different `body` | `409 dedupe_conflict`; original untouched |
| DU-03 | Same key, other sender | emma submits a valid message with key `"becket:handoff:synthetic-0001"` | `202` (keys are per sender) |
| DU-04 | Concurrent replay | `H1` submitted by two concurrent requests | one `202`, one `200 duplicate`; one row (unique constraint) |
| DU-05 | Bad key | `dedupe_key: "short"` | `422 schema_invalid` |

## 6. Hop limit — `HP`

| Id | Case | Request | Expected |
|---|---|---|---|
| HP-01 | Hop limit exceeded | A chain where the parent has `hop_count` 6 (built by fixture), child `reply` | `422 hop_limit_exceeded`; nothing written |
| HP-02 | Client lies about hop | `reply` to `R1` (hop 0) with `hop_count: 0` | `422 hop_count_mismatch` |
| HP-03 | Message cap | event with 24 messages; 25th valid message | `429 event_message_cap` |
| HP-C1 | Control | child of a hop-5 parent | `202`, `hop_count: 6` |

## 7. Threading and state transitions — `ST`

| Id | Case | Request | Expected |
|---|---|---|---|
| ST-01 | Invalid state transition | `H1_accepted` (not yet fetched); emma `ack` `R1` | `409 invalid_state_transition` |
| ST-02 | Reply after reply | `H1_delivered` replied once; emma replies again | `409 invalid_state_transition` |
| ST-03 | Cancel after reply | `R1` in `replied`; becket `cancel` | `409 invalid_state_transition` |
| ST-04 | Ack after cancel | `R1` `cancelled`; emma `ack` | `409 invalid_state_transition` |
| ST-05 | Reply to an ack | emma `ack` `A1` of `R1`; becket `reply` with `reply_ref: A1` | `422 reply_to_non_replyable` |
| ST-06 | Reply to a notice | reply referencing a `notice` | `422 reply_to_non_replyable` |
| ST-07 | Ack without reply_ref | `ack` with no `reply_ref` | `422 schema_invalid` |
| ST-08 | Handoff with reply_ref | `handoff` with `reply_ref` | `422 schema_invalid` |
| ST-09 | Unknown parent | `reply` to `req_01JFSYNTH99999999999999999` | `404 reply_ref_not_found` |
| ST-10 | Not party to parent | `TOK_HAMILTON` (gate on), hamilton `reply` to `R1` (becket → emma) | `403 not_party_to_parent` |
| ST-11 | Wrong reply recipient | emma `reply` to `R1` addressed to hamilton | `422 recipient_mismatch` |
| ST-12 | Event mismatch | emma `reply` to `R1` with another event's `event_id` | `422 event_mismatch` |
| ST-13 | Closed event | new `notice` into a `resolved` event | `409 event_closed` |
| ST-14 | Payload kind mismatch | `message_type: ack`, `payload.kind: reply` | `422 schema_invalid` |
| ST-C1 | Control | `H1_delivered`; emma `ack` received, then `reply` done | `202` each; `R1` `acknowledged` then `replied`; event `resolved` |
| ST-C2 | Orchestrator cancel | `H1_delivered`; hamilton `cancel` `R1` (gate on) | `202`; `R1` `cancelled` |

## 8. Orchestrator — `OR`

| Id | Case | Expected |
|---|---|---|
| OR-01 | becket → emma `handoff` | two deliveries: emma `primary` (`doorbell_email`), hamilton `orchestrator_copy` (`pull`); event orchestrator `hamilton`; receipt `orchestrator: hamilton` |
| OR-02 | emma → becket `reply` in that event | hamilton gets a copy |
| OR-03 | hamilton → emma `handoff` | no copy (Hamilton is sender) |
| OR-04 | becket → hamilton `request` | no copy (Hamilton is recipient) |
| OR-05 | hamilton → devin `request` | event orchestrator `null`; no copy |
| OR-06 | Copy created in the same transaction | force the primary delivery insert to fail → neither delivery nor message exists |
| OR-07 | Hamilton cannot ack a copy | hamilton `ack` with `reply_ref` = becket → emma request | `403 not_party_to_parent` |
| OR-08 | Copy fetch does not deliver | hamilton fetches the copy of `R1` | copy `fetched`; `R1` still `accepted` |
| OR-09 | Sender cannot suppress copy | `H1` with an extra field `"orchestrator": null` | `422 schema_invalid` |
| OR-10 | Hamilton sees the timeline | hamilton `GET /events/{event_id}` of a becket ↔ emma event | `200`, all messages |

## 9. Fetch and visibility — `FE`

| Id | Case | Expected |
|---|---|---|
| FE-01 | Recipient fetch | emma fetches `R1` → `200`; `R1` `delivered`; delivery `fetched` |
| FE-02 | Sender fetch | becket fetches `R1` → `200`; state unchanged |
| FE-03 | Stranger fetch | devin fetches `R1` → `404 not_found` (not 403) |
| FE-04 | Forged doorbell | emma fetches a random well-formed `req_…` → `404` |
| FE-05 | Inbox summaries | emma inbox lists `R1` without `payload.body` |
| FE-06 | Stranger event read | devin `GET /events/{event_id}` → `404` |

## 10. Dispatcher and doorbell — `DS`, `DB`

| Id | Case | Expected |
|---|---|---|
| DB-01 | No content in email | `H1` with body containing marker `SYNTHETIC-CANARY-7731` → `FakeDoorbell` subject and body contain `R1` and fixed text only; the marker, intent, sender name, event id and scope are absent |
| DB-02 | Template is constant | doorbells for a `handoff` and an `ack` differ only in `request_id` |
| DB-03 | Doorbell does not deliver | after a successful send, `R1` is `accepted`, delivery `notified` |
| DB-04 | Mail disabled | `AGENT_MAIL_ENABLED` unset → no send; delivery `failed`, `error_code: mail_disabled`, retried later |
| DB-05 | Emma unconfigured | `EMMA_MAIL_ADDRESS` unset → delivery `dead`, `not_configured`; message still fetchable by polling |
| DB-06 | Gmail 5xx | `RETRY`; `next_attempt_at` = +15 min; third failure → `dead` |
| DB-07 | Gmail 400 | `dead`, `gmail_rejected`; no retry |
| DB-08 | Never after expiry | due retry past `expires_at` → `dead`, no send |
| DB-09 | Scope of credential | doorbell mailer requests token with `AGENT_MAIL_*` values, never `GMAIL_*` |
| DS-01 | Sweep key | `POST /agent/v1/dispatch` without/with wrong `X-Dispatch-Key` → `401`; nothing processed |
| DS-02 | No double send | two concurrent sweeps → each due delivery attempted once |
| DS-03 | Logs carry no payload | caplog during `H1` lifecycle contains no body, intent or token |

## 11. Monday — `MW`, `MO`

| Id | Case | Expected |
|---|---|---|
| MW-01 | Wrong path token | `404`; no receipt |
| MW-02 | Challenge | `{"challenge": "SYNTHETIC"}` → `200` with the same body |
| MW-03 | Forged body | body claims a title `"SYNTHETIC-FORGED"`; `FakeMonday` re-read returns `"SYNTHETIC-REAL"` → Hamilton's notice says `SYNTHETIC-REAL` |
| MW-04 | Other board | board id ≠ `TODO_BOARD_ID` → `ignored`; no GraphQL call |
| MW-05 | Duplicate webhook | same body twice → second `duplicate`; one notice |
| MW-06 | Self-caused | item with a mapping updated 2 min ago → `self_caused`; no notice |
| MW-07 | Missing item | re-read returns nothing → `item_missing`; no notice |
| MW-08 | Opaque response | every case after the path check returns `200 {}` |
| MO-01 | Create, no duplicates | hamilton `monday.create_item` → reserve, create, read back, mapping `verified`; reply `done`, `verified: true` |
| MO-02 | Create, duplicate candidate | duplicate report non-empty → no create call; reply `needs_human` |
| MO-03 | Create retry adopts | first create returns 5xx after Monday created the item → retry finds the `admin_os_id` and adopts; one item |
| MO-04 | Update unmapped item | `item_id` without a mapping → no mutation; reply `failed`, `unmapped_item` |
| MO-05 | Board redirect impossible | payload `board: "other"` → `422 schema_invalid` |

## 12. Route file — `RT`

| Id | Case | Expected |
|---|---|---|
| RT-01 | Shipped file loads | 12 routes; every route id unique |
| RT-02 | Unknown principal in a route | loader raises; app startup fails |
| RT-03 | Unknown gate on a route | loader raises |
| RT-04 | Scope allows `household` for `engineering.request` | loader raises (guarded invariant: household never routes to devin) |
| RT-05 | Explicit denials hold | every pair in route-permissions §5 is denied by `authorize()` |
| RT-06 | Probe gate set on | `gates.pilot_denied_probe: true` | loader raises |
| RT-07 | Probe principal reachable | a second route to `system:pilot_denied`, R12 without `gate: pilot_denied_probe`, or `system:pilot_denied` given any adapter but `none` | loader raises in each case |
| RT-08 | No adapter, no send | a delivery to `system:pilot_denied` inserted directly by fixture, then `POST /agent/v1/dispatch` | delivery `dead`, `error_code: no_adapter`; `FakeDoorbell` and `FakeMonday` unchanged |

## 13. Agent MCP endpoint — `MC`

Requests go to `POST /agent/v1/mcp`. "Tool error `x`" means a JSON-RPC success whose result has `isError: true` and `structuredContent.error.code = x`. Each refusal writes what the REST refusal writes.

| Id | Case | Request | Expected |
|---|---|---|---|
| MC-01 | Missing token | `initialize` with no `Authorization` | HTTP `401 missing_token`; one denial; no JSON-RPC body |
| MC-02 | API key header | `X-API-Key: <TIMMENY_OS_API_KEY>`, no bearer | HTTP `401 missing_token` |
| MC-03 | API key as bearer | `Bearer <TIMMENY_OS_API_KEY>` | HTTP `401 invalid_token` |
| MC-04 | Revoked or tampered token | `TOK_REVOKED`; `TOK_HAMILTON` with its last character changed | HTTP `401 invalid_token` each |
| MC-05 | Hub off | `AGENT_HUB_ENABLED` unset; `tools/list` with `TOK_HAMILTON` | HTTP `503 hub_disabled`; no denial row |
| MC-06 | No stream, no session | `GET` and `DELETE /agent/v1/mcp` | `405`, `Allow: POST`; no `Mcp-Session-Id` header on any response |
| MC-07 | Tool list | `tools/list` with `TOK_HAMILTON` | exactly `agent_inbox`, `agent_get_message`, `agent_get_event`, `agent_post_message`; `readOnlyHint` true on the first three, false on `agent_post_message`; `/mcp` `tools/list` (API key) contains no `agent_*` tool |
| MC-08 | Spoofed sender | `agent_post_message` with `H1` (`sender: becket`) and `TOK_HAMILTON` | tool error `sender_mismatch`, `http_status: 403`; nothing written |
| MC-09 | Gate off | gate off; `agent_post_message` hamilton → emma `handoff` | tool error `route_gated`; no email |
| MC-10 | Denial probe over MCP | gate off; `agent_post_message` as RO-14 | tool error `route_gated`; one denial; nothing written; `FakeDoorbell` unchanged |
| MC-11 | REST parity | AU-C1, RO-01, RO-12, DU-01, DU-02, ST-10 each sent once over REST and once over MCP (fresh database) | same code and `http_status`; same rows written |
| MC-12 | Inbox and copies | `H1_accepted`; `agent_inbox(include_copies=true)` with `TOK_HAMILTON`, then `agent_get_message(R1)` | entry with `delivery_role: orchestrator_copy`; copy `fetched`; `R1` still `accepted` |
| MC-13 | Copies excluded | `agent_inbox(include_copies=false)` | no `orchestrator_copy` entries |
| MC-14 | Stranger read | `agent_get_message(R1)` and `agent_get_event` with `TOK_DEVIN` | tool error `not_found`, `http_status: 404` |
| MC-15 | Stateless and framing | `tools/call` with no prior `initialize`; once with `Accept: text/event-stream`, once JSON only | both answered; one SSE `message` event vs a JSON body; notification → `202`, no body |
| MC-16 | Logs carry nothing secret | caplog during MC-08 and MC-C1 | no token, no `Authorization` value, no envelope body or intent |
| MC-17 | Agent token off `/mcp` | `TOK_HAMILTON` as bearer on `POST /mcp` | `401` (existing behaviour unchanged; complements AU-06) |
| MC-C1 | Control | gate off; `agent_post_message` hamilton → system:pilot `notice`, synthetic | `isError: false`; receipt `state: accepted`; repeated → `duplicate: true`, same `request_id` |

## 14. Schema — `SC`

| Id | Case | Expected |
|---|---|---|
| SC-01 | Examples valid | both examples in message-envelope.md §5 validate against `envelope.schema.json` (after replacing ids) and the Pydantic models |
| SC-02 | Models match schema | for a generated set of valid and invalid envelopes, Pydantic and JSON Schema agree |
| SC-03 | Unknown field | any extra top-level or payload field → `422 schema_invalid` |
