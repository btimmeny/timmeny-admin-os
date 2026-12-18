# Feature 01 — Plan

**Feature:** [agent-api-contract.md](./agent-api-contract.md) · **Tasks:** [task.md](./task.md) · **Deploys on:** Railway

## 1. Approach

Build the hub inside the existing `timmeny-admin-os` FastAPI service, in small PRs that each keep the full suite green and leave the hub switched off (`AGENT_HUB_ENABLED=false`). No email is sent until rollout stage R3, and Hamilton's outbound routes stay gated until pilot P1 passes.

| Principle | Consequence |
|---|---|
| Deny by default from the first commit | The validation pipeline and the denial matrix land together (task T4), before any adapter can send anything |
| Off until switched on | `AGENT_HUB_ENABLED`, `AGENT_MAIL_ENABLED`, gate `pilot_hamilton_write` all default off; gate `pilot_denied_probe` is off for good |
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
    T5 --> T10["T10 Action schema + read-only tokens"]
    T6 --> T7["T7 doorbell email"]
    T6 --> T8["T8 Monday webhook + writes"]
    T7 --> T9["T9 docs + ADR-0031"]
    T8 --> T9
    T10 --> T9
```

One PR per task on `btimmeny/timmeny-admin-os`, each with its rows of the [denial test matrix](./denial-test-matrix.md). T7 and T8 can be built in parallel after T6; T10 can be built any time after T5.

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
| `MONDAY_WEBHOOK_PATH_TOKEN` | Before R4 | Brian |

Agent tokens are not Railway variables. Brian mints each with `scripts/mint_agent_token.py <agent_id>` (run through `railway run`) and pastes it once into that agent's secret storage; for Hamilton that is the Bearer API key of his GPT Action in GPT Builder, never his instructions or chat. The one exception is path B of [hamilton-contract.md §1](./hamilton-contract.md#1-connection-paths): if Brian turns on the bridge, its read-only `hamilton-bridge` token lives in `AGENT_TOKEN_HAMILTON` on the bridge service, alongside `HAMILTON_BRIDGE_ENABLED` and `HAMILTON_BRIDGE_MONDAY_ITEM_ID`.

## 4. Rollout

Each stage is entered only after the previous one is verified by Verifier Bot and approved by Brian.

| Stage | Switches | Who talks | Data | Exit check |
|---|---|---|---|---|
| R0 Built | all off | nobody | none | All tasks merged; full suite and migration round-trip green; Security Bot review done |
| R1 Hub on | `AGENT_HUB_ENABLED=true`, cron on | Verifier Bot with test tokens | synthetic | Denial smoke set (AU-01, AU-03, RO-01, RO-03, DU-01, HP-01, ST-01) against Railway returns the expected codes; test tokens revoked after |
| R2 Pilot P1 | gate still off; `AGENT_MAIL_ENABLED=false` | Hamilton → `system:pilot` and `system:pilot_denied` through his GPT Action | synthetic | [Pilot P1](./hamilton-contract.md#8-pilot-p1--unattended-railway-write-path), read-first: phase A proves one unattended `agentInbox`/`agentGetMessage` of a synthetic copy from a Becket → Emma handoff (R05); only then phase B's three write runs. Ends **Pass**, or **Attended-only** / **Bridge read-only** and Brian decides |
| R3 Doorbell on | `AGENT_MAIL_ENABLED=true` | Becket ↔ Emma | synthetic | One synthetic `handoff` becket → emma: doorbell arrives with `request_id` only, Emma fetches, acks and replies over HTTPS, Hamilton's copy is in his inbox (read with `agentInbox`) |
| R4 Hamilton writes | gate `pilot_hamilton_write: true` by a PR Brian merges; Monday webhook registered | all routes | synthetic, then household once Brian says so | A synthetic "tell Emma this" from Hamilton and from Becket each produce one event with Hamilton as orchestrator; a synthetic Monday create from Hamilton is verified |

Pilot P1 runs before the doorbell is switched on so that mail is off for the whole pilot. Moving to household data after R4 is Brian's decision alone.

## 5. Rollback

| Problem | Action | Effect |
|---|---|---|
| Any hub misbehaviour | `AGENT_HUB_ENABLED=false` | `/agent/v1` returns 503; nothing is lost; existing Admin OS unaffected |
| Doorbell problems | `AGENT_MAIL_ENABLED=false` | Messages wait; Becket/Emma can still poll |
| Hamilton misbehaving | Revoke his `hamilton-action` token, or set the gate back to `false` by PR | His sends refused; he still could read until the token is revoked |
| Bridge misbehaving (path B) | `HAMILTON_BRIDGE_ENABLED=false`, revoke the `hamilton-bridge` token | Monday updates stop; Hamilton's Action unaffected |
| Monday webhook noise | Delete the webhook on the board | Notices stop; outbound writes unaffected |
| Bad migration | Pre-deploy fails and Railway keeps the previous deploy; `alembic downgrade 0014` if needed (round-trip tested in CI) | Agent tables removed |

## 6. Risks

| Risk | Mitigation |
|---|---|
| Hamilton's unattended write path does not work | Gate stays off; family handoffs from Becket still work and Hamilton still sees them |
| ChatGPT forces click approval on Action writes in scheduled runs | Attended-only fallback: scheduled runs stay read-only and still receive every `orchestrator_copy`; Hamilton writes in attended turns ([hamilton-contract.md §7](./hamilton-contract.md#7-unattended-writes-and-the-attended-only-fallback)) |
| Scheduled Dot runs cannot call GPT Actions | Path B: read-only Railway bridge to Hamilton's Monday item, after Brian approves; writes stay attended ([hamilton-contract.md §1](./hamilton-contract.md#1-connection-paths)) |
| GPT Builder cannot store a Bearer API key for the Action | P1 does not start; transport goes back to the Architect; the token never moves into a prompt |
| Bridge copies message bodies into Monday | Synthetic only until Security Bot reviews and Brian approves household traffic; bridge skips anything else |
| P1 denial step reaches a real agent | It cannot: the probe targets `system:pilot_denied` (adapter `none`, gate permanently off) with mail off |
| Doorbell email lands in spam or is delayed | Becket and Emma poll the inbox every 15 minutes (Q3) |
| Gmail refresh token expires | OAuth client in production status; DB-04/DB-07 surface `gmail_auth` as `dead` deliveries visible in the event timeline |
| Agent loop | Hop limit 6, 24 messages per event, per-principal rate limit, no replies to acks |
| Monday webhook forgery | Path token plus re-read over GraphQL; a forged body can only cause a re-read |
