# Feature 01 — Plan

**Feature:** [agent-api-contract.md](./agent-api-contract.md) · **Tasks:** [task.md](./task.md) · **Deploys on:** Railway

## 1. Approach

Feature 01 ships in two versions ([pickup-v1-monday.md](./pickup-v1-monday.md)). **v1 is built now**: the Gmail door-knock wakes agents and a private Monday pickup board carries the envelope, with the hub on Railway validating every item. **v2 is parked**: the pickup moves to Postgres and the `/agent/v1` REST API ([PR #50](https://github.com/btimmeny/timmeny-admin-os/pull/50) stays open and unmerged until Brian un-parks v2). Both share the envelope, route table, pipeline checks, state machine and Becket's hardening rules, so v2 replaces only the pickup adapter.

v1 is built inside the existing `timmeny-admin-os` FastAPI service, in small PRs that keep the full suite green and leave the hub switched off (`AGENT_HUB_ENABLED=false`). No MetaMuse door-knock is sent until rollout stage R3, Hamilton's signal is first sent in R2 for pilot P0, and Hamilton's sending routes stay gated until pilot P1 passes on the board.

| Principle | Consequence |
|---|---|
| Deny by default from the first commit | The pipeline and the denial matrix land together (V1-T3), before anything can be door-knocked |
| Off until switched on | `AGENT_HUB_ENABLED`, `AGENT_MAIL_ENABLED`, `HAMILTON_SIGNAL_ENABLED`, gate `pilot_hamilton_write` all default off; gate `pilot_denied_probe` is off for good |
| Synthetic first | Every stage up to R4 uses synthetic items only; `household` items are refused until Q9 and Security Bot's board review |
| Nobody approves their own rollout | Builder Bot builds, Verifier Bot verifies, Security Bot reviews, Brian approves each stage |

## 2. Build sequence (v1)

```mermaid
flowchart LR
    V1["V1-T1 pickup board + identity map"] --> V3["V1-T3 shared core: routes, envelope, pipeline"]
    V2["V1-T2 ledger migration"] --> V3
    V3 --> V4["V1-T4 pickup intake + write-back"]
    V4 --> V5["V1-T5 door-knock, Hamilton signal, alerts"]
    V5 --> V6["V1-T6 sweep: redelivery, expiry, worker, retention"]
    V6 --> V7["V1-T7 crash recovery tests"]
    V7 --> V8["V1-T8 docs + ADR-0031"]
```

One PR per task on `btimmeny/timmeny-admin-os`, each with its rows of the [denial test matrix](./denial-test-matrix.md). Builder Bot may lift the route loader, envelope models and pipeline checks from PR #50 into V1-T3 (they are pickup-independent); the HTTP routes, tokens and `/agent/v1` dispatcher stay in PR #50 for v2. V1-T1–V1-T4 and V1-T7's restart case must be finished before R1; V1-T5 and V1-T6 before R2. Becket's hardening items block R3, not R0–R2.

**v2 (parked).** Tasks T1–T12 in [task.md](./task.md#v2--parked) describe the REST hub; nothing is built for them until Brian un-parks v2.

## 3. Railway deployment

The hub ships in the existing Railway service; deploys keep the current pipeline in `railway.json` (Nixpacks build, `sh scripts/migrate.sh` pre-deploy, `uvicorn main:app`, health check `GET /health`).

| Change on Railway | When | By |
|---|---|---|
| Migration `0015_agent_pickup` (v1 ledger) runs in pre-deploy | First deploy after V1-T2 merges | Railway, automatically |
| Both pickup boards created, private (`Agent Pickup: Household`, `Agent Pickup: Engineering`, columns per [pickup-v1-monday.md §1](./pickup-v1-monday.md#1-the-pickup-boards)); `AGENT_PICKUP_BOARD_ID_HOUSEHOLD`, `AGENT_PICKUP_BOARD_ID_ENGINEERING`, `AGENT_PICKUP_MONDAY_USER_ID` set; Devin and `pilot_witness` on Engineering only | Before R1 | Brian; Verifier Bot checks membership |
| A separate Monday user per agent (Becket, Emma, Hamilton, Devin, `pilot_witness`) added to its boards; `AGENT_MONDAY_USER_<AGENT>` set (Q9) | `pilot_witness` and Hamilton before R2; Becket and Emma before R3 | Brian |
| Webhooks (`create_item`, `change_column_value`) on both pickup boards registered to `POST /webhooks/monday/{path_token}` | Before R1 | Brian, with `MONDAY_WEBHOOK_PATH_TOKEN` |
| `DEVIN_API_KEY`, `DEVIN_WAKE_SESSION_ID`, then `DEVIN_WAKE_ENABLED=true` | R1 (engineering items only) | Brian |
| `AGENT_HUB_ENABLED=false` set explicitly | Before the T1 deploy | Brian |
| `AGENT_DISPATCH_KEY` set (32+ random bytes) | Before R1 | Brian |
| Cron service: `POST https://<railway-host>/agent/v1/dispatch` with `X-Dispatch-Key`, every 5 minutes (in v1 this one route is the sweep; no other `/agent/v1` route exists) | R1 | Brian, from the command in task V1-T6 |
| `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN`, `AGENT_MAIL_FROM=brian.timmeny@gmail.com` | Before R2 (Hamilton's signal) | Brian: a new OAuth client in production status, consented on **his own Gmail** with `gmail.send` only (separate from the `GMAIL_*` `gmail.modify` grant); Gmail filter `from:me subject:"[Admin OS] knock"` |
| `EMMA_MAIL_ADDRESS` | When Q1 is answered | Brian |
| `AGENT_ALERT_ADDRESS`, `AGENT_MAIL_DAILY_CAP` | Before R1 (alerts are on from R1) | Brian |
| `HAMILTON_SIGNAL_ADDRESS`, `HAMILTON_ACK_DEADLINE_MINUTES`, `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES`, then `HAMILTON_SIGNAL_ENABLED=true` | R2 (pilot P0) | Brian, after the Gmail filter |
| `AGENT_PICKUP_RETENTION_DAYS` | Default 30 (Q10) | Brian |
| `AGENT_REDELIVERY_MINUTES` | Default 30; change only by Brian | Brian |
| `MONDAY_SIGNING_SECRET` | Before R4, if Monday signs the webhook type used | Brian |
| Railway PostgreSQL daily backups (14-day retention) and one restore rehearsal | Before household data after R4 | Brian, verified by Verifier Bot |
| `MONDAY_WEBHOOK_PATH_TOKEN` | Before R1 (pickup intake) | Brian |

v1 has no agent bearer tokens: identity is each agent's own Monday user ([pickup-v1-monday.md §3](./pickup-v1-monday.md#3-identity-on-monday)). Monday credentials stay in each agent's own connector, never in instructions or chat; `pilot_witness`'s Monday user is held by Verifier Bot only. Per-agent bearer tokens (rotated every 90 days) arrive with v2.

## 4. Rollout

Each stage is entered only after the previous one is verified by Verifier Bot and approved by Brian.

| Stage | Switches | Who talks | Data | Exit check |
|---|---|---|---|---|
| R0 Built | all off | nobody | none | All tasks merged; full suite and migration round-trip green; Security Bot review done |
| R1 Hub on | `AGENT_HUB_ENABLED=true`, both boards' webhooks, cron and `DEVIN_WAKE_ENABLED` on | Verifier Bot as `pilot_witness` | synthetic | Denial smoke set on the board (PK-03 sender mismatch, RO-01, RO-03, DU-01, HP-01, ST-01, SD-02, OB-01) gives the expected `Hub status`/`Hub reason`; restart drill D1 passes; board isolation checked (Devin and `pilot_witness` cannot open the Household board; PK-16–PK-19) |
| R2 Pilots P0 and P1 | `HAMILTON_SIGNAL_ENABLED=true`; `AGENT_MAIL_ENABLED=false`; gate off | `pilot_witness` ↔ Hamilton on the board; one attended Becket → Emma item for a copy | synthetic | [Pilot P0](./hamilton-contract.md#7-pilot-p0--hamilton-signal-path-timed-end-to-end) (signal → Dot → `Hamilton ack`, chat closed, timed T0–T4; worker takeover; forged signal ignored), then [pilot P1](./hamilton-contract.md#8-pilot-p1--hamilton-write-path) (Hamilton creates items unattended; `pilot_witness` records the pickup). Brian records each outcome |
| R3 Door-knock on | `AGENT_MAIL_ENABLED=true`; Becket's and Emma's own Monday users on the boards (Q9); their standing authorization carries the knock guardrail ([outbound-adapters.md §4](./outbound-adapters.md#4-doorbell_email--becket-and-emma-metamuse-doorbell--pull), rule 0) | Becket ↔ Emma | synthetic | One synthetic Becket → Emma `handoff` item: door-knock carries ids only, Emma sets `Picked up`, creates `ack` and `reply` items; Hamilton's copy signalled and acknowledged; a picked-up-but-unacked item is re-knocked once; a hand-typed knock with an added instruction is ignored and reported by Becket; D2 evidence attached. Afterwards Brian may merge the PR opening gate `devin_metamuse` (R17–R20) |
| R4 Hamilton writes, then household | Gate `pilot_hamilton_write: true` by a PR Brian merges (after P1 Pass); then `household` allowed only after Security Bot reviews the board's membership and column permissions and Brian approves | all routes | synthetic, then household once Brian says so and the backup restore is rehearsed | A synthetic "tell Emma this" from Hamilton (`On behalf of = brian`) and from Becket each produce one event with Hamilton as orchestrator; a synthetic Monday To Do create from Hamilton is verified |

Pilots P0 and P1 run before the door-knock is switched on so that no MetaMuse agent receives mail during them; Hamilton's signal goes only to `HAMILTON_SIGNAL_ADDRESS`. Moving to household data after R4 is Brian's decision alone.

**Restart drills on Railway (synthetic, Verifier Bot):**

| Drill | Stage | Steps | Pass |
|---|---|---|---|
| D1 — restart after save, before door-knock | R1 | With `AGENT_MAIL_ENABLED=false`, create a synthetic `pilot_witness` → `hamilton` notice item (accepted, signal waiting with `HAMILTON_SIGNAL_ENABLED=false`); restart the Railway service; then set `HAMILTON_SIGNAL_ENABLED=true` with `HAMILTON_SIGNAL_ADDRESS` pointed at a Verifier-owned synthetic mailbox | The startup or next sweep sends exactly one signal for that `request_id`; no item lost, re-accepted or duplicated (PK-09 in production form) |
| D2 — worker restart after downstream action | R3 | No fault hook ships to Railway. CR-03 (Monday adapter stops after the write, before its reply), CR-04/CR-05 (orchestrator worker stops after its side effect) and CR-07 (recipient stops after acting) run in CI against real PostgreSQL; Verifier Bot attaches the passing run to the R3 evidence | One Monday item and one `monday.write_result` reply; one alert and one notice per worker action; one reply per recipient action |

## 5. Rollback

| Problem | Action | Effect |
|---|---|---|
| Any hub misbehaviour | `AGENT_HUB_ENABLED=false` | The pickup intake stops validating (items stay in `Submitted`, nothing is door-knocked); nothing is lost; existing Admin OS unaffected |
| Pickup board misuse or exposure | Remove the agents' Monday users from the board; `AGENT_HUB_ENABLED=false` | Nothing can be picked up or created; the ledger keeps ids and states |
| Doorbell problems | `AGENT_MAIL_ENABLED=false` | Messages wait; Becket/Emma can still poll |
| Devin wake problems | `DEVIN_WAKE_ENABLED=false` | Devin finds items on his scheduled board check |
| Hamilton signal problems | `HAMILTON_SIGNAL_ENABLED=false` | Signals wait; time-critical misses still go to the worker; Becket ↔ Emma unaffected |
| Orchestrator worker noisy | Raise `HAMILTON_ACK_DEADLINE_MINUTES` or `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES=0` | Fewer or no worker runs; alerts for dead letters continue |
| Monday webhook noise | Delete the webhook on the board | The sweep still picks up `Submitted` items every 5 minutes; To Do notices stop |
| Bad migration | Pre-deploy fails and Railway keeps the previous deploy; `alembic downgrade 0014` if needed (round-trip tested in CI) | Ledger tables removed; items stay on the board |

## 6. Risks

| Risk | Mitigation |
|---|---|
| Hamilton's Dot cannot create Monday items unattended | P1 ends **Attended-only** or **Fail**; gate stays off; Becket's handoffs still work and Hamilton is signalled for every step |
| Agents share one Monday user | The hub refuses to start with two principals on one Monday user; v1 stays synthetic until each has its own seat (Q9) |
| Hamilton's Dot does not wake on the signal with the chat closed, or is slower than the deadline | P0 measures it; the callable worker alerts Brian and tells the waiting sender for every time-critical miss ([hamilton-contract.md §6](./hamilton-contract.md#6-time-critical-orchestration-and-the-callable-worker-path-c)) |
| Hamilton's Dot cannot post the `ACK` to Monday | P0 ends **No-ack**; acknowledgments are not observable, so every time-critical delivery goes to the worker at `ack_by` |
| A forged signal | Carries no instruction; an `ACK` of it is `unknown_signal` and alerted |
| An agent takes an automated knock from Brian's address as Brian's instruction | Wake-only template that says so; rule 0 in every agent's standing authorization and Hamilton's rule 1; sender and `On behalf of` read only from the hub-accepted item; P0-10 and R3 test it |
| The `gmail.send` token can send mail as Brian | Scope checked at startup; recipient allow-list and fixed templates in code; token only in Railway; Security Bot review before R1; Brian revokes it from his Google account on suspicion |
| Household data reaches Devin | Devin is not a member of the Household board; the hub refuses `household` on Engineering and wrong-board items; the loader refuses household routes for Devin |
| Household bodies on the pickup board | Accepted for v1 by Brian's decision, limited to the private pickup board, refused until Q9 and Security Bot's board review, deleted after Q10's retention; never on the To Do board, in emails or in logs |
| Someone edits an accepted item | `Hub status = tampered`, door-knocks stop, Brian alerted; recipients act only on `accepted`/`delivered` items they re-read just before acting |
| A recipient fetches and never acks | The delivery stays in its inbox, is redelivered once, and expires into a dead-letter alert to Brian |
| Prompt injection through a payload | Recipients treat payloads as data and re-check their own authorization; `on_behalf_of: brian` only from Hamilton, read as hearsay |
| Restart between save and doorbell, or after a downstream action before the reply | Startup sweep sends the waiting doorbell; downstream actions reconcile instead of repeating (CR-01–CR-07, drills D1–D2) |
| P1 denial step reaches a real agent | It cannot: the probe targets `system:pilot_denied` (adapter `none`, gate permanently off) with mail off |
| Knock lands in spam, is delayed, or a webhook is lost | Knocks come from Brian's address, which the agents already accept; the sweep picks up stale `Submitted` items; Becket and Emma check the board every 15 minutes (Q3); mail cap and Gmail 429 handling |
| Gmail refresh token expires | OAuth client in production status; `gmail_auth` failures become `dead` deliveries and dead-letter alerts to Brian (the alert itself may fail on the same account, so unsent alerts are also counted on `GET /admin/db-status`) |
| Agent loop | Hop limit 6, 24 messages per event, per-principal rate limit, no replies to acks |
| Monday webhook forgery | Path token plus re-read over GraphQL; a forged body can only cause a re-read |
