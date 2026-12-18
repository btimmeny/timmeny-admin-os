"""Doorbell email for Becket and Emma: a fixed template carrying only the request_id.

Sent from a dedicated Gmail account (AGENT_MAIL_*, gmail.send scope only). It
never uses Brian's GMAIL_* credentials and never reads mail.
"""

import base64

from collections.abc import Callable
from email.message import EmailMessage
from typing import Protocol

import httpx

from adminos.adapters.outbound import AdapterResult, DeliveryJob, DeliveryOutcome
from adminos.config import (
    GmailCredentials,
    get_agent_mail_credentials,
    get_agent_mail_from,
    is_agent_mail_enabled,
)
from adminos.logging import get_logger


GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"
REQUEST_TIMEOUT_SECONDS = 20.0
SENDER_NAME = "Admin OS"
SUBJECT_TEMPLATE = "[Admin OS] request {request_id}"
BODY_TEMPLATE = (
    "Admin OS has a message for you.\n"
    "\n"
    "request_id: {request_id}\n"
    "\n"
    "Fetch it over HTTPS with your Admin OS token. "
    "This email contains no message content and needs no reply.\n"
)

logger = get_logger(__name__)


class DoorbellError(RuntimeError):
    error_code = "gmail_unavailable"
    retryable = True


class DoorbellRejected(DoorbellError):
    error_code = "gmail_rejected"
    retryable = False


class DoorbellAuthError(DoorbellError):
    error_code = "gmail_auth"
    retryable = False


class Mailer(Protocol):
    async def send(self, to: str, subject: str, body: str) -> None: ...


MailerFactory = Callable[[GmailCredentials, str], Mailer]


def render_doorbell(request_id: str) -> tuple[str, str]:
    return (
        SUBJECT_TEMPLATE.format(request_id=request_id),
        BODY_TEMPLATE.format(request_id=request_id),
    )


class DoorbellMailer:
    """Sends one plain-text email. Separate from the Brian-mailbox GmailClient on purpose."""

    def __init__(
        self,
        credentials: GmailCredentials,
        sender: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._credentials = credentials
        self._sender = sender
        self._transport = transport

    async def send(self, to: str, subject: str, body: str) -> None:
        async with httpx.AsyncClient(
            timeout=REQUEST_TIMEOUT_SECONDS, transport=self._transport
        ) as client:
            access_token = await self.refresh_access_token(client)
            message = EmailMessage()
            message["From"] = f"{SENDER_NAME} <{self._sender}>"
            message["To"] = to
            message["Subject"] = subject
            message.set_content(body)
            raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
            try:
                response = await client.post(
                    GMAIL_SEND_URL,
                    json={"raw": raw},
                    headers={"Authorization": f"Bearer {access_token}"},
                )
            except httpx.HTTPError as exc:
                raise DoorbellError("Could not contact Gmail.") from exc
        raise_for_status(response)

    async def refresh_access_token(self, client: httpx.AsyncClient) -> str:
        try:
            response = await client.post(
                GOOGLE_TOKEN_URL,
                data={
                    "client_id": self._credentials.client_id,
                    "client_secret": self._credentials.client_secret,
                    "refresh_token": self._credentials.refresh_token,
                    "grant_type": "refresh_token",
                },
            )
        except httpx.HTTPError as exc:
            raise DoorbellError("Could not contact Google.") from exc
        if response.status_code in {400, 401, 403}:
            raise DoorbellAuthError("Google rejected the doorbell refresh token.")
        raise_for_status(response)
        try:
            token = response.json().get("access_token")
        except (ValueError, AttributeError) as exc:
            raise DoorbellError("Google returned an invalid token response.") from exc
        if not isinstance(token, str) or not token:
            raise DoorbellAuthError("Google did not return an access token.")
        return token


def raise_for_status(response: httpx.Response) -> None:
    status = response.status_code
    if status < 400:
        return
    if status == 429 or status >= 500:
        raise DoorbellError(f"Gmail returned HTTP {status}.")
    if status in {401, 403}:
        raise DoorbellAuthError(f"Gmail returned HTTP {status}.")
    raise DoorbellRejected(f"Gmail returned HTTP {status}.")


def default_mailer_factory(credentials: GmailCredentials, sender: str) -> Mailer:
    return DoorbellMailer(credentials, sender)


class DoorbellEmailAdapter:
    name = "doorbell_email"

    def __init__(self, mailer_factory: MailerFactory = default_mailer_factory) -> None:
        self._mailer_factory = mailer_factory

    async def deliver(self, job: DeliveryJob) -> AdapterResult:
        credentials = get_agent_mail_credentials()
        sender = get_agent_mail_from()
        if not is_agent_mail_enabled() or credentials is None or sender is None:
            return AdapterResult(
                DeliveryOutcome.RETRY, error_code="mail_disabled", counts_as_attempt=False
            )
        if not job.address:
            return AdapterResult(DeliveryOutcome.FAILED, error_code="not_configured")

        subject, body = render_doorbell(job.request_id)
        try:
            await self._mailer_factory(credentials, sender).send(job.address, subject, body)
        except DoorbellError as exc:
            logger.warning(
                "doorbell send failed request_id=%s recipient=%s error_code=%s",
                job.request_id,
                job.agent_id,
                exc.error_code,
            )
            outcome = DeliveryOutcome.RETRY if exc.retryable else DeliveryOutcome.FAILED
            return AdapterResult(outcome, error_code=exc.error_code)
        return AdapterResult(DeliveryOutcome.NOTIFIED)
