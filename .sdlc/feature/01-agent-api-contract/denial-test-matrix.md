# Feature 01 — Denial Test Matrix

**Parent:** [agent-api-contract.md](./agent-api-contract.md) · **Test file:** `tests/test_agent_hub.py` (plus `tests/test_agent_routes.py`, `tests/test_hamilton_signal.py`, `tests/test_orchestrator_worker.py`, `tests/test_hamilton_status.py`, `tests/test_agent_crash_recovery.py`, `tests/test_doorbell_email.py`, `tests/test_monday_webhook.py`)

Every row is an automated pytest case. All records are synthetic.

**v1 / v2.** In v1 every pipeline row (`RO`, `DL`, `SD`, `OB`, `CX`, `DU`, `HP`, `ST`, `OR`, `RD`, `DB`, `HS`, `OW`, `OP`, `MW`, `RT`, `SC`, and `CR-03`–`CR-05`, `CR-07`) is driven through the pickup intake: the fixture creates a `FakeMonday` pickup item as the sender's Monday user, and "`403 route_denied`" means `Hub status = rejected`, `Hub reason = route_denied`, one denial row, no door-knock. `AU`, `FE`, `AS`, `HB` and `CR-01`/`CR-02`/`CR-06` exercise the v2 HTTPS surface and are written when v2 is un-parked. Section 15 (`PK`) is v1 only. No test reaches Gmail, Monday, MetaMuse or ChatGPT: adapters are replaced with recording fakes and HTTP is mocked the way the existing suite mocks Monday and Gmail.

## 1. Fixtures

| Fixture | Value |
|---|---|
| Clock | Frozen at `2026-12-18T20:00:00Z` |
| Tokens | `TOK_HAMILTON = "aos_hamilton_SYNTHETIC0000000000000000000000000000000000"`, likewise `TOK_BECKET`, `TOK_EMMA`, `TOK_DEVIN`, `TOK_WITNESS` (`pilot_witness`); `TOK_REVOKED` for becket with `revoked_at` set. `TOK_HAMILTON` exists only in tests, to exercise the routes a future Hamilton transport will use; no Hamilton token is minted in production in v1 |
| Routes | The shipped `agent-routes.yaml`; gate `pilot_hamilton_write` **on** unless the row says off; gate `pilot_denied_probe` always off (the loader refuses anything else) |
| Base envelope `H1` | becket → emma `handoff`, `family.handoff`, `synthetic`, intent `"SYNTHETIC-0001 form due Friday"`, `expires_at` `+2 days`, `deadline` `+1 day`, `dedupe_key` `"becket:handoff:synthetic-0001"` |
| `H1_accepted` | `H1` submitted; `request_id` `R1`; state `accepted` |
| `H1_delivered` | `H1_accepted` fetched by emma; state `delivered` |
| Fakes | `FakeDoorbell` records `(to, subject, body)` for doorbells, signals and alerts; `FakeMonday` records GraphQL calls, including updates on the status item `9000000001` (`HAMILTON_STATUS_MONDAY_ITEM_ID`) |
| Canary | Every payload text field in fixtures contains `SYNTHETIC-CANARY-7731`; it must never appear in an email, a Monday call or a log line |
| Restart | `restart_app()` disposes the app and its session, builds a new one against the same database, and runs its startup sweep |
| Monday users (v1) | `MU_BECKET=91001`, `MU_EMMA=91002`, `MU_HAMILTON=91003`, `MU_WITNESS=91004`, `MU_ADMINOS=91000`; pickup board `9100000000` |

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
| AU-09 | Body too large | `H1` padded to 16 KB + 1 byte | `413 payload_too_large`; no denial row (logged only); nothing written |
| AU-10 | Token bound to its principal | `H1_accepted`; `TOK_WITNESS` on `GET /agent/v1/messages/R1` | `404 not_found`; Hamilton's copy delivery unchanged |
| AU-11 | Token label logged, token not | caplog during AU-C1 and AU-03 | label and principal present; no token, no `Authorization` value |
| AU-C1 | Control | `H1` with `TOK_BECKET` | `202`, state `accepted` |

## 3. Unauthorized sender and disallowed route — `RO`

| Id | Case | Request | Expected |
|---|---|---|---|
| RO-01 | Unauthorized sender (spoof) | `H1` with `sender: becket` sent with `TOK_DEVIN` | `403 sender_mismatch`; nothing written |
| RO-02 | Unauthorized sender (system) | `sender: system:monday` with `TOK_HAMILTON` | `403 sender_mismatch` |
| RO-03 | Wrong scope on a MetaMuse–Devin route | `TOK_BECKET`, becket → devin `request`, `engineering.request` | `422 scope_mismatch` (R18 derives `engineering.coordination`) |
| RO-04 | Devin claims a family scope | `TOK_DEVIN`, devin → emma `notice`, `family.coordination` | `422 scope_mismatch` (R19 derives `engineering.coordination`; Devin never gets a family scope) |
| RO-05 | Disallowed type on allowed pair | `TOK_DEVIN`, devin → hamilton `request` | `403 route_denied` |
| RO-06 | Disallowed route to Monday | `TOK_BECKET`, becket → system:monday `monday.create_item` | `403 route_denied` |
| RO-07 | Self message | `TOK_EMMA`, emma → emma `notice` | `403 route_denied` |
| RO-08 | Unknown recipient | recipient `"brian"` | `422 schema_invalid` |
| RO-09 | Scope not on route | `TOK_HAMILTON`, hamilton → devin with `family.handoff` | `403 scope_denied` |
| RO-10 | Household to Devin | `TOK_HAMILTON`, hamilton → devin `engineering.request`, `household` | `403 classification_denied` |
| RO-11 | Household in pilot | hamilton → pilot_witness `notice`, `household` | `403 classification_denied` |
| RO-12 | Gate off | gate off; `TOK_HAMILTON`, hamilton → emma `handoff` | `403 route_gated`; no email |
| RO-13 | Pilot route not gated | gate off; hamilton → pilot_witness `request`, synthetic | `202`; delivery to pilot_witness `notified` via `pull` |
| RO-14 | Pilot denial probe | gate off; `TOK_HAMILTON`, hamilton → system:pilot_denied `notice`, `pilot.synthetic`, synthetic | `403 route_gated`; one denial with recipient `system:pilot_denied`; nothing written; `FakeDoorbell` unchanged |
| RO-15 | Probe independent of Hamilton's gate | gate **on**; same request as RO-14 | `403 route_gated` |
| RO-16 | Probe reachable only by R12 | `TOK_BECKET`, becket → system:pilot_denied `notice`, `pilot.synthetic`, synthetic | `403 route_denied` |
| RO-17 | Witness only reaches Hamilton | `TOK_WITNESS`, pilot_witness → emma `notice` | `403 route_denied` |
| RO-18 | Others cannot reach the witness | `TOK_BECKET`, becket → pilot_witness `notice` | `403 route_denied` |
| RO-19 | Worker cannot reach Hamilton or act | hub writes as `system:orchestrator_worker` a `notice` to hamilton, and a `cancel` to emma | `route_denied` for each; nothing written |
| RO-C1 | Control | gate on; hamilton → devin `request`, `engineering.request`, `synthetic` | `202`; delivery to devin `notified` via `devin_wake` |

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

## 4a. Server-derived fields — `SD`

| Id | Case | Request | Expected |
|---|---|---|---|
| SD-01 | Scope omitted | `H1` without `scope` | `202`; stored and echoed `scope: family.handoff` |
| SD-02 | Scope contradicts derivation | `H1` with `scope: family.coordination` | `422 scope_mismatch`; nothing written |
| SD-03 | Reply claims another scope | `H1_delivered`; emma `reply` with `scope: engineering.request` | `422 scope_mismatch` |
| SD-04 | Reply downgrades classification | `H1` opened as `household` (body still carries the canary); emma `reply` with `data_classification: synthetic` | `422 classification_mismatch` |
| SD-05 | Opening message without classification | `H1` without `data_classification` | `422 classification_required` |
| SD-06 | Synthetic without marker | `H1` with every text field free of `SYNTHETIC` | `422 synthetic_marker_missing` |
| SD-07 | Child inherits | `H1_delivered`; emma `reply` without `scope` or `data_classification` | `202`; stored with the event's values |
| SD-C1 | Control | `H1` with `scope: family.handoff` | `202` |

## 4b. `on_behalf_of` — `OB`

| Id | Case | Request | Expected |
|---|---|---|---|
| OB-01 | Becket asserts Brian | `H1` with `payload.on_behalf_of: brian` | `403 on_behalf_of_denied`; one denial; nothing written |
| OB-02 | Emma asserts Brian | emma → becket `handoff` with `on_behalf_of: brian` | `403 on_behalf_of_denied` |
| OB-03 | Hamilton asserts Brian | gate on; `TOK_HAMILTON`, hamilton → emma `handoff`, `on_behalf_of: brian` | `202`; `agent_messages.on_behalf_of = brian`; transition reason `asserted_on_behalf_of:brian`; event timeline shows it as asserted by hamilton |
| OB-C1 | Control | `H1` without `on_behalf_of` | `202` |

## 4c. Cancel and expiry races — `CX`

| Id | Case | Request | Expected |
|---|---|---|---|
| CX-01 | Cancel before fetch | `H1_accepted`; becket `cancel` `R1`; emma fetches `R1` | `200` with `state: cancelled`; delivery `fetched` |
| CX-02 | Cancel after ack, not acted | `R1` acknowledged by emma, then cancelled; emma `reply` `outcome: stopped`, `after_terminal: true` | `202`; `R1` stays `cancelled`; Hamilton gets a copy |
| CX-03 | Cancel after ack, already acted | as CX-02 with `outcome: done` | `202`; `R1` stays `cancelled`; timeline marks the reply `after_terminal` |
| CX-04 | Second after-terminal report | CX-02, then another `after_terminal` reply | `409 invalid_state_transition` |
| CX-05 | Report without prior ack | `R1` fetched (not acked) then cancelled; emma `after_terminal` reply | `409 invalid_state_transition` |
| CX-06 | Expired after fetch, before ack | `H1_delivered`; clock past `expires_at`; emma fetches | `410 expired` |
| CX-07 | Expired after ack | `R1` acknowledged; clock past `expires_at`; emma fetches, then `after_terminal` reply `done` | `200` with `state: expired`; reply `202`; `R1` stays `expired` |
| CX-08 | Report window closed | as CX-07, clock 24 h + 1 s after `expires_at` | `410 parent_expired` |
| CX-09 | After-terminal on a live parent | `R1` acknowledged, not terminal; `after_terminal: true` reply | `409 invalid_state_transition` |

## 5. Duplicate `dedupe_key` — `DU`

| Id | Case | Request | Expected |
|---|---|---|---|
| DU-01 | Replay | `H1` submitted twice | second `200`, `duplicate: true`, same `request_id`; one message, one doorbell |
| DU-02 | Conflict | `H1` again with a different `body` | `409 dedupe_conflict`; original untouched |
| DU-03 | Same key, other sender | emma submits a valid message with key `"becket:handoff:synthetic-0001"` | `202` (keys are per sender) |
| DU-04 | Concurrent replay | `H1` submitted by two concurrent requests | one `202`, one `200 duplicate`; one row (unique constraint) |
| DU-05 | Bad key | `dedupe_key: "short"` | `422 schema_invalid` |
| DU-06 | Dedupe survives redaction | `H1` accepted; redaction job run on its event; `H1` replayed | `200`, `duplicate: true`, same `request_id`; `payload_sha256` and `dedupe_key` kept |
| DU-07 | No row deletion | redaction and every sweep run with the clock at `expires_at` + 29 days | the `agent_messages` row still exists |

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
| OR-01 | becket → emma `handoff` | two deliveries: emma `primary` (`doorbell_email`), hamilton `orchestrator_copy` (`gmail_signal`, with a `hamilton_signals` row in the same transaction); event orchestrator `hamilton`; receipt `orchestrator: hamilton` |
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
| FE-01 | Recipient fetch | emma fetches `R1` → `200`; `R1` `delivered`; delivery `fetched`, not `acked` |
| FE-02 | Sender fetch | becket fetches `R1` → `200`; state unchanged |
| FE-03 | Stranger fetch | devin fetches `R1` → `404 not_found` (not 403) |
| FE-04 | Forged doorbell | emma fetches a random well-formed `req_…` → `404` |
| FE-05 | Inbox summaries | emma inbox lists `R1` without `payload.body` |
| FE-06 | Stranger event read | devin `GET /events/{event_id}` → `404` |

## 9a. Fetched is not received — `RD`

| Id | Case | Expected |
|---|---|---|
| RD-01 | Fetched but unacked stays visible | `H1_delivered`; emma inbox lists `R1` with `fetched_unacked: true` |
| RD-02 | One redelivery | `H1_delivered`; clock + 30 min; sweep | one more `FakeDoorbell` send to emma with `R1`; `redelivered_at` set; transition `redelivered`; `R1` still `delivered` |
| RD-03 | Only once | RD-02, clock + 60 min, sweep again | no further doorbell |
| RD-04 | Ack ends it | RD-02, then emma `ack` | delivery `acked`; `R1` leaves emma's inbox |
| RD-05 | Dead letter on expiry | RD-03, clock past `expires_at`, sweep | `R1` `expired`; one `unacked_expired` alert to `AGENT_ALERT_ADDRESS` |
| RD-06 | Same rule for Hamilton's copy | OR-01; no `ACK`; clock + 30 min; sweep | one re-signal for the copy (new `signal_id`); copy delivery not `acked` |
| RD-07 | Hamilton's `ACK` ends it | OR-01; accepted `ACK` for the copy's signal | copy `acked`; `R1` state unchanged |
| RD-08 | Non-replyable messages | emma fetches a `notice` addressed to her | delivery `acked` on fetch; no redelivery |
| RD-09 | Fetch never hides a message | emma fetches `R1` repeatedly without acking | inbox keeps listing it until expiry |

## 10. Dispatcher and doorbell — `DS`, `DB`

| Id | Case | Expected |
|---|---|---|
| DB-01 | No content in email | `H1` with body containing marker `SYNTHETIC-CANARY-7731` → `FakeDoorbell` subject and body contain `R1` and fixed text only; the marker, intent, sender name, event id and scope are absent |
| DB-02 | Template is constant | doorbells for a `handoff` and an `ack` differ only in `request_id` |
| DB-03 | Doorbell does not deliver | after a successful send, `R1` is `accepted`, delivery `notified` |
| DB-04 | Mail disabled | `AGENT_MAIL_ENABLED` unset → no send; delivery `failed`, `error_code: mail_disabled`, retried later |
| DB-05 | Emma unconfigured | `EMMA_MAIL_ADDRESS` unset → delivery `dead`, `not_configured`; message still fetchable by polling; one `dead_delivery` alert |
| DB-06 | Gmail 5xx | `RETRY`; `next_attempt_at` = +15 min; third failure → `dead` |
| DB-07 | Gmail 400 | `dead`, `gmail_rejected`; no retry |
| DB-08 | Never after expiry | due retry past `expires_at` → `dead`, no send |
| DB-09 | Scope of credential | doorbell mailer requests token with `AGENT_MAIL_*` values, never `GMAIL_*` |
| DB-10 | Knock format | `H1` accepted → From is `AGENT_MAIL_FROM` (`brian.timmeny@gmail.com`), subject `[Admin OS] knock R1`, body is the fixed wake-only text ("AUTOMATED KNOCK FROM ADMIN OS. NOT A MESSAGE FROM BRIAN. WAKE ONLY.") plus ids; the Hamilton signal has the same first line and subject prefix |
| DB-11 | Recipient allow-list | mailer asked to send to `someone@example.com` | no send; `FAILED`, `recipient_not_allowed`; one alert |
| DB-12 | Token scope | fake tokeninfo returns `gmail.send gmail.readonly` | mailer refuses to start; hub reports mail `not_configured` |
| DB-13 | Alerts are not knocks | every alert | subject `[Admin OS] alert …`, recipient `AGENT_ALERT_ADDRESS` only; never `knock`, never an agent address |
| DW-01 | Devin wake carries ids only | hamilton → devin `request` with canary accepted | one Devin API call to `DEVIN_WAKE_SESSION_ID` with `request_id`, pickup item id and `board: engineering`; canary, scope and sender absent |
| DW-02 | Devin wake retry | Devin API 503 | `RETRY`, next at +15 min; 401 → `dead`, `devin_auth`, alert |
| DW-03 | Pushed, not polled | item accepted from a webhook | the knock, signal or Devin wake is attempted in the same request, before any sweep runs (no `pending` delivery left with `next_attempt_at ≤ now` after the webhook returns) |
| DS-01 | Sweep key | `POST /agent/v1/dispatch` without/with wrong `X-Dispatch-Key` → `401`; nothing processed |
| DS-02 | No double send | two concurrent sweeps → each due delivery attempted once |
| DS-03 | Logs carry no payload | caplog during `H1` lifecycle contains no body, intent, token, nonce or canary |
| DS-04 | Startup sweep | a `pending` delivery with `next_attempt_at` in the past; `restart_app()` | sent once by the startup sweep, before any cron call |

## 10a. Crash and duplicate work — `CR`

| Id | Case | Fault injected | Expected after restart |
|---|---|---|---|
| CR-01 | Railway restarts after saving a handoff, before the doorbell | `H1` submitted with the inline adapter call patched to raise `SystemExit` after commit; `restart_app()` | `R1` and its deliveries exist; the startup sweep sends **exactly one** doorbell for `R1` and one signal for Hamilton's copy; delivery `notified` |
| CR-02 | Crash after Gmail accepted the doorbell, before `notified_at` was written | `DoorbellMailer.send` returns, then the process raises before the outcome commits; `restart_app()` | at most one further doorbell with the same `request_id` (at-least-once); one message, one delivery; emma's fetch works once |
| CR-03 | Monday adapter stops after the downstream write, before posting its reply | hamilton `monday.create_item`; `FakeMonday` create and read-back succeed, then the adapter raises before writing the `monday.write_result` reply; `restart_app()`; sweep | ADR-0002 recover finds the `admin_os_id` and **adopts**: `FakeMonday` has exactly one create call; exactly one `monday.write_result` reply (`done`, `verified: true`); request `replied` |
| CR-04 | Orchestrator worker stops after alerting Brian, before recording completion | OW-01 with the worker raising after the alert email is sent and before `completed_at`; `restart_app()`; sweep | the `alert_brian` row is reconciled from `agent_alerts`: no second alert; `notify_sender` runs once |
| CR-05 | Worker stops after its notice committed, before recording completion | as CR-04, raise after the `notify_sender` notice commits | reconciled by `dedupe_key` `orchestrator_worker:notify:<delivery_id>`: one notice, no second doorbell |
| CR-06 | Restart between signal row and send | OR-01 with the signal send patched to raise after commit; `restart_app()` | exactly one signal sent by the startup sweep; same `signal_id` |
| CR-07 | Recipient restarts after acting, before replying (agent-side contract) | test harness recipient acks `R1`, records its own action for `R1`, stops; restarted harness re-fetches | `R1` still `acknowledged`; harness sees its record and sends one `reply` without repeating the action; the hub accepts exactly one reply |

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
| MW-09 | Bad signature | signed webhook type, JWT signed with another secret | receipt `bad_signature`; no GraphQL call; one alert in the hour |
| MW-10 | v2: `ACK` on the status item | webhook for item `9000000001`; re-read returns an `ACK` update and an Admin OS status line | receipt `ack_recorded`; one `hamilton_signal_acks` row; status line ignored; no notice |
| MO-01 | Create, no duplicates | hamilton `monday.create_item` → reserve, create, read back, mapping `verified`; reply `done`, `verified: true` |
| MO-02 | Create, duplicate candidate | duplicate report non-empty → no create call; reply `needs_human` |
| MO-03 | Create retry adopts | first create returns 5xx after Monday created the item → retry finds the `admin_os_id` and adopts; one item |
| MO-04 | Update unmapped item | `item_id` without a mapping → no mutation; reply `failed`, `unmapped_item` |
| MO-05 | Board redirect impossible | payload `board: "other"` → `422 schema_invalid` |

## 12. Route file — `RT`

| Id | Case | Expected |
|---|---|---|
| RT-01 | Shipped file loads | 20 routes; every route id unique; `escalates_to` is `brian` for hamilton, becket, devin, pilot_witness and `sherry` for emma |
| RT-02 | Unknown principal in a route | loader raises; app startup fails |
| RT-03 | Unknown gate on a route | loader raises |
| RT-04 | Scope allows `household` for `engineering.request` | loader raises (guarded invariant: household never routes to devin) |
| RT-05 | Explicit denials hold | every pair in route-permissions §5 is denied by `authorize()` |
| RT-06 | Probe gate set on | `gates.pilot_denied_probe: true` | loader raises |
| RT-07 | Probe principal reachable | a second route to `system:pilot_denied`, R12 without `gate: pilot_denied_probe`, or `system:pilot_denied` given any adapter but `none` | loader raises in each case |
| RT-09 | Bridge principal in a route | any route naming `system:hamilton_status` | loader raises |
| RT-10 | Worker over-reach | a route from `system:orchestrator_worker` to `hamilton`, or with a type other than `notice` | loader raises |
| RT-08 | No adapter, no send | a delivery to `system:pilot_denied` inserted directly by fixture, then `POST /agent/v1/dispatch` | delivery `dead`, `error_code: no_adapter`; `FakeDoorbell` and `FakeMonday` unchanged |

## 13. Hamilton — `AS`, `HS`, `OW`, `HB`

### No agent tool schema — `AS`

| Id | Case | Request | Expected |
|---|---|---|---|
| AS-01 | No Action schema route | `GET /agent/v1/action-schema.yaml`, hub on and off | `404`; no file `docs/agent-action-openapi.yaml` exists |
| AS-02 | Admin schema stays apart | parse `docs/gpt-action-openapi.yaml` | no `/agent/v1` path; security still `ApiKeyAuth` |
| AS-03 | Agent token off admin surfaces | `TOK_HAMILTON` as bearer on `POST /mcp` and on a `/gpt` operation | `401` (existing behaviour unchanged; complements AU-06) |
| AS-04 | No blanket non-consequential write | scan every OpenAPI file under `docs/` and `config/` | no operation on `POST /agent/v1/messages` carries `x-openai-isConsequential: false` |

### Signal and acknowledgment — `HS`

| Id | Case | Expected |
|---|---|---|
| HS-01 | Signal carries no payload | OR-01 with the canary in `intent` and `body` | one `FakeDoorbell` send to `HAMILTON_SIGNAL_ADDRESS`; the body has exactly the fields of hamilton-contract.md §3; canary, intent and body absent; no send to a MetaMuse address for the copy |
| HS-02 | One signal per Hamilton delivery | becket → hamilton `request` (primary) and OR-01 (copy) | one signal each; distinct `signal_id`s; nonces stored only as SHA-256 |
| HS-03 | Accepted `ACK` | `ACK <signal_id> <nonce> <ts>` update on the status item | outcome `accepted`; delivery `acked`, `acked_at` set; message state unchanged; `hamilton_ts` stored |
| HS-04 | Wrong nonce | valid `signal_id`, other nonce | `nonce_mismatch`; delivery unchanged; `ack_anomaly` alert |
| HS-05 | Forged signal acknowledged | unknown `signal_id` | `unknown_signal`; nothing changes; `ack_anomaly` alert |
| HS-06 | Duplicate `ACK` | HS-03 twice (two Monday updates) | second `duplicate`; one acknowledgment |
| HS-07 | Malformed | `ACK` with a missing token or a non-RFC 3339 time | `malformed`; alert |
| HS-08 | Signals off | `HAMILTON_SIGNAL_ENABLED` unset | no send; delivery `failed`, `signal_disabled`, retried later |
| HS-09 | Time-critical flag | `deadline` = acceptance + 3 h → `time_critical: true`; + 5 h → `false`; a `cancel` → `true`; `ack_by` = `signalled_at` + 15 min |
| HS-10 | Signals independent of doorbells | `AGENT_MAIL_ENABLED` unset, `HAMILTON_SIGNAL_ENABLED=true`, OR-01 | signal sent; emma's doorbell not sent (`mail_disabled`) |

### Callable orchestrator worker — `OW`

| Id | Case | Expected |
|---|---|---|
| OW-01 | Missed time-critical `ACK` | OR-01 with `deadline` + 1 h; no `ACK`; clock past `ack_by`; sweep | `agent_worker_actions` rows `mark_missed`, `alert_brian`, `notify_sender` once each; one `orchestrator_ack_missed` alert; one `notice` system:orchestrator_worker → becket (R14), `topic: orchestrator_unavailable`, fixed body; Hamilton gets a copy of it, not time-critical |
| OW-02 | Not time-critical | OR-01 without `deadline`; past `ack_by` | no worker actions (redelivery rule only) |
| OW-03 | Acked in time | OW-01 with an accepted `ACK` before `ack_by` | no worker actions |
| OW-04 | Idempotent | OW-01, sweep twice and call `POST /agent/v1/dispatch` `{"worker": "orchestrator"}` | still one row per action, one alert, one notice |
| OW-05 | Never acts as Hamilton | after OW-01 | no `agent_messages` row with `sender = hamilton`; `R1` state unchanged; Hamilton's copy not `fetched` or `acked`; no payload in the worker's notice or alert |
| OW-06 | On-demand call needs the key | `POST /agent/v1/dispatch` `{"worker": "orchestrator"}` without or with a wrong `X-Dispatch-Key` | `401`; nothing runs |
| OW-07 | Late `ACK` | OW-01, then an accepted `ACK` | recorded `accepted`, `late: true`; delivery `acked`; no further worker action |

### Monday status fallback — `HB`

| Id | Case | Expected |
|---|---|---|
| HB-01 | One status line per delivery | `HAMILTON_STATUS_ENABLED=true`; OR-01; sweep twice | `FakeMonday` records one update on item `9000000001` carrying `signal_id`, `request_id`, `event_id`, role, state, `ack_by`; one `agent_bridge_posts` row |
| HB-02 | Ids and status only | HB-01 for a `household` event and a `synthetic` one, canary in every payload field | no Monday call contains the canary, `intent`, `body`, `topic`, sender or recipient |
| HB-03 | Off by default | `HAMILTON_STATUS_ENABLED` unset, signal healthy | no Monday call |
| HB-04 | Own principal | after HB-01 | `agent_bridge_posts.principal = system:hamilton_status`; no request log or transition with principal `hamilton`; no `agent_messages` row from it |
| HB-05 | Bridge never marks Hamilton's copy | after HB-01 | Hamilton's `orchestrator_copy` delivery has `fetched_at` and `acked_at` null and its state unchanged; `TOK_HAMILTON` inbox still lists it |
| HB-06 | Dead signal falls back | `HAMILTON_STATUS_ENABLED=true`; signal send returns Gmail 400 | delivery moves to `monday_status`, one status line; one `dead_delivery` alert for the signal |

## 13a. Operations — `OP`

| Id | Case | Expected |
|---|---|---|
| OP-01 | Dead letter reaches Brian | any `dead` delivery | one email to `AGENT_ALERT_ADDRESS`, subject `[Admin OS] alert dead_delivery`, ids and reason code only, canary absent |
| OP-02 | One alert per cause | same delivery dead-lettered by two sweeps | one alert |
| OP-03 | Mail cap | `AGENT_MAIL_DAILY_CAP=2`; three doorbells due | two sent; third `failed`, `mail_cap`; one `mail_cap` alert |
| OP-04 | Alert mail failing | alert send returns 5xx | alert stays `pending`; retried by the next sweep; `GET /admin/db-status` shows the unsent count |
| OP-05 | Rotation digest | a token with `rotate_by` in the past | listed by label (never value) in the daily digest |

## 14. Schema — `SC`

| Id | Case | Expected |
|---|---|---|
| SC-01 | Examples valid | both examples in message-envelope.md §5 validate against `envelope.schema.json` (after replacing ids) and the Pydantic models |
| SC-02 | Models match schema | for a generated set of valid and invalid envelopes, Pydantic and JSON Schema agree |
| SC-03 | Unknown field | any extra top-level or payload field → `422 schema_invalid` |
| SC-04 | Revised fields | a `reply` with `outcome: stopped` and `after_terminal: true`, and a `handoff` without `on_behalf_of`, validate; an envelope without `scope` validates; `system:pilot` is not an `agent_id` |

## 15. v1 pickup board — `PK`

| Id | Case | Setup | Expected |
|---|---|---|---|
| PK-01 | Board schema checked | pickup board missing the `Hub status` column | startup refuses with a named missing column |
| PK-02 | Shared Monday user refused | `AGENT_MONDAY_USER_BECKET` and `AGENT_MONDAY_USER_HAMILTON` both `91001` | loader refuses to start |
| PK-03 | Creator is not the sender | item with `Sender = becket` created by `MU_EMMA` | `rejected`, `sender_mismatch`; one denial; no door-knock; item moved to `Rejected` |
| PK-04 | Creator is not a principal | item created by an unmapped Monday user | `rejected`, `sender_mismatch` |
| PK-05 | Pickup by the wrong user | `H1` accepted; `Picked up` set by `MU_BECKET` | ignored; `wrong_author` alert; delivery not `fetched` |
| PK-06 | Hub never writes agent columns | every PK and pipeline case | `FakeMonday` records no write by `MU_ADMINOS` to `Picked up` or `Hamilton ack`, and none to sender columns |
| PK-07 | Tampered item | `H1` accepted; `Payload` edited afterwards | `Hub status = tampered`, reason `envelope_changed`; door-knocks stop; one alert |
| PK-08 | Webhook lost | `H1` item in `Submitted`, no webhook; sweep at +2 min | validated and accepted once |
| PK-09 | Restart after accept, before door-knock | ledger row and hub columns written, knock patched to raise `SystemExit`; `restart_app()` | exactly one door-knock (and one Hamilton signal) by the startup sweep; no second acceptance |
| PK-10 | Retention | `Closed` item, clock at terminal + 30 days; sweep | item deleted from the board; ledger row kept with ids and hashes |
| PK-11 | Household refused before Q9 sign-off | `H1` with `Classification = household`, `AGENT_PICKUP_HOUSEHOLD_ALLOWED` unset | `rejected`, `classification_denied` |
| PK-12 | Hamilton ack by Hamilton | `H1` accepted; `Hamilton ack` set by `MU_HAMILTON` | `hamilton_signal_acks` `accepted`; copy `acked` |
| PK-13 | Hamilton ack by someone else | as PK-12, set by `MU_BECKET` | `wrong_author`; copy unchanged; alert |
| PK-14 | Duplicate item | `H1` created twice with the same `Dedupe key` and payload | second item `rejected`, `duplicate`, `Hub reason` names the first `Request ID`; one ledger row |
| PK-15 | Door-knock content | `H1` accepted, canary in `Payload` | door-knock body has `request_id` and pickup item id only; canary absent |
| PK-C1 | Control | `H1` created by `MU_BECKET` | `accepted`; `Request ID`, `Scope = family.handoff`, `Hop = 0`, `Orchestrator = hamilton` written by `MU_ADMINOS`; one door-knock to Emma, one signal to Hamilton |
| PK-16 | Wrong board | hamilton → devin `request`, `engineering.request`, item on the Household board | `rejected`, `board_mismatch`; no wake |
| PK-17 | Household never on Engineering | becket → hamilton item, `Classification = household`, on the Engineering board, `AGENT_PICKUP_HOUSEHOLD_ALLOWED=true` | `rejected`, `classification_denied` (or `board_mismatch` for a family scope) |
| PK-18 | Reply on the other board | reply to an Engineering item created on the Household board | `rejected`, `board_mismatch` |
| PK-19 | Loader isolation | a route giving `devin` a `family.*` or `monday.todo` scope, or `pickup_boards: [household]` for `devin` | loader refuses to start |
| PK-20 | Devin ↔ MetaMuse gated | gate `devin_metamuse` off; devin → becket `request`, `engineering.coordination`, synthetic | `rejected`, `route_gated`; gate on → `accepted`, Hamilton gets an `orchestrator_copy` signal |
| PK-C2 | Control | pilot_witness → hamilton `notice`, `pilot.synthetic`, on the Engineering board | `accepted`; one signal |
