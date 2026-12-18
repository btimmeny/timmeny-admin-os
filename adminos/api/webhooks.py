"""Inbound webhooks. Monday's board webhooks are unsigned; the path token is a filter, not authentication."""

import hmac
import logging
import re

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from adminos.adapters.monday import MondayError
from adminos.api.agents import read_body
from adminos.config import get_database_url, get_monday_webhook_path_token, is_agent_hub_enabled
from adminos.domain import monday_webhooks
from adminos.domain.agent_routes import RouteConfigError, load_route_table
from adminos.logging import get_logger


router = APIRouter(prefix="/webhooks", tags=["webhooks"], include_in_schema=False)
logger = get_logger(__name__)
TOKEN_IN_PATH = re.compile(r"(/webhooks/monday/)[^/?\s\"]+")


class RedactWebhookToken(logging.Filter):
    """Uvicorn's access log records the path, which carries the webhook token."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple):
            record.args = tuple(
                TOKEN_IN_PATH.sub(r"\1<redacted>", arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        elif isinstance(record.msg, str):
            record.msg = TOKEN_IN_PATH.sub(r"\1<redacted>", record.msg)
        return True


logging.getLogger("uvicorn.access").addFilter(RedactWebhookToken())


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

    body = await read_body(request, monday_webhooks.MAX_BODY_BYTES)
    if body is None:
        return JSONResponse(content={})
    challenge = monday_webhooks.read_challenge(body)
    if challenge is not None:
        return JSONResponse(content=challenge)

    try:
        table = load_route_table()
        await monday_webhooks.receive(table, body, monday_webhooks.open_reader)
    except RouteConfigError:
        logger.warning("monday webhook not processed")
    except MondayError:
        # Nothing was recorded; a non-2xx makes Monday retry the webhook.
        logger.warning("monday webhook not processed; asking Monday to retry")
        return JSONResponse(status_code=503, content={})
    return JSONResponse(content={})
