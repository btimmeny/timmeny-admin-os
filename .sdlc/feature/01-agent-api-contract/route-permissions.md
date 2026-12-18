# Feature 01 — Route-Permission Table

**Configuration:** [agent-routes.yaml](./agent-routes.yaml), shipped as `config/agent-routes.yaml` · **Enforced by:** pipeline checks 7–12 in [architecture.md §4](./architecture.md#4-validation-pipeline)

## 1. Rules

1. **Deny by default.** A message is allowed only when one route row matches its sender, recipient and `message_type`, the row lists its `scope`, the scope lists its `data_classification`, and the row's gate (if any) is on. Everything else is refused and recorded in `agent_denials`.
2. **Identity comes from the token.** The route is checked against the token's principal; a `sender` field that differs is refused before routing (`sender_mismatch`). This holds for every caller of `POST /agent/v1/messages`, including Hamilton's GPT Action (`agentPostMessage`). A read-only token (Hamilton's bridge) is refused before routing (`token_read_only`).
3. **Scope is a boundary, not a label.** Household data never leaves `family.*` and `monday.todo`. `engineering.request` does not accept `household`, so household content can never route to Devin.
4. **Replies follow the parent.** A `reply`, `ack` or `cancel` keeps its parent's scope and event, and its recipient is fixed by the parent (check 18). A route row is still required in the reply's direction.
5. **Hamilton orchestrates every `family.*` event.** Set by the hub from the scope; not a field any sender can set or omit.
6. **The file is the only source.** Routes are not editable through any API. A change is a PR to `config/agent-routes.yaml` that Brian approves; the loader refuses to start on unknown principals, scopes, classifications, message types or gates, or on duplicate route ids.
7. **The denial probe can never deliver.** Gate `pilot_denied_probe` is permanently `false`: the loader refuses to start if it is set to anything else. `system:pilot_denied` has adapter `none`, and the loader refuses to start if any route other than R12 names it, if R12 loses that gate, or if the principal is given an adapter.

## 2. Principals

| `agent_id` | Kind | Outbound adapter | Can authenticate |
|---|---|---|---|
| `hamilton` | agent | `pull` | yes |
| `becket` | agent | `doorbell_email` → `becket@muse.ai` | yes |
| `emma` | agent | `doorbell_email` → `EMMA_MAIL_ADDRESS` | yes |
| `devin` | agent | `pull` | yes |
| `system:monday` | system | `monday_graphql` | no — hub writes as it |
| `system:pilot` | system | `sink` | no |
| `system:pilot_denied` | system | `none` (no outbound adapter) | no |

## 3. Scopes

| Scope | Orchestrator | Allowed classifications | Purpose |
|---|---|---|---|
| `family.coordination` | `hamilton` | `household`, `synthetic` | Questions and updates among the family agents |
| `family.handoff` | `hamilton` | `household`, `synthetic` | "Tell Emma this": Brian's instruction relayed to another agent |
| `engineering.request` | — | `engineering`, `synthetic` | Hamilton asking Devin for engineering work |
| `monday.todo` | — | `household`, `synthetic` | Hamilton's create/update requests for the To Do List board; Monday change notices |
| `pilot.synthetic` | — | `synthetic` | Pilot P1 only, including its denial probe |

## 4. Routes

| Id | From → To | Message types | Scopes | Gate | Hamilton copy |
|---|---|---|---|---|---|
| R01 | hamilton → becket | request, handoff, reply, ack, notice, cancel | family.coordination, family.handoff | `pilot_hamilton_write` | n/a (Hamilton is sender) |
| R02 | becket → hamilton | request, handoff, reply, ack, notice, cancel | family.coordination, family.handoff | — | n/a (Hamilton is recipient) |
| R03 | hamilton → emma | request, handoff, reply, ack, notice, cancel | family.coordination, family.handoff | `pilot_hamilton_write` | n/a |
| R04 | emma → hamilton | request, handoff, reply, ack, notice, cancel | family.coordination, family.handoff | — | n/a |
| R05 | becket → emma | request, handoff, reply, ack, notice, cancel | family.coordination, family.handoff | — | **always** |
| R06 | emma → becket | request, handoff, reply, ack, notice, cancel | family.coordination, family.handoff | — | **always** |
| R07 | hamilton → devin | request, reply, ack, notice, cancel | engineering.request | `pilot_hamilton_write` | — |
| R08 | devin → hamilton | reply, ack, notice | engineering.request | — | — |
| R09 | hamilton → system:monday | request | monday.todo | `pilot_hamilton_write` | — |
| R10 | system:monday → hamilton | notice, reply | monday.todo | — | — |
| R11 | hamilton → system:pilot | notice | pilot.synthetic | — | — |
| R12 | hamilton → system:pilot_denied | notice | pilot.synthetic | `pilot_denied_probe` (permanently off) | — |

Hamilton's reads (inbox, fetch, event timeline) are never gated, so he receives every family message and every copy from day one, even while his own writes are gated.

## 5. Explicitly denied

These have no route row. They are listed so tests pin them down and so a future change to allow one is a visible decision.

| From → To | Why denied |
|---|---|
| becket → devin, emma → devin | Engineering requests come through Hamilton; MetaMuse agents carry household context |
| devin → becket, devin → emma | Devin has no family role |
| devin → hamilton `request` | Devin answers engineering requests; it does not task Hamilton |
| becket → system:monday, emma → system:monday | Becket already reaches Monday through its own polling integration; adding a second write path needs its own design |
| any → system:pilot except hamilton `notice` | The pilot sink exists only for P1 |
| any → system:pilot_denied | R12 exists only so P1 can observe `route_gated`; its gate is permanently off, so every message to this principal is refused |
| any agent → itself | No self-messages |
| any message from a principal that is disabled | `principal_disabled` |
| any message submitted with a read-only token | `token_read_only` |

## 6. How the "tell Emma this" cases route

| Brian says | Message | Route | Who gets a delivery |
|---|---|---|---|
| To Becket: "don't forget to tell Emma this" | becket → emma `handoff`, `family.handoff`, `origin: becket_chat` | R05 | Emma (primary, doorbell), Hamilton (orchestrator copy, pull) |
| Emma answers | emma → becket `reply` | R06 | Becket (primary), Hamilton (copy) |
| To Hamilton: "don't forget to tell Emma this" | hamilton → emma `handoff`, `origin: hamilton_chat` | R03 (gated until P1) | Emma (primary) |
| Emma answers | emma → hamilton `reply` | R04 | Hamilton (primary) |
| Hamilton follows up in Becket's event | hamilton → emma `notice` with `event_id` | R03 | Emma (primary) |
| Hamilton stops a stale Becket handoff | hamilton → emma `cancel`, `reply_ref` = Becket's request | R03 (cancel by orchestrator) | Emma (primary); parent → `cancelled` |
