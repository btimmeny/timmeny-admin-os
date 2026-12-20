"""the agent hub: principals, tokens, events, messages, deliveries and their audit

Revision ID: 0015_agent_hub
Revises: 0014_guided_review
Create Date: 2026-12-18
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB


revision: str = "0015_agent_hub"
down_revision: str | None = "0014_guided_review"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


JSON_TYPE = sa.JSON().with_variant(JSONB, "postgresql")


def timestamp(name: str, nullable: bool = True) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def created(name: str) -> sa.Column:
    return sa.Column(
        name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def upgrade() -> None:
    """Seven new tables for /agent/v1. Nothing existing is touched.

    The hub stays unreachable until AGENT_HUB_ENABLED is set, so applying this
    migration changes no live behaviour.
    """
    op.create_table(
        "agent_principals",
        sa.Column("agent_id", sa.String(length=64), primary_key=True),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("display_name", sa.String(length=255), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        created("created_at"),
    )
    op.create_table(
        "agent_tokens",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "agent_id",
            sa.String(length=64),
            sa.ForeignKey("agent_principals.agent_id"),
            nullable=False,
        ),
        sa.Column("token_sha256", sa.String(length=64), nullable=False, unique=True),
        sa.Column("label", sa.String(length=255), nullable=True),
        sa.Column("read_only", sa.Boolean(), nullable=False, server_default=sa.false()),
        created("created_at"),
        timestamp("last_used_at"),
        timestamp("revoked_at"),
    )
    op.create_table(
        "agent_events",
        sa.Column("event_id", sa.String(length=32), primary_key=True),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("orchestrator_agent_id", sa.String(length=64), nullable=True),
        sa.Column("opened_by", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("message_count", sa.Integer(), nullable=False),
        created("opened_at"),
        timestamp("closed_at"),
    )
    op.create_table(
        "agent_messages",
        sa.Column("request_id", sa.String(length=32), primary_key=True),
        sa.Column(
            "event_id", sa.String(length=32), sa.ForeignKey("agent_events.event_id"), nullable=False
        ),
        sa.Column(
            "reply_ref",
            sa.String(length=32),
            sa.ForeignKey("agent_messages.request_id"),
            nullable=True,
        ),
        sa.Column("sender", sa.String(length=64), nullable=False),
        sa.Column("recipient", sa.String(length=64), nullable=False),
        sa.Column("message_type", sa.String(length=16), nullable=False),
        sa.Column("scope", sa.String(length=64), nullable=False),
        sa.Column("data_classification", sa.String(length=16), nullable=False),
        sa.Column("payload", JSON_TYPE, nullable=False),
        sa.Column("payload_sha256", sa.String(length=64), nullable=False),
        sa.Column("dedupe_key", sa.String(length=128), nullable=False),
        sa.Column("hop_count", sa.Integer(), nullable=False),
        timestamp("deadline"),
        timestamp("expires_at", nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        created("created_at"),
        created("updated_at"),
        timestamp("payload_redacted_at"),
        sa.UniqueConstraint("sender", "dedupe_key", name="uq_agent_messages_sender_dedupe"),
    )
    op.create_index(
        "ix_agent_messages_recipient_state", "agent_messages", ["recipient", "state"]
    )
    op.create_index(
        "ix_agent_messages_event_created", "agent_messages", ["event_id", "created_at"]
    )
    op.create_index(
        "ix_agent_messages_state_expires", "agent_messages", ["state", "expires_at"]
    )
    op.create_index(
        "ix_agent_messages_sender_created", "agent_messages", ["sender", "created_at"]
    )
    op.create_table(
        "agent_deliveries",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column(
            "request_id",
            sa.String(length=32),
            sa.ForeignKey("agent_messages.request_id"),
            nullable=False,
        ),
        sa.Column("agent_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("adapter", sa.String(length=32), nullable=False),
        sa.Column("state", sa.String(length=16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        timestamp("next_attempt_at"),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        timestamp("notified_at"),
        timestamp("fetched_at"),
        timestamp("pickup_due_at"),
        timestamp("pickup_missed_at"),
        created("created_at"),
        created("updated_at"),
        sa.UniqueConstraint(
            "request_id", "agent_id", "role", name="uq_agent_deliveries_request_agent_role"
        ),
    )
    op.create_index("ix_agent_deliveries_due", "agent_deliveries", ["state", "next_attempt_at"])
    op.create_index(
        "ix_agent_deliveries_agent_state", "agent_deliveries", ["agent_id", "state"]
    )
    op.create_table(
        "agent_message_transitions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "request_id",
            sa.String(length=32),
            sa.ForeignKey("agent_messages.request_id"),
            nullable=False,
        ),
        sa.Column("from_state", sa.String(length=16), nullable=True),
        sa.Column("to_state", sa.String(length=16), nullable=False),
        sa.Column("actor", sa.String(length=64), nullable=False),
        sa.Column("cause_request_id", sa.String(length=32), nullable=True),
        sa.Column("reason", sa.String(length=255), nullable=True),
        created("at"),
    )
    op.create_index(
        "ix_agent_transitions_request", "agent_message_transitions", ["request_id"]
    )
    op.create_table(
        "agent_denials",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("principal", sa.String(length=64), nullable=True),
        sa.Column("claimed_sender", sa.String(length=64), nullable=True),
        sa.Column("recipient", sa.String(length=64), nullable=True),
        sa.Column("message_type", sa.String(length=16), nullable=True),
        sa.Column("reason_code", sa.String(length=64), nullable=False),
        sa.Column("http_status", sa.Integer(), nullable=False),
        sa.Column("dedupe_key", sa.String(length=128), nullable=True),
        sa.Column("reply_ref", sa.String(length=64), nullable=True),
        created("at"),
    )
    op.create_index("ix_agent_denials_at", "agent_denials", ["at"])
    op.create_table(
        "monday_webhook_receipts",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        created("received_at"),
        sa.Column("board_id", sa.String(length=32), nullable=True),
        sa.Column("item_id", sa.String(length=32), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=True),
        sa.Column("body_sha256", sa.String(length=64), nullable=False, unique=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("request_id", sa.String(length=64), nullable=True),
    )
    op.create_index(
        "ix_monday_webhook_receipts_item", "monday_webhook_receipts", ["item_id", "received_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_monday_webhook_receipts_item", table_name="monday_webhook_receipts")
    op.drop_table("monday_webhook_receipts")
    op.drop_index("ix_agent_denials_at", table_name="agent_denials")
    op.drop_table("agent_denials")
    op.drop_index("ix_agent_transitions_request", table_name="agent_message_transitions")
    op.drop_table("agent_message_transitions")
    op.drop_index("ix_agent_deliveries_agent_state", table_name="agent_deliveries")
    op.drop_index("ix_agent_deliveries_due", table_name="agent_deliveries")
    op.drop_table("agent_deliveries")
    op.drop_index("ix_agent_messages_sender_created", table_name="agent_messages")
    op.drop_index("ix_agent_messages_state_expires", table_name="agent_messages")
    op.drop_index("ix_agent_messages_event_created", table_name="agent_messages")
    op.drop_index("ix_agent_messages_recipient_state", table_name="agent_messages")
    op.drop_table("agent_messages")
    op.drop_table("agent_events")
    op.drop_table("agent_tokens")
    op.drop_table("agent_principals")
