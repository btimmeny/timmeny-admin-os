# Feature 01 — Canonical Message Envelope

**Version:** `1.0` · **Schema:** [envelope.schema.json](./envelope.schema.json) · **Pipeline:** [architecture.md §4](./architecture.md#4-validation-pipeline)

Every message between agents is one envelope. Agents submit it with `POST /agent/v1/messages`; the hub adds server fields and returns the stored envelope from `GET /agent/v1/messages/{request_id}`.

## 1. Submitted fields

| Field | Type | Required | Rules |
|---|---|---|---|
| `envelope_version` | string | yes | `"1.0"` |
| `sender` | `agent_id` | yes | Must equal the principal of the bearer token, else `403 sender_mismatch` |
| `recipient` | `agent_id` | yes | A known principal other than the sender; route must allow it |
| `message_type` | enum | yes | `request`, `handoff`, `reply`, `ack`, `notice`, `cancel` |
| `event_id` | string `evt_…` | no | Omit to open a new event (`request`, `handoff`, `notice`). For `reply`/`ack`/`cancel` it may be omitted and is taken from the parent; if given, it must match |
| `reply_ref` | string `req_…` | for `reply`, `ack`, `cancel` | The `request_id` being answered or cancelled. Forbidden on `request`, `handoff`, `notice` |
| `scope` | enum | yes | `family.coordination`, `family.handoff`, `engineering.request`, `monday.todo`, `pilot.synthetic`. Must be allowed by the route. Replies use the parent's scope |
| `data_classification` | enum | yes | `household`, `engineering`, `synthetic`. Must be allowed by the scope |
| `payload` | object | yes | Typed by `kind` (§3); `kind` must be valid for `message_type` |
| `deadline` | RFC 3339 UTC | no | When the sender wants an answer; must be ≤ `expires_at` |
| `expires_at` | RFC 3339 UTC | yes | Hard stop; > now and ≤ now + 7 days at submission |
| `dedupe_key` | string | yes | 8–128 chars `[A-Za-z0-9._:-]`, unique per sender. Same key + same payload = replay (`200`, original receipt). Same key + different payload = `409 dedupe_conflict` |
| `hop_count` | integer | no | Computed by the hub. If sent, it must equal the computed value |

`agent_id` values: `hamilton`, `becket`, `emma`, `devin`, `system:monday`, `system:pilot`, `system:pilot_denied`. System principals never authenticate; only the hub writes as them.

## 2. Server fields

| Field | Meaning |
|---|---|
| `request_id` | `req_` + ULID, assigned on acceptance. The only identifier that ever appears in a doorbell email |
| `event_id` | `evt_` + ULID, assigned when a message opens an event |
| `hop_count` | `0` for a message with no `reply_ref`; parent's `hop_count + 1` otherwise. Maximum **6** |
| `orchestrator` | `hamilton` for `family.*` scopes; `null` otherwise |
| `state` | `accepted`, `delivered`, `acknowledged`, `replied`, `rejected`, `cancelled`, `expired` |
| `created_at`, `updated_at` | Server clock, UTC |
| `overdue` | `true` once `deadline` has passed and the message is not terminal |
| `delivery_role` | In inbox and fetch responses: `primary` or `orchestrator_copy` |

## 3. Typed payloads

| `message_type` | Allowed `payload.kind` | Fields (all strings unless noted) |
|---|---|---|
| `request` | `request` | `intent` (1–200), `body` (1–4000), `response_required` (bool, default `true`) |
| `request` | `monday.create_item` | `board` (`"todo"`), `title` (1–255), `status` (≤64, optional), `due_date` (`YYYY-MM-DD`, optional) — recipient must be `system:monday` |
| `request` | `monday.update_item` | `board` (`"todo"`), `item_id` (digits), at least one of `status`, `due_date` — recipient must be `system:monday` |
| `handoff` | `handoff` | `intent` (1–200), `body` (1–4000), `on_behalf_of` (`"brian"`), `origin` (`hamilton_chat`, `becket_chat`, `emma_chat`), `due_by` (`YYYY-MM-DD`, optional), `response_required` (bool, default `true`) |
| `reply` | `reply` | `outcome` (`done`, `declined`, `partial`, `needs_human`), `body` (1–4000) |
| `reply` | `monday.write_result` | `outcome` (`done`, `failed`, `needs_human`), `item_id` (optional), `verified` (bool), `reason` (≤500, optional) — sender is `system:monday` |
| `ack` | `ack` | `status` (`received`, `accepted`, `rejected`), `reason` (≤500, required when `rejected`) |
| `notice` | `notice` | `topic` (1–100), `body` (1–4000) |
| `notice` | `monday.item_changed` | `board`, `item_id`, `change` (`created`, `status_changed`, `archived`, `deleted`), `title`, `status` (optional) — sender is `system:monday`, values from the re-read item |
| `cancel` | `cancel` | `reason` (1–500) |

Unknown fields anywhere are rejected (`additionalProperties: false`), so a typo cannot silently drop data.

## 4. Non-replyable messages

Only `request` and `handoff` can be the `reply_ref` of a `reply` or `ack`. A `reply_ref` pointing at an `ack`, `notice`, `reply` or `cancel` is `422 reply_to_non_replyable`. Orchestrator copies are deliveries, not messages, so Hamilton answers a copy only by sending a new message into the event (for example a `notice` to Emma or a `cancel` of the copied `request_id`).

## 5. Examples (synthetic)

A handoff from Becket to Emma, the "tell Emma this" case:

```json
{
  "envelope_version": "1.0",
  "sender": "becket",
  "recipient": "emma",
  "message_type": "handoff",
  "scope": "family.handoff",
  "data_classification": "synthetic",
  "payload": {
    "kind": "handoff",
    "intent": "Tell Emma the SYNTHETIC-0001 form is due Friday",
    "body": "SYNTHETIC record. Brian asked Becket to tell Emma that form SYNTHETIC-0001 is due Friday.",
    "on_behalf_of": "brian",
    "origin": "becket_chat",
    "due_by": "2026-12-25",
    "response_required": true
  },
  "deadline": "2026-12-20T17:00:00Z",
  "expires_at": "2026-12-22T17:00:00Z",
  "dedupe_key": "becket:handoff:synthetic-0001"
}
```

Emma's reply:

```json
{
  "envelope_version": "1.0",
  "sender": "emma",
  "recipient": "becket",
  "message_type": "reply",
  "event_id": "evt_01JFSYNTH00000000000000001",
  "reply_ref": "req_01JFSYNTH00000000000000001",
  "scope": "family.handoff",
  "data_classification": "synthetic",
  "payload": {"kind": "reply", "outcome": "done", "body": "SYNTHETIC: noted for Friday."},
  "expires_at": "2026-12-22T17:00:00Z",
  "dedupe_key": "emma:reply:req_01JFSYNTH00000000000000001"
}
```

## 6. Reason codes

| HTTP | Code | Meaning |
|---|---|---|
| 401 | `missing_token` | No bearer |
| 401 | `invalid_token` | Bearer unknown, revoked or altered |
| 403 | `principal_disabled` | Principal switched off |
| 403 | `sender_mismatch` | Body `sender` is not the token's principal |
| 403 | `route_denied` | No route for sender → recipient and message type |
| 403 | `scope_denied` | Route does not allow the scope |
| 403 | `classification_denied` | Scope does not allow the data classification |
| 403 | `route_gated` | Route exists but its gate is off |
| 403 | `not_party_to_parent` | Caller may not reply to, ack or cancel the parent |
| 404 | `reply_ref_not_found` | Parent unknown or not visible to the caller |
| 404 | `not_found` | Message or event unknown or not visible to the caller |
| 409 | `dedupe_conflict` | `dedupe_key` reused with a different payload |
| 409 | `invalid_state_transition` | Parent's state does not allow this child |
| 409 | `event_closed` | Event no longer open |
| 410 | `parent_expired`, `expired` | Past `expires_at` |
| 422 | `schema_invalid` | Envelope or payload does not match the schema |
| 422 | `expired_on_arrival`, `expiry_too_far`, `deadline_after_expiry` | Time fields invalid |
| 422 | `reply_ref_required`, `reply_ref_forbidden`, `reply_to_non_replyable`, `recipient_mismatch`, `event_mismatch` | Threading invalid |
| 422 | `hop_limit_exceeded`, `hop_count_mismatch` | Loop guard |
| 429 | `rate_limited`, `event_message_cap` | Volume guard |
| 503 | `hub_disabled` | Hub off or database not configured |

Clients retry only `429`, `503` and network failures, always with the same `dedupe_key`. Every other code is final.

On `POST /agent/v1/mcp` the same codes apply: `401`, and `503 hub_disabled`, answer the HTTP request itself; every other code comes back in the tool result as `isError: true` with `structuredContent` `{"error": {...}, "http_status": <code>}` ([architecture.md §3.1](./architecture.md#31-agent-mcp-endpoint-post-agentv1mcp)).
