import os

from dataclasses import dataclass


DATABASE_URL_VARIABLE = "DATABASE_URL"
MONDAY_API_TOKEN_VARIABLE = "MONDAY_API_TOKEN"
TODO_BOARD_ID_VARIABLE = "TODO_BOARD_ID"
MONDAY_WEBHOOK_PATH_TOKEN_VARIABLE = "MONDAY_WEBHOOK_PATH_TOKEN"
CONFIG_BOARD_ID_VARIABLE = "MONDAY_ADMIN_OS_CONFIG_BOARD_ID"
TODO_GROUP_ID_VARIABLE = "TODO_GROUP_ID"
GMAIL_CLIENT_ID_VARIABLE = "GMAIL_CLIENT_ID"
GMAIL_CLIENT_SECRET_VARIABLE = "GMAIL_CLIENT_SECRET"
GMAIL_REFRESH_TOKEN_VARIABLE = "GMAIL_REFRESH_TOKEN"
GMAIL_WRITE_ENABLED_VARIABLE = "GMAIL_WRITE_ENABLED"
CAPABILITIES_PATH_VARIABLE = "CAPABILITIES_PATH"
PLAYBOOK_PATH_VARIABLE = "ASSISTANT_PLAYBOOK_PATH"
REVIEW_PLAYBOOK_PATH_VARIABLE = "REVIEW_PLAYBOOK_PATH"
AGENT_HUB_ENABLED_VARIABLE = "AGENT_HUB_ENABLED"
AGENT_ROUTES_PATH_VARIABLE = "AGENT_ROUTES_PATH"
AGENT_DISPATCH_KEY_VARIABLE = "AGENT_DISPATCH_KEY"
AGENT_MAIL_ENABLED_VARIABLE = "AGENT_MAIL_ENABLED"
AGENT_MAIL_CLIENT_ID_VARIABLE = "AGENT_MAIL_CLIENT_ID"
AGENT_MAIL_CLIENT_SECRET_VARIABLE = "AGENT_MAIL_CLIENT_SECRET"
AGENT_MAIL_REFRESH_TOKEN_VARIABLE = "AGENT_MAIL_REFRESH_TOKEN"
AGENT_MAIL_FROM_VARIABLE = "AGENT_MAIL_FROM"
AGENT_PICKUP_WINDOW_MINUTES_VARIABLE = "AGENT_PICKUP_WINDOW_MINUTES"
AGENT_PAYLOAD_RETENTION_DAYS_VARIABLE = "AGENT_PAYLOAD_RETENTION_DAYS"
DEFAULT_AGENT_PICKUP_WINDOW_MINUTES = 120
DEFAULT_AGENT_PAYLOAD_RETENTION_DAYS = 90
TRUE_VALUES = {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class GmailCredentials:
    client_id: str
    client_secret: str
    refresh_token: str


def get_optional_setting(name: str) -> str | None:
    value = os.getenv(name)
    if not value:
        return None
    return value.strip() or None


def get_database_url() -> str | None:
    return get_optional_setting(DATABASE_URL_VARIABLE)


def get_monday_token() -> str | None:
    return get_optional_setting(MONDAY_API_TOKEN_VARIABLE)


def get_monday_webhook_path_token() -> str | None:
    """The unguessable path segment Monday's board webhooks post to."""
    return get_optional_setting(MONDAY_WEBHOOK_PATH_TOKEN_VARIABLE)


def get_todo_board_id() -> str | None:
    """The To Do List board, the only Monday board in the slice's scope."""
    return get_optional_setting(TODO_BOARD_ID_VARIABLE)


def get_todo_group_id() -> str | None:
    return get_optional_setting(TODO_GROUP_ID_VARIABLE)


def get_config_board_id() -> str | None:
    """The Monday board Brian writes the processes and email rules on.

    Unset means unconfigured, and unconfigured is said rather than guessed:
    reading the wrong board would answer with somebody's configuration.
    """
    return get_optional_setting(CONFIG_BOARD_ID_VARIABLE)


def get_gmail_credentials() -> GmailCredentials | None:
    """Return the Gmail OAuth credentials, or None if any part is missing.

    Partial configuration is treated as unconfigured rather than as an error so
    that a half-populated environment cannot silently authenticate as something
    unexpected.
    """
    client_id = get_optional_setting(GMAIL_CLIENT_ID_VARIABLE)
    client_secret = get_optional_setting(GMAIL_CLIENT_SECRET_VARIABLE)
    refresh_token = get_optional_setting(GMAIL_REFRESH_TOKEN_VARIABLE)
    if not (client_id and client_secret and refresh_token):
        return None
    return GmailCredentials(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
    )


def get_capabilities_path() -> str | None:
    """An override for the capability configuration file, mainly for tests."""
    return get_optional_setting(CAPABILITIES_PATH_VARIABLE)


def get_playbook_path() -> str | None:
    """An override for the playbook a fresh database is seeded from."""
    return get_optional_setting(PLAYBOOK_PATH_VARIABLE)


def get_review_playbook_path() -> str | None:
    """An override for the review playbook a fresh database is seeded from."""
    return get_optional_setting(REVIEW_PLAYBOOK_PATH_VARIABLE)


def is_gmail_write_enabled() -> bool:
    """Gmail writes stay off unless explicitly enabled; see ADR-0003."""
    value = get_optional_setting(GMAIL_WRITE_ENABLED_VARIABLE)
    if value is None:
        return False
    return value.casefold() in TRUE_VALUES


def read_flag(name: str) -> bool:
    value = get_optional_setting(name)
    if value is None:
        return False
    return value.casefold() in TRUE_VALUES


def read_positive_int(name: str, default: int) -> int:
    value = get_optional_setting(name)
    if value is None:
        return default
    try:
        parsed = int(value)
    except ValueError:
        return default
    return parsed if parsed > 0 else default


def is_agent_hub_enabled() -> bool:
    """The agent hub at /agent/v1 stays off unless explicitly enabled."""
    return read_flag(AGENT_HUB_ENABLED_VARIABLE)


def get_agent_routes_path() -> str | None:
    """An override for config/agent-routes.yaml, mainly for tests."""
    return get_optional_setting(AGENT_ROUTES_PATH_VARIABLE)


def get_agent_dispatch_key() -> str | None:
    return get_optional_setting(AGENT_DISPATCH_KEY_VARIABLE)


def is_agent_mail_enabled() -> bool:
    """Doorbell email stays off unless explicitly enabled."""
    return read_flag(AGENT_MAIL_ENABLED_VARIABLE)


def get_agent_mail_credentials() -> GmailCredentials | None:
    """The dedicated doorbell account's OAuth credentials, never Brian's GMAIL_* ones."""
    client_id = get_optional_setting(AGENT_MAIL_CLIENT_ID_VARIABLE)
    client_secret = get_optional_setting(AGENT_MAIL_CLIENT_SECRET_VARIABLE)
    refresh_token = get_optional_setting(AGENT_MAIL_REFRESH_TOKEN_VARIABLE)
    if not (client_id and client_secret and refresh_token):
        return None
    return GmailCredentials(
        client_id=client_id,
        client_secret=client_secret,
        refresh_token=refresh_token,
    )


def get_agent_mail_from() -> str | None:
    return get_optional_setting(AGENT_MAIL_FROM_VARIABLE)


def get_agent_pickup_window_minutes() -> int:
    """How long a recipient has to fetch a message before the hub flags a missed pickup."""
    return read_positive_int(
        AGENT_PICKUP_WINDOW_MINUTES_VARIABLE, DEFAULT_AGENT_PICKUP_WINDOW_MINUTES
    )


def get_agent_payload_retention_days() -> int:
    """Days after an event closes before its message payloads are redacted."""
    return read_positive_int(
        AGENT_PAYLOAD_RETENTION_DAYS_VARIABLE, DEFAULT_AGENT_PAYLOAD_RETENTION_DAYS
    )


def normalize_database_url(database_url: str) -> str:
    """Return a URL that resolves to the psycopg 3 driver.

    Railway publishes `postgresql://` and some providers still publish the
    legacy `postgres://`. Both resolve to psycopg 2 under SQLAlchemy, which is
    not installed.
    """
    remainder = strip_prefix(database_url, "postgres://")
    if remainder is None:
        remainder = strip_prefix(database_url, "postgresql://")
    if remainder is None:
        return database_url
    return f"postgresql+psycopg://{remainder}"


def strip_prefix(value: str, prefix: str) -> str | None:
    if not value.startswith(prefix):
        return None
    return value[len(prefix) :]


def redact_database_url(database_url: str) -> str:
    """Return the URL with any password removed, safe to log."""
    scheme, separator, remainder = database_url.partition("://")
    if not separator:
        return database_url

    credentials, at_sign, host = remainder.rpartition("@")
    if not at_sign:
        return database_url

    user, colon, _password = credentials.partition(":")
    if not colon:
        return database_url

    return f"{scheme}://{user}:***@{host}"
