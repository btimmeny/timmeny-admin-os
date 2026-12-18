"""The submitted agent message envelope, mirroring envelope.schema.json.

Validation is strict: unknown fields anywhere are rejected, so a sender cannot
smuggle server fields such as `orchestrator` or `state` into a submission.
"""

import hashlib
import json

from typing import Annotated, Any, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    ValidationError,
    model_validator,
)


AgentId = Literal[
    "hamilton", "becket", "emma", "devin", "system:monday", "system:pilot", "system:pilot_denied"
]
MessageType = Literal["request", "handoff", "reply", "ack", "notice", "cancel"]
Scope = Literal[
    "family.coordination",
    "family.handoff",
    "engineering.request",
    "monday.todo",
    "pilot.synthetic",
]
Classification = Literal["household", "engineering", "synthetic"]

Text200 = Annotated[str, StringConstraints(min_length=1, max_length=200)]
Text4000 = Annotated[str, StringConstraints(min_length=1, max_length=4000)]
Reason500 = Annotated[str, StringConstraints(min_length=1, max_length=500)]
DateText = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d{2}-\d{2}$")]
ItemId = Annotated[str, StringConstraints(pattern=r"^[0-9]{1,20}$")]
EventId = Annotated[str, StringConstraints(pattern=r"^evt_[0-9A-Z]{26}$")]
RequestId = Annotated[str, StringConstraints(pattern=r"^req_[0-9A-Z]{26}$")]
def require_text(value: Any) -> Any:
    if not isinstance(value, str):
        raise ValueError("must be an RFC 3339 date-time string")
    return value


Timestamp = Annotated[AwareDatetime, BeforeValidator(require_text)]
DedupeKey = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{8,128}$")]

REPLY_REF_TYPES = frozenset({"reply", "ack", "cancel"})
KINDS_BY_MESSAGE_TYPE: dict[str, frozenset[str]] = {
    "request": frozenset({"request", "monday.create_item", "monday.update_item"}),
    "handoff": frozenset({"handoff"}),
    "reply": frozenset({"reply", "monday.write_result"}),
    "ack": frozenset({"ack"}),
    "notice": frozenset({"notice", "monday.item_changed"}),
    "cancel": frozenset({"cancel"}),
}
MONDAY_WRITE_KINDS = frozenset({"monday.create_item", "monday.update_item"})
MONDAY_SYSTEM_KINDS = frozenset({"monday.write_result", "monday.item_changed"})
MONDAY_RECIPIENT = "system:monday"
MONDAY_SCOPE = "monday.todo"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def reject_nulls(cls, data: Any) -> Any:
        """JSON Schema has no nullable fields: an optional field is omitted, never null."""
        if isinstance(data, dict):
            for name, value in data.items():
                if value is None:
                    raise ValueError(f"{name} must be omitted rather than null")
        return data


class RequestPayload(Strict):
    kind: Literal["request"]
    intent: Text200
    body: Text4000
    response_required: StrictBool = True


class HandoffPayload(Strict):
    kind: Literal["handoff"]
    intent: Text200
    body: Text4000
    on_behalf_of: Literal["brian"]
    origin: Literal["hamilton_chat", "becket_chat", "emma_chat"]
    due_by: DateText | None = None
    response_required: StrictBool = True


class ReplyPayload(Strict):
    kind: Literal["reply"]
    outcome: Literal["done", "declined", "partial", "needs_human"]
    body: Text4000


class AckPayload(Strict):
    kind: Literal["ack"]
    status: Literal["received", "accepted", "rejected"]
    reason: Reason500 | None = None

    @model_validator(mode="after")
    def rejected_needs_reason(self) -> "AckPayload":
        if self.status == "rejected" and self.reason is None:
            raise ValueError("a rejected ack needs a reason")
        return self


class NoticePayload(Strict):
    kind: Literal["notice"]
    topic: Annotated[str, StringConstraints(min_length=1, max_length=100)]
    body: Text4000


class CancelPayload(Strict):
    kind: Literal["cancel"]
    reason: Reason500


class MondayCreateItemPayload(Strict):
    kind: Literal["monday.create_item"]
    board: Literal["todo"]
    title: Annotated[str, StringConstraints(min_length=1, max_length=255)]
    status: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    due_date: DateText | None = None


class MondayUpdateItemPayload(Strict):
    kind: Literal["monday.update_item"]
    board: Literal["todo"]
    item_id: ItemId
    status: Annotated[str, StringConstraints(min_length=1, max_length=64)] | None = None
    due_date: DateText | None = None

    @model_validator(mode="after")
    def changes_something(self) -> "MondayUpdateItemPayload":
        if self.status is None and self.due_date is None:
            raise ValueError("an update needs a status or a due_date")
        return self


class MondayWriteResultPayload(Strict):
    kind: Literal["monday.write_result"]
    outcome: Literal["done", "failed", "needs_human"]
    item_id: ItemId | None = None
    verified: StrictBool
    reason: Annotated[str, StringConstraints(max_length=500)] | None = None


class MondayItemChangedPayload(Strict):
    kind: Literal["monday.item_changed"]
    board: Literal["todo"]
    item_id: ItemId
    change: Literal["created", "status_changed", "archived", "deleted"]
    title: Annotated[str, StringConstraints(max_length=255)]
    status: Annotated[str, StringConstraints(max_length=64)] | None = None


Payload = Annotated[
    RequestPayload
    | HandoffPayload
    | ReplyPayload
    | AckPayload
    | NoticePayload
    | CancelPayload
    | MondayCreateItemPayload
    | MondayUpdateItemPayload
    | MondayWriteResultPayload
    | MondayItemChangedPayload,
    Field(discriminator="kind"),
]


class Envelope(Strict):
    envelope_version: Literal["1.0"]
    sender: AgentId
    recipient: AgentId
    message_type: MessageType
    event_id: EventId | None = None
    reply_ref: RequestId | None = None
    scope: Scope
    data_classification: Classification
    payload: Payload
    deadline: Timestamp | None = None
    expires_at: Timestamp
    dedupe_key: DedupeKey
    hop_count: Annotated[StrictInt, Field(ge=0, le=6)] | None = None

    @model_validator(mode="after")
    def check_shape(self) -> "Envelope":
        if self.message_type in REPLY_REF_TYPES and self.reply_ref is None:
            raise ValueError(f"{self.message_type} needs a reply_ref")
        if self.message_type not in REPLY_REF_TYPES and self.reply_ref is not None:
            raise ValueError(f"{self.message_type} must not carry a reply_ref")
        if self.payload.kind not in KINDS_BY_MESSAGE_TYPE[self.message_type]:
            raise ValueError(f"payload kind {self.payload.kind} does not fit {self.message_type}")
        if self.payload.kind in MONDAY_WRITE_KINDS and (
            self.recipient != MONDAY_RECIPIENT or self.scope != MONDAY_SCOPE
        ):
            raise ValueError("Monday writes go to system:monday in monday.todo")
        return self

    def payload_document(self) -> dict[str, Any]:
        return self.payload.model_dump(mode="json", exclude_none=True)


class EnvelopeInvalid(ValueError):
    """The body is not a valid envelope. The message never names payload values."""


def parse_envelope(body: bytes) -> Envelope:
    try:
        envelope = Envelope.model_validate_json(body)
    except ValidationError as exc:
        locations = sorted({".".join(str(part) for part in error["loc"]) for error in exc.errors()})
        detail = ", ".join(location for location in locations if location) or "envelope"
        raise EnvelopeInvalid(f"envelope failed validation at: {detail}") from None
    if envelope.payload.kind in MONDAY_SYSTEM_KINDS and envelope.sender != MONDAY_RECIPIENT:
        raise EnvelopeInvalid(f"only system:monday may send {envelope.payload.kind}")
    return envelope


def canonical_sha256(document: Any) -> str:
    encoded = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()
