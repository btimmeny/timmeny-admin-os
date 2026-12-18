# Feature 01 — Plan

**Feature:** [agent-api-contract.md](./agent-api-contract.md) · **Tasks:** [task.md](./task.md) · **Deploys on:** Railway

## 1. Approach

Build the hub inside the existing `timmeny-admin-os` FastAPI service, in small PRs that each keep the full suite green and leave the hub switched off (`AGENT_HUB_ENABLED=false`). No MetaMuse doorbell is sent until rollout stage R3, Hamilton's signal is first sent in R2 for pilot P0, and Hamilton's outbound routes stay gated until a write transport exists and pilot P1 passes on it.

| Principle | Consequence |
|---|---|
| Deny by default from the first commit | The validation pipeline and the denial matrix land together (task T4), before any adapter can send anything |
| Off until switched on | `AGENT_HUB_ENABLED`, `AGENT_MAIL_ENABLED`, `HAMILTON_SIGNAL_ENABLED`, `HAMILTON_STATUS_ENABLED`, gate `pilot_hamilton_write` all default off; gate `pilot_denied_probe` is off for good |
| Synthetic first | Every stage up to R4 uses synthetic records only |
| Nobody approves their own rollout | Builder Bot builds, Verifier Bot verifies, Security Bot reviews, Brian approves each stage |

## 2. Build sequence

```mermaid
flowchart LR
    T1["T1 schema + tokens"] --> T2["T2 routes loader"]
    T2 --> T3["T3 envelope models"]
    T3 --> T4["T4 submit + pipeline + orchestrator copy"]
    T4 --> T5["T5 inbox / fetch / events"]
    T5 --> T6["T6 adapters + dispatcher"]
    T6 --> T7["T7 doorbell email + alerts"]
    T6 --> T8["T8 Monday webhook + writes"]
    T7 --> T10["T10 Hamilton signal + ACK"]
    T8 --> T10
    T10 --> T11["T11 orchestrator worker + Monday status fallback"]
    T6 --> T12["T12 crash recovery + redelivery"]
    T11 --> T9["T9 docs + ADR-0031"]
    T12 --> T9
```

One PR per task on `btimmeny/timmeny-admin-os`, each with its rows of the [denial test matrix](./denial-test-matrix.md). T7 and T8 can be built in parallel after T6; T10 needs both (signals use the mailer, `ACK`s arrive through the Monday intake); T12 can be built any time after T6. T1–T8 and T12 must be finished before R1; T10 and T11 before R2. Becket's hardening items (redelivery, payload skepticism, server-derived fields, `on_behalf_of`, cancel/expiry races, dedupe retention, operations) block R3, not R0–R2.

## 3. Railway deployment

The hub ships in the existing Railway service; deploys keep the current pipeline in `railway.json` (Nixpacks build, `sh scripts/migrate.sh` pre-deploy, `uvicorn main:app`, health check `GET /health`).

| Change on Railway | When | By |
|---|---|---|
| Migration `0015_agent_hub` runs in pre-deploy | First deploy after T1 merges | Railway, automatically |
| `AGENT_HUB_ENABLED=false` set explicitly | Before the T1 deploy | Brian |
| `AGENT_DISPATCH_KEY` set (32+ random bytes) | Before R1 | Brian |
| Cron service: `POST https://<railway-host>/agent/v1/dispatch` with `X-Dispatch-Key`, every 5 minutes | R1 | Brian, from the command in task T6 |
| `AGENT_MAIL_CLIENT_ID`, `AGENT_MAIL_CLIENT_SECRET`, `AGENT_MAIL_REFRESH_TOKEN`, `AGENT_MAIL_FROM` | Before R3 | Brian, after creating the dedicated Gmail account and an OAuth client in production status with `gmail.send` only |
| `EMMA_MAIL_ADDRESS` | When Q1 is answered | Brian |
| `AGENT_ALERT_ADDRESS`, `AGENT_MAIL_DAILY_CAP` | Before R1 (alerts are on from R1) | Brian |
| `HAMILTON_SIGNAL_ADDRESS`, `HAMILTON_STATUS_MONDAY_ITEM_ID`, `HAMILTON_ACK_DEADLINE_MINUTES`, `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES`, then `HAMILTON_SIGNAL_ENABLED=true` | R2 (pilot P0) | Brian, after creating the status item and the Gmail filter |
| `AGENT_REDELIVERY_MINUTES` | Default 30; change only by Brian | Brian |
| `MONDAY_SIGNING_SECRET` | Before R4, if Monday signs the webhook type used | Brian |
| Railway PostgreSQL daily backups (14-day retention) and one restore rehearsal | Before household data after R4 | Brian, verified by Verifier Bot |
| `MONDAY_WEBHOOK_PATH_TOKEN` | Before R4 | Brian |

Agent tokens are not Railway variables. Brian mints each with `scripts/mint_agent_token.py <agent_id>` (run through `railway run`) and pastes it once into that agent's secret storage, never an agent's instructions or chat; tokens are rotated every 90 days. `pilot_witness`'s token is held by Verifier Bot only. Hamilton has no token in v1 ([hamilton-contract.md §1](./hamilton-contract.md#1-connection-paths)); no bridge or worker has one.

## 4. Rollout

Each stage is entered only after the previous one is verified by Verifier Bot and approved by Brian.

| Stage | Switches | Who talks | Data | Exit check |
|---|---|---|---|---|
| R0 Built | all off | nobody | none | All tasks merged; full suite and migration round-trip green; Security Bot review done |
| R1 Hub on | `AGENT_HUB_ENABLED=true`, cron on | Verifier Bot with test tokens | synthetic | Denial smoke set (AU-01, AU-03, RO-01, RO-03, DU-01, HP-01, ST-01, SD-02, OB-01) against Railway returns the expected codes; restart drill D1 (below) passes; test tokens revoked after |
| R2 Pilot P0 | `HAMILTON_SIGNAL_ENABLED=true`; `AGENT_MAIL_ENABLED=false`; gate off | `pilot_witness` (Verifier Bot) → Hamilton; one attended Becket → Emma handoff for a copy | synthetic | [Pilot P0](./hamilton-contract.md#7-pilot-p0--hamilton-signal-path-timed-end-to-end): `Railway → authenticated Gmail signal → Hamilton Dot → timestamped ACK` with Hamilton's chat closed, timed T0–T4; the worker takes over a missed time-critical `ACK`; a forged signal is ignored. Ends **Pass**, **Slow**, **No-ack** or **Fail** and Brian decides |
| R3 Doorbell on | `AGENT_MAIL_ENABLED=true`; Becket's hardening items built (redelivery, payload skepticism, server-derived fields, `on_behalf_of`, cancel/expiry races, dedupe retention, alerts) | Becket ↔ Emma | synthetic | One synthetic `handoff` becket → emma: doorbell arrives with `request_id` only, Emma fetches, acks and replies over HTTPS, Hamilton's copy is signalled and `ACK`ed; a fetched-but-unacked handoff is redelivered once; restart drill D2 passes |
| R4 Hamilton writes | Only after a Hamilton write transport exists (Q7) and [pilot P1](./hamilton-contract.md#8-pilot-p1--hamilton-write-path-deferred-until-a-write-transport-exists) passes with `pilot_witness` recording the fetch; gate `pilot_hamilton_write: true` by a PR Brian merges; Monday webhook registered (signed, or with Security Bot's sign-off) | all routes | synthetic, then household once Brian says so and the backup restore is rehearsed | A synthetic "tell Emma this" from Hamilton and from Becket each produce one event with Hamilton as orchestrator; a synthetic Monday create from Hamilton is verified |

Pilot P0 runs before the doorbell is switched on so that no MetaMuse agent receives mail during it; Hamilton's signal goes only to `HAMILTON_SIGNAL_ADDRESS`. P1 also runs with `AGENT_MAIL_ENABLED=false`. Moving to household data after R4 is Brian's decision alone.

**Restart drills on Railway (synthetic, Verifier Bot):**

| Drill | Stage | Steps | Pass |
|---|---|---|---|
| D1 — restart after save, before doorbell | R1 | With `AGENT_MAIL_ENABLED=false`, submit a synthetic becket → emma handoff with a test token (saved, doorbell waiting); restart the Railway service; then set `AGENT_MAIL_ENABLED=true` with `EMMA_MAIL_ADDRESS` pointed at a Verifier-owned synthetic mailbox | The startup or next sweep sends exactly one doorbell with that `request_id`; no message lost or duplicated (CR-01 in production form) |
| D2 — worker restart after downstream action | R3 | No fault hook ships to Railway. CR-03 (Monday adapter stops after the write, before its reply), CR-04/CR-05 (orchestrator worker stops after its side effect) and CR-07 (recipient stops after acting) run in CI against real PostgreSQL; Verifier Bot attaches the passing run to the R3 evidence | One Monday item and one `monday.write_result` reply; one alert and one notice per worker action; one reply per recipient action |

## 5. Rollback

| Problem | Action | Effect |
|---|---|---|
| Any hub misbehaviour | `AGENT_HUB_ENABLED=false` | `/agent/v1` returns 503; nothing is lost; existing Admin OS unaffected |
| Doorbell problems | `AGENT_MAIL_ENABLED=false` | Messages wait; Becket/Emma can still poll |
| Hamilton signal problems | `HAMILTON_SIGNAL_ENABLED=false` | Signals wait; time-critical misses still go to the worker; Becket ↔ Emma unaffected |
| Monday status fallback misbehaving | `HAMILTON_STATUS_ENABLED=false` | Status lines stop; signals unaffected |
| Orchestrator worker noisy | Raise `HAMILTON_ACK_DEADLINE_MINUTES` or `HAMILTON_TIME_CRITICAL_WINDOW_MINUTES=0` | Fewer or no worker runs; alerts for dead letters continue |
| Monday webhook noise | Delete the webhook on the board | Notices stop; outbound writes unaffected |
| Bad migration | Pre-deploy fails and Railway keeps the previous deploy; `alembic downgrade 0014` if needed (round-trip tested in CI) | Agent tables removed |

## 6. Risks

| Risk | Mitigation |
|---|---|
| Hamilton has no write transport | Gate stays off; family handoffs from Becket still work and Hamilton is signalled for every step; P1 waits for Q7 |
| Hamilton's Dot does not wake on the signal with the chat closed, or is slower than the deadline | P0 measures it; the callable worker alerts Brian and tells the waiting sender for every time-critical miss ([hamilton-contract.md §6](./hamilton-contract.md#6-time-critical-orchestration-and-the-callable-worker-path-c)) |
| Hamilton's Dot cannot post the `ACK` to Monday | P0 ends **No-ack**; acknowledgments are not observable, so every time-critical delivery goes to the worker at `ack_by` |
| A forged signal | Carries no instruction; an `ACK` of it is `unknown_signal` and alerted |
| Household bodies copied into Monday | Impossible by contract: status lines and `ACK`s carry ids and status only (HB-02); the bridge is its own principal and cannot mark Hamilton's copies seen (HB-05) |
| A recipient fetches and never acks | The delivery stays in its inbox, is redelivered once, and expires into a dead-letter alert to Brian |
| Prompt injection through a payload | Recipients treat payloads as data and re-check their own authorization; `on_behalf_of: brian` only from Hamilton, read as hearsay |
| Restart between save and doorbell, or after a downstream action before the reply | Startup sweep sends the waiting doorbell; downstream actions reconcile instead of repeating (CR-01–CR-07, drills D1–D2) |
| P1 denial step reaches a real agent | It cannot: the probe targets `system:pilot_denied` (adapter `none`, gate permanently off) with mail off |
| Doorbell email lands in spam or is delayed | Becket and Emma poll the inbox every 15 minutes (Q3); sender allow-listed; mail cap and Gmail 429 handling |
| Gmail refresh token expires | OAuth client in production status; `gmail_auth` failures become `dead` deliveries and dead-letter alerts to Brian (the alert itself may fail on the same account, so unsent alerts are also counted on `GET /admin/db-status`) |
| Agent loop | Hop limit 6, 24 messages per event, per-principal rate limit, no replies to acks |
| Monday webhook forgery | Path token plus re-read over GraphQL; a forged body can only cause a re-read |
