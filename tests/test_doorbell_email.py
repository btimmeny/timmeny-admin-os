"""The doorbell mailer: its credentials, its template, and how Gmail errors map. Synthetic only."""

import asyncio
import base64
import email

from datetime import UTC, datetime
from urllib.parse import parse_qs

import httpx
import pytest

from adminos.adapters.outbound import DeliveryJob, DeliveryOutcome
from adminos.adapters.outbound.doorbell_email import (
    GMAIL_SEND_URL,
    GOOGLE_TOKEN_URL,
    DoorbellEmailAdapter,
    DoorbellMailer,
    render_doorbell,
)
from adminos.config import GmailCredentials


REQUEST_ID = "req_01JFSYNTH00000000000000001"
AGENT_MAIL = {
    "AGENT_MAIL_ENABLED": "true",
    "AGENT_MAIL_CLIENT_ID": "synthetic-agent-client",
    "AGENT_MAIL_CLIENT_SECRET": "synthetic-agent-secret",
    "AGENT_MAIL_REFRESH_TOKEN": "synthetic-agent-refresh",
    "AGENT_MAIL_FROM": "adminos@synthetic.example",
}
BRIAN_MAIL = {
    "GMAIL_CLIENT_ID": "brian-client",
    "GMAIL_CLIENT_SECRET": "brian-secret",
    "GMAIL_REFRESH_TOKEN": "brian-refresh",
}


def job(address: str | None = "becket@muse.ai") -> DeliveryJob:
    return DeliveryJob(
        delivery_id="synthetic-delivery",
        request_id=REQUEST_ID,
        agent_id="becket",
        role="primary",
        adapter="doorbell_email",
        message_type="handoff",
        expires_at=datetime(2026, 12, 20, tzinfo=UTC),
        address=address,
    )


class RecordingGmail:
    def __init__(self, send_status: int = 200, token_status: int = 200) -> None:
        self.send_status = send_status
        self.token_status = token_status
        self.token_requests: list[dict[str, list[str]]] = []
        self.sent: list[email.message.Message] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if str(request.url) == GOOGLE_TOKEN_URL:
            self.token_requests.append(parse_qs(request.content.decode()))
            return httpx.Response(self.token_status, json={"access_token": "synthetic-access", "expires_in": 3600})
        if str(request.url) == GMAIL_SEND_URL:
            assert request.headers["Authorization"] == "Bearer synthetic-access"
            raw = httpx.Response(200, content=request.content).json()["raw"]
            self.sent.append(email.message_from_bytes(base64.urlsafe_b64decode(raw)))
            return httpx.Response(self.send_status, json={"id": "synthetic-sent"})
        raise AssertionError(f"unexpected request to {request.url}")


@pytest.fixture
def gmail(monkeypatch) -> RecordingGmail:
    for name, value in {**AGENT_MAIL, **BRIAN_MAIL}.items():
        monkeypatch.setenv(name, value)
    return RecordingGmail()


def adapter_for(gmail: RecordingGmail) -> DoorbellEmailAdapter:
    transport = httpx.MockTransport(gmail.handler)
    return DoorbellEmailAdapter(lambda credentials, sender: DoorbellMailer(credentials, sender, transport))


def test_db09_uses_only_the_agent_mail_credentials(gmail: RecordingGmail) -> None:
    result = asyncio.run(adapter_for(gmail).deliver(job()))

    assert result.outcome == DeliveryOutcome.NOTIFIED
    [token_request] = gmail.token_requests
    assert token_request["client_id"] == ["synthetic-agent-client"]
    assert token_request["refresh_token"] == ["synthetic-agent-refresh"]
    assert "brian" not in str(token_request)


def test_the_email_is_the_fixed_template(gmail: RecordingGmail) -> None:
    asyncio.run(adapter_for(gmail).deliver(job()))

    [message] = gmail.sent
    subject, body = render_doorbell(REQUEST_ID)
    assert message["From"] == "Admin OS <adminos@synthetic.example>"
    assert message["To"] == "becket@muse.ai"
    assert message["Subject"] == subject == f"[Admin OS] request {REQUEST_ID}"
    assert message.get_payload(decode=True).decode() == body
    assert "no message content" in body


@pytest.mark.parametrize(
    ("send_status", "token_status", "outcome", "code"),
    [
        (500, 200, DeliveryOutcome.RETRY, "gmail_unavailable"),
        (429, 200, DeliveryOutcome.RETRY, "gmail_unavailable"),
        (400, 200, DeliveryOutcome.FAILED, "gmail_rejected"),
        (403, 200, DeliveryOutcome.FAILED, "gmail_auth"),
        (200, 400, DeliveryOutcome.FAILED, "gmail_auth"),
    ],
)
def test_gmail_errors_map_to_outcomes(gmail, send_status, token_status, outcome, code) -> None:
    gmail.send_status = send_status
    gmail.token_status = token_status
    result = asyncio.run(adapter_for(gmail).deliver(job()))
    assert (result.outcome, result.error_code) == (outcome, code)


def test_network_errors_retry(gmail) -> None:
    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("SYNTHETIC")

    adapter = DoorbellEmailAdapter(
        lambda credentials, sender: DoorbellMailer(credentials, sender, httpx.MockTransport(broken))
    )
    result = asyncio.run(adapter.deliver(job()))
    assert (result.outcome, result.error_code) == (DeliveryOutcome.RETRY, "gmail_unavailable")


def test_mail_disabled_does_not_count_as_an_attempt(gmail, monkeypatch) -> None:
    monkeypatch.setenv("AGENT_MAIL_ENABLED", "false")
    result = asyncio.run(adapter_for(gmail).deliver(job()))
    assert (result.outcome, result.error_code, result.counts_as_attempt) == (
        DeliveryOutcome.RETRY,
        "mail_disabled",
        False,
    )
    assert gmail.token_requests == []


def test_brian_credentials_never_stand_in(gmail, monkeypatch) -> None:
    monkeypatch.delenv("AGENT_MAIL_REFRESH_TOKEN")
    result = asyncio.run(adapter_for(gmail).deliver(job()))
    assert result.error_code == "mail_disabled"
    assert gmail.token_requests == []


def test_unconfigured_address_fails(gmail) -> None:
    result = asyncio.run(adapter_for(gmail).deliver(job(address=None)))
    assert (result.outcome, result.error_code) == (DeliveryOutcome.FAILED, "not_configured")
    assert gmail.sent == []


def test_credentials_type_is_shared_but_values_are_not() -> None:
    assert GmailCredentials("a", "b", "c") != GmailCredentials("x", "y", "z")
