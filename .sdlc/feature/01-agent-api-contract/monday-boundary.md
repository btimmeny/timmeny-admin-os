# Feature 01 — Monday.com Boundary

**Parent:** [architecture.md](./architecture.md) · **Existing decisions:** [ADR-0002](../../../docs/adr/ADR-0002-monday-identity-and-idempotency.md), [ADR-0005](../../../docs/adr/ADR-0005-duplicate-review-before-monday-writes.md), [ADR-0006](../../../docs/adr/ADR-0006-approval-gate-and-verified-writes.md), [ADR-0024](../../../docs/adr/ADR-0024-a-monday-scope-is-exact-or-it-does-not-look.md)

For the **To Do List board**, agents never call Monday through Admin OS directly: Monday reaches agents as `system:monday` notices, and agents reach the board by sending `system:monday` a request that Admin OS executes with its own token and its existing write protocol.

In **v1** the agents also act on Monday directly, as their own Monday users, on the two private **pickup boards** that carry the message envelope (Devin on Engineering only) ([pickup-v1-monday.md](./pickup-v1-monday.md)).

## 1. Boards

Two boards are in scope. The To Do List board (`TODO_BOARD_ID`) for `system:monday` requests: payloads say `board: "todo"` and the id is resolved server-side, so no message can point a write at another board. The two pickup boards (`AGENT_PICKUP_BOARD_ID_HOUSEHOLD`, `AGENT_PICKUP_BOARD_ID_ENGINEERING`, v1) for the envelope itself; Admin OS writes only its hub columns there. The Admin OS Feature Backlog board is engineering tooling and is not connected to the hub.

## 2. Inbound: native webhooks

**Registration.** Brian (or Verifier Bot on a synthetic test board) creates board webhooks on the To Do List board pointing at `https://<railway-host>/webhooks/monday/<MONDAY_WEBHOOK_PATH_TOKEN>` for item created, column value changed, item archived and item deleted. The same registration covers Hamilton's Admin OS status item (`HAMILTON_STATUS_MONDAY_ITEM_ID`) for new updates, if Monday offers an update event for it; otherwise the dispatcher sweep reads that item's updates (§5).

**Signature verification.** When Monday sends a signed JWT in the `Authorization` header for the webhook type in use, the handler verifies it with `MONDAY_SIGNING_SECRET` before anything else and records `bad_signature` (no re-read, no routing) on failure; Builder Bot confirms in T8 against Monday's current webhook documentation which webhook types are signed and registers the signed kind where one exists. Where Monday sends no signature, the unguessable path segment is the only thing distinguishing Monday from anyone else; it is a weak filter, not authentication, and the re-read in step 8 is what makes a forged body harmless. Registering an unsigned webhook at R4 needs Security Bot's sign-off.

**Handler `POST /webhooks/monday/{path_token}`:**

| Step | Behaviour |
|---|---|
| 1 | Path token compared in constant time; mismatch → `404`, nothing recorded |
| 1a | If Monday signs this webhook type: verify the JWT with `MONDAY_SIGNING_SECRET`; failure → receipt `bad_signature`, stop |
| 2 | Body is `{"challenge": "<value>"}` → respond `200` with the same JSON (Monday's registration handshake); nothing else |
| 3 | Body larger than 64 KB or not JSON → `200`, receipt `ignored` |
| 4 | Read only the board id and item id from the body (confirm the current field names against Monday's webhook documentation when building). Every other field is ignored |
| 5 | Board id is not `TODO_BOARD_ID` or a pickup board id (v2: and item is not `HAMILTON_STATUS_MONDAY_ITEM_ID`) → receipt `ignored` |
| 5a | Board is a pickup board → re-read the item, its creator and the changed column's author over GraphQL and hand it to the pickup intake ([pickup-v1-monday.md §2](./pickup-v1-monday.md#2-lifecycle-on-the-board)); changes Admin OS made itself are ignored; receipt `pickup_routed`; stop |
| 6 | SHA-256 of the body already in `monday_webhook_receipts` → receipt `duplicate` |
| 6a | v2 only: item is `HAMILTON_STATUS_MONDAY_ITEM_ID` → re-read its recent updates over GraphQL, record each `ACK` line ([hamilton-contract.md §4](./hamilton-contract.md#4-the-acknowledgment)), ignore Admin OS's own `[Admin OS status]` lines; receipt `ack_recorded`; stop (no notice) |
| 7 | Item was written by Admin OS within the last 10 minutes (an `external_mappings` row for it updated in that window) → receipt `self_caused`; prevents a hub → Monday → hub loop |
| 8 | Re-read the item over GraphQL with `MondayClient` (read-only class). Not found → `item_missing`, or `change: deleted` if a mapping exists |
| 9 | Hub writes a `notice` from `system:monday` to `hamilton`, `scope: monday.todo`, `payload.kind: monday.item_changed`, values from the re-read item only; receipt `routed` with its `request_id` |
| 10 | Respond `200` with `{}` in every case after step 1, so the response reveals nothing |

The webhook body never reaches an agent, a log line or a database column other than its hash.

## 3. Outbound: GraphQL writes

Hamilton (R09, gated) sends `system:monday` a `request` with `payload.kind` `monday.create_item` or `monday.update_item`. The `monday_graphql` adapter:

1. Resolves the board from `TODO_BOARD_ID`.
2. **Create:** runs the ADR-0005 duplicate check against the title. A non-empty report → no write, reply `outcome: needs_human`, `reason: duplicate_candidates` (the report itself is not put in the message). Empty report → ADR-0006 path: reserve the `admin_os_id` and a `pending` mapping, create with `MondayWriter`, read the item back, verify board, name and Admin OS ID, mark the mapping `verified`.
3. **Update:** the `item_id` must have a `verified` mapping created by Admin OS, else reply `outcome: failed`, `reason: unmapped_item`. Apply the change, read back, verify.
4. Writes the `reply` from `system:monday` to `hamilton`, `reply_ref` = the request, `payload.kind: monday.write_result`, `verified: true|false`. The request moves to `replied`.
5. On Monday 5xx or a network error, `RETRY`; the next attempt starts with the ADR-0002 recover step (look the `admin_os_id` up on the board) so it adopts instead of duplicating.

ADR-0006's classification-confidence gate is about evidence the classifier inferred. A Hamilton request is Brian's instruction relayed by an authenticated agent, so it is not put through that gate; the duplicate check and verify-by-read still apply. This is decision 7 in [architecture.md](./architecture.md#decisions) and needs Brian's acceptance (Q5).

## 4. What stays the same

- Existing Monday reads and writes (`adminos/adapters/monday.py`, review execution, the legacy todo routes) are unchanged.
- Becket's own Monday polling integration is outside Admin OS and is unchanged.
- `MONDAY_API_TOKEN` stays Admin OS's only Monday credential. In v1 its Monday user must be different from every agent's (Q9), because the pickup intake tells principals apart by Monday user.

## 5. Hamilton's Admin OS status item (v2, parked)

Not used in v1, where Hamilton acknowledges on the pickup item itself. In v2, one Monday item, `HAMILTON_STATUS_MONDAY_ITEM_ID`, is the channel for Hamilton's `ACK`s and, when enabled, for path B status lines ([hamilton-contract.md §5](./hamilton-contract.md#5-monday-status-fallback-and-bridge-identity-rules)).

- **Ids and status only, in both directions.** Admin OS's lines carry `signal_id`, nonce, `request_id`, `event_id`, delivery role, state and `ack_by`. Hamilton's lines carry `ACK`, `signal_id`, nonce and a timestamp. No message body, intent, title, topic, reason, sender or recipient ever goes on the item, whatever the `data_classification`.
- Admin OS writes there as `system:hamilton_status` (audited in `agent_bridge_posts`), never as `hamilton`, and reading the item never marks a Hamilton delivery `fetched` or `acked`; only an `accepted` `ACK` does.
- If no webhook covers updates on the item, the dispatcher sweep reads its updates newer than the last recorded `monday_update_id` on every run (every 5 minutes), which P0 measures in T4 − T3.
