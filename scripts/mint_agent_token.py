"""Mint or revoke an agent hub token.

    python scripts/mint_agent_token.py hamilton --label hamilton-action
    python scripts/mint_agent_token.py hamilton --label hamilton-bridge --read-only
    python scripts/mint_agent_token.py --revoke <token id>

The raw token is printed once and never stored; only its SHA-256 is. Store it
in the agent's secure storage straight away. Requires DATABASE_URL.
"""

import argparse
import sys

from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from adminos.api.agent_security import generate_token, store_token  # noqa: E402
from adminos.db.engine import session_scope  # noqa: E402
from adminos.db.models import AgentToken  # noqa: E402
from adminos.domain import agent_clock  # noqa: E402
from adminos.domain.agent_messages import sync_principals  # noqa: E402
from adminos.domain.agent_routes import load_route_table  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("agent_id", nargs="?", help="hamilton, becket, emma or devin")
    parser.add_argument("--label", default=None)
    parser.add_argument("--read-only", action="store_true", help="may read but never submit messages")
    parser.add_argument("--revoke", metavar="TOKEN_ID", default=None)
    arguments = parser.parse_args()

    now = agent_clock.utcnow()
    if arguments.revoke:
        with session_scope() as session:
            row = session.get(AgentToken, arguments.revoke)
            if row is None:
                print(f"No token {arguments.revoke}.", file=sys.stderr)
                return 1
            row.revoked_at = now
        print(f"Revoked {arguments.revoke}.")
        return 0

    if not arguments.agent_id:
        parser.error("agent_id is required unless --revoke is given")

    table = load_route_table()
    with session_scope() as session:
        sync_principals(session, table)
        token = generate_token(arguments.agent_id)
        try:
            row = store_token(session, arguments.agent_id, token, arguments.label, now, arguments.read_only)
        except ValueError as exc:
            print(str(exc), file=sys.stderr)
            return 1
        token_id = row.id
    print(f"token_id: {token_id}")
    print(f"token:    {token}")
    print("This is the only time the token is shown.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
