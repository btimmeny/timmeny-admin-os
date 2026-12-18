"""Per-principal bearer tokens for /agent/v1.

Separate from require_api_key on purpose: TIMMENY_OS_API_KEY never
authenticates an agent route, and an agent token never authenticates the
API-key surfaces. Only the SHA-256 of a token is stored.
"""

import base64
import hashlib
import hmac
import secrets

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from adminos.api.security import extract_bearer_token
from adminos.db.models import AgentPrincipal, AgentToken
from adminos.domain.agent_clock import as_utc
from adminos.domain.agent_messages import Refusal
from adminos.logging import get_logger


TOKEN_BYTES = 32
LAST_USED_RESOLUTION = timedelta(minutes=1)
logger = get_logger(__name__)


@dataclass(frozen=True)
class Caller:
    agent_id: str
    label: str | None
    read_only: bool


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_token(agent_id: str) -> str:
    random_part = base64.urlsafe_b64encode(secrets.token_bytes(TOKEN_BYTES)).decode().rstrip("=")
    return f"aos_{agent_id}_{random_part}"


def store_token(
    session: Session,
    agent_id: str,
    token: str,
    label: str | None,
    now: datetime,
    read_only: bool = False,
) -> AgentToken:
    principal = session.get(AgentPrincipal, agent_id)
    if principal is None or principal.kind != "agent":
        raise ValueError(f"{agent_id} is not an agent principal; system principals have no tokens.")
    row = AgentToken(
        agent_id=agent_id, token_sha256=hash_token(token), label=label, read_only=read_only, created_at=now
    )
    session.add(row)
    session.flush()
    return row


def authenticate(session: Session, authorization: str | None, now: datetime) -> Caller:
    """Checks 2 to 4: a bearer is present, matches an unrevoked token, and its principal is enabled."""
    token = extract_bearer_token(authorization)
    if not token:
        raise Refusal(401, "missing_token", "an agent bearer token is required")

    digest = hash_token(token)
    row = session.scalar(
        select(AgentToken).where(AgentToken.token_sha256 == digest, AgentToken.revoked_at.is_(None))
    )
    if row is None or not hmac.compare_digest(row.token_sha256, digest):
        raise Refusal(401, "invalid_token", "the agent token is not valid")

    principal = session.get(AgentPrincipal, row.agent_id)
    if principal is None or not principal.enabled:
        raise Refusal(403, "principal_disabled", f"{row.agent_id} is disabled")

    if row.last_used_at is None or as_utc(row.last_used_at) <= now - LAST_USED_RESOLUTION:
        row.last_used_at = now
    logger.info("agent authenticated principal=%s token_label=%s", principal.agent_id, row.label)
    return Caller(agent_id=principal.agent_id, label=row.label, read_only=bool(row.read_only))
