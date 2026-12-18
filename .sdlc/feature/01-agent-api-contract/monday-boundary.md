# Feature 01 — Monday.com Boundary

**Parent:** [architecture.md](./architecture.md) · **Existing decisions:** [ADR-0002](../../../docs/adr/ADR-0002-monday-identity-and-idempotency.md), [ADR-0005](../../../docs/adr/ADR-0005-duplicate-review-before-monday-writes.md), [ADR-0006](../../../docs/adr/ADR-0006-approval-gate-and-verified-writes.md), [ADR-0024](../../../docs/adr/ADR-0024-a-monday-scope-is-exact-or-it-does-not-look.md)

Agents never hold a Monday token and never call Monday through Admin OS directly. Monday reaches agents as `system:monday` notices; agents reach Monday by sending `system:monday` a request that Admin OS executes with its own token and its existing write protocol.

## 1. Boards

Only the To Do List board (`TODO_BOARD_ID`) is in scope; payloads say `board: "todo"` and the id is resolved server-side, so no message can point a write or a webhook at another board. The Admin OS Feature Backlog board is engineering tooling and is not connected to the hub.

## 2. Inbound: native webhooks

**Registration.** Brian (or Verifier Bot on a synthetic test board) creates board webhooks on the To Do List board pointing at `https://<railway-host>/webhooks/monday/<MONDAY_WEBHOOK_PATH_TOKEN>` for item created, column value changed, item archived and item deleted. Board webhooks created this way are not signed, so the unguessable path segment is the only thing distinguishing Monday from anyone else, and it is treated as a weak filter, not authentication.

**Handler `POST /webhooks/monday/{path_token}`:**

| Step | Behaviour |
|---|---|
| 1 | Path token compared in constant time; mismatch → `404`, nothing recorded |
| 2 | Body is `{"challenge": "<value>"}` → respond `200` with the same JSON (Monday's registration handshake); nothing else |
| 3 | Body larger than 64 KB or not JSON → `200`, receipt `ignored` |
| 4 | Read only the board id and item id from the body (confirm the current field names against Monday's webhook documentation when building). Every other field is ignored |
| 5 | Board id is not `TODO_BOARD_ID` → receipt `ignored` |
| 6 | SHA-256 of the body already in `monday_webhook_receipts` → receipt `duplicate` |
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
- `MONDAY_API_TOKEN` stays the only Monday credential.
