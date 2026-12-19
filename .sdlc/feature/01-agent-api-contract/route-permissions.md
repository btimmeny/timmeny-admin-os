# Feature 01 — Route-Permission Table

**Configuration:** [agent-routes.yaml](./agent-routes.yaml), shipped as `config/agent-routes.yaml` · **Enforced by:** pipeline checks 7–13 in [architecture.md §4](./architecture.md#4-validation-pipeline)

## 1. Rules

1. **Deny by default.** A message is allowed only when one route row matches its sender, recipient and `message_type`, the row lists its derived `scope`, the scope allows its `data_classification`, and the row's gate (if any) is on. Everything else is refused and recorded in `agent_denials`.
2. **Identity comes from the authenticated account.** v1: the Monday user who created the pickup item (and who changed `Picked up` or `Hamilton ack`), mapped to one principal by `monday_user_env`; the loader refuses to start if two principals map to the same Monday user. v2: the bearer token's principal. A `sender` field that differs is refused before routing (`sender_mismatch`). No bridge, worker or test harness ever acts as another principal.
3. **The hub derives the security fields.** `scope` is derived from the event (for any message that joins one) or from the route, `message_type` and payload kind ([architecture.md §4](./architecture.md#4-validation-pipeline), check 10). `data_classification` is inherited from the event after its first message (check 12). `hop_count` is computed. A caller value that disagrees is refused (`scope_mismatch`, `classification_mismatch`, `hop_count_mismatch`), never used.
4. **Scope is a boundary, not a label.** Household data never leaves `family.*` and `monday.todo`. `engineering.request` does not accept `household`, so household content can never route to Devin. `pilot.synthetic` accepts only `synthetic`, and every `synthetic` message must carry the literal `SYNTHETIC`.
5. **Replies follow the parent.** A `reply`, `ack` or `cancel` keeps its parent's scope, classification and event, and its recipient is fixed by the parent (check 19). A route row is still required in the reply's direction.
6. **Hamilton orchestrates every `family.*` event.** Set by the hub from the scope; not a field any sender can set or omit.
7. **Only Hamilton may speak for Brian.** `payload.on_behalf_of: brian` is refused from every sender but `hamilton` (`on_behalf_of_denied`), recorded with transition reason `asserted_on_behalf_of:brian`, and means "Hamilton says Brian said" to the recipient.
8. **The file is the only source.** Routes are not editable through any API. A change is a PR to `config/agent-routes.yaml` that Brian approves; the loader refuses to start on unknown principals, scopes, classifications, message types, adapters or gates, or on duplicate route ids.
9. **The denial probe can never deliver.** Gate `pilot_denied_probe` is permanently `false`: the loader refuses to start if it is set to anything else. `system:pilot_denied` has adapter `none`, and the loader refuses to start if any route other than R12 names it, if R12 loses that gate, or if the principal is given an adapter.
10. **Bridges are not Hamilton.** `system:hamilton_status` has adapter `none` and no routes; the loader refuses to start if a route names it. `system:orchestrator_worker` has adapter `none` and may only send `notice` on R14–R16.

## 2. Principals

| `agent_id` | Kind | Outbound adapter | v1 identity (Monday user) | v2 identity | Escalates to |
|---|---|---|---|---|---|
| `hamilton` | agent | `gmail_signal` → `HAMILTON_SIGNAL_ADDRESS` | `AGENT_MONDAY_USER_HAMILTON` | no token until a transport exists (Q7) | Brian |
| `becket` | agent | `doorbell_email` → `becket@muse.ai` | `AGENT_MONDAY_USER_BECKET` | token | Brian |
| `emma` | agent | `doorbell_email` → `EMMA_MAIL_ADDRESS` | `AGENT_MONDAY_USER_EMMA` | token | **Sherry** |
| `devin` | agent | `pull` | `AGENT_MONDAY_USER_DEVIN` (optional; Devin's routes wait until set) | token | Brian |
| `pilot_witness` | agent (synthetic) | `pull` | `AGENT_MONDAY_USER_PILOT_WITNESS`, held by Verifier Bot only | token held by Verifier Bot only | Brian |
| `system:monday` | system | `monday_graphql` | hub writes as it (Admin OS's Monday user) | hub writes as it | — |
| `system:orchestrator_worker` | system | `none` | hub writes as it | hub writes as it | — |
| `system:hamilton_status` | system | `none` (v2 status lines, not messages) | not used | hub | — |
| `system:pilot_denied` | system | `none` (no outbound adapter) | never | never | — |

## 3. Scopes

| Scope | Orchestrator | Allowed classifications | Purpose |
|---|---|---|---|
| `family.coordination` | `hamilton` | `household`, `synthetic` | Questions and updates among the family agents |
| `family.handoff` | `hamilton` | `household`, `synthetic` | "Tell Emma this": Brian's instruction relayed to another agent |
| `engineering.request` | — | `engineering`, `synthetic` | Hamilton asking Devin for engineering work |
| `monday.todo` | — | `household`, `synthetic` | Hamilton's create/update requests for the To Do List board; Monday change notices |
| `pilot.synthetic` | — | `synthetic` | Pilots P0 and P1, including the denial probe |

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
| R11 | hamilton → pilot_witness | request, notice, cancel | pilot.synthetic | — | — |
| R12 | hamilton → system:pilot_denied | notice | pilot.synthetic | `pilot_denied_probe` (permanently off) | — |
| R13 | pilot_witness → hamilton | notice, ack, reply | pilot.synthetic | — | — |
| R14 | system:orchestrator_worker → becket | notice | family.coordination, family.handoff | — | **always** |
| R15 | system:orchestrator_worker → emma | notice | family.coordination, family.handoff | — | **always** |
| R16 | system:orchestrator_worker → pilot_witness | notice | pilot.synthetic | — | — |

Hamilton has no token in v1, so R01, R03, R07, R09, R11 and R12 cannot be exercised until a write transport exists (Q7); the rows and gates are kept so the transport needs no route change. Every delivery to Hamilton (R02, R04, R08, R10, R13, and every orchestrator copy) is signalled to him from day one.

## 5. Explicitly denied

These have no route row. They are listed so tests pin them down and so a future change to allow one is a visible decision.

| From → To | Why denied |
|---|---|
| becket → devin, emma → devin | Engineering requests come through Hamilton; MetaMuse agents carry household context |
| devin → becket, devin → emma | Devin has no family role |
| devin → hamilton `request` | Devin answers engineering requests; it does not task Hamilton |
| becket → system:monday, emma → system:monday | Becket already reaches Monday through its own polling integration; adding a second write path needs its own design |
| any → pilot_witness except hamilton (R11) and the worker (R16); pilot_witness → anyone but hamilton | The witness exists only for the pilots |
| any → system:pilot_denied | R12 exists only so P1 can observe `route_gated`; its gate is permanently off, so every message to this principal is refused |
| any → system:hamilton_status, system:hamilton_status → any | A bridge is not a messaging participant |
| system:orchestrator_worker → hamilton, devin, system:monday; any type but `notice` | The worker only tells the waiting sender; it never acts for Hamilton |
| any agent → itself | No self-messages |
| any message from a principal that is disabled | `principal_disabled` |
| `on_behalf_of` from anyone but hamilton | `on_behalf_of_denied` |

## 6. How the "tell Emma this" cases route

| Brian says | Message | Route | Who gets a delivery |
|---|---|---|---|
| To Becket: "don't forget to tell Emma this" | becket → emma `handoff`, `family.handoff` (derived), `origin: becket_chat`, no `on_behalf_of` | R05 | Emma (primary, doorbell), Hamilton (orchestrator copy, signal) |
| Emma answers | emma → becket `reply` | R06 | Becket (primary), Hamilton (copy, signal) |
| Hamilton misses a time-critical copy's `ACK` | system:orchestrator_worker → becket `notice` `orchestrator_unavailable` | R14 | Becket (primary), Hamilton (copy, signal); alert to Brian |
| To Hamilton: "don't forget to tell Emma this" | No hub path in v1; Hamilton tells Brian to use Becket. Once his write transport passes P1: hamilton → emma `handoff`, `origin: hamilton_chat`, `on_behalf_of: brian` | R03 (gated) | Emma (primary) |
| Hamilton stops a stale Becket handoff (after P1) | hamilton → emma `cancel`, `reply_ref` = Becket's request | R03 (cancel by orchestrator) | Emma (primary); parent → `cancelled`; Emma follows [architecture.md §5.2](./architecture.md#52-cancel-and-expiry-races) |
