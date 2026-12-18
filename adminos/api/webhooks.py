"""Inbound webhooks. Monday's board webhooks are unsigned; the path token is a filter, not authentication."""

import hmac

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from adminos.adapters.monday import MondayError
from adminos.config import get_database_url, get_monday_webhook_path_token, is_agent_hub_enabled
from adminos.domain import monday_webhooks
from adminos.domain.agent_routes import RouteConfigError, load_route_table
from adminos.logging import get_logger


router = APIRouter(prefix="/webhooks", tags=["webhooks"], include_in_schema=False)
logger = get_logger(__name__)


def not_found() -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": "Not Found"})


@router.post("/monday/{path_token}")
async def monday_webhook(path_token: str, request: Request) -> JSONResponse:
    expected = get_monday_webhook_path_token()
    if (
        not expected
        or not is_agent_hub_enabled()
        or not get_database_url()
        or not hmac.compare_digest(path_token.encode("utf-8"), expected.encode("utf-8"))
    ):
        return not_found()

    body = await request.body()
    challenge = monday_webhooks.read_challenge(body)
    if challenge is not None:
        return JSONResponse(content=challenge)

    try:
        table = load_route_table()
        await monday_webhooks.receive(table, body, monday_webhooks.open_reader)
    except (MondayError, RouteConfigError):
        logger.warning("monday webhook not processed")
    return JSONResponse(content={})
