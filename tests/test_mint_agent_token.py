"""scripts/mint_agent_token.py prints the token once and stores only its hash."""

import runpy
import sys

from pathlib import Path

import pytest

from sqlalchemy import select

from adminos.api.agent_security import hash_token
from adminos.db.engine import session_scope
from adminos.db.models import AgentToken
from agent_hub_support import start_hub, stop_hub


SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "mint_agent_token.py"


@pytest.fixture
def hub(tmp_path, monkeypatch):
    yield start_hub(tmp_path, monkeypatch)
    stop_hub()


def run(monkeypatch, *arguments: str) -> int:
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), *arguments])
    with pytest.raises(SystemExit) as exited:
        runpy.run_path(str(SCRIPT), run_name="__main__")
    return exited.value.code


def test_mint_stores_only_the_hash(hub, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "devin", "--label", "minted") == 0
    output = capsys.readouterr().out
    token = next(line.split()[-1] for line in output.splitlines() if line.startswith("token:"))

    with session_scope() as session:
        row = session.scalar(select(AgentToken).where(AgentToken.label == "minted"))
        assert row.token_sha256 == hash_token(token)
        stored = [str(value) for value in vars(row).values()]
    assert token not in stored
    assert hub.client.get("/agent/v1/inbox", headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_system_principals_get_no_token(hub, monkeypatch) -> None:
    assert run(monkeypatch, "system:monday") == 1


def test_revoke(hub, monkeypatch, capsys) -> None:
    run(monkeypatch, "emma")
    output = capsys.readouterr().out
    token_id = next(line.split()[-1] for line in output.splitlines() if line.startswith("token_id:"))
    token = next(line.split()[-1] for line in output.splitlines() if line.startswith("token:"))

    assert run(monkeypatch, "--revoke", token_id) == 0
    assert hub.client.get("/agent/v1/inbox", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_read_only_token_reads_but_cannot_send(hub, monkeypatch, capsys) -> None:
    assert run(monkeypatch, "hamilton", "--label", "hamilton-bridge", "--read-only") == 0
    token = next(line.split()[-1] for line in capsys.readouterr().out.splitlines() if line.startswith("token:"))
    headers = {"Authorization": f"Bearer {token}"}

    assert hub.client.get("/agent/v1/inbox", headers=headers).status_code == 200
    refused = hub.client.post("/agent/v1/messages", json={}, headers=headers)
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "token_read_only")
