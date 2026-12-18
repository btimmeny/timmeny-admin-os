"""Time and identifiers for the agent hub, in one place so tests can freeze them."""

import secrets
import time

from datetime import UTC, datetime


CROCKFORD_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
ULID_LENGTH = 26


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """SQLite returns naive datetimes; everything the hub stores is UTC."""
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def new_ulid() -> str:
    timestamp_ms = int(time.time() * 1000) & ((1 << 48) - 1)
    value = (timestamp_ms << 80) | secrets.randbits(80)
    characters = []
    for _ in range(ULID_LENGTH):
        characters.append(CROCKFORD_ALPHABET[value & 0x1F])
        value >>= 5
    return "".join(reversed(characters))


def new_request_id() -> str:
    return f"req_{new_ulid()}"


def new_event_id() -> str:
    return f"evt_{new_ulid()}"
