"""Combined REST and streamable HTTP MCP application."""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI

from grocery_mcp.api import router
from grocery_mcp.database import close_pool
from grocery_mcp.mcp_server import mcp
from grocery_mcp.services.shopping_lists import service

mcp_app = mcp.http_app(path="/mcp")
logger = logging.getLogger(__name__)


async def _run_schedules() -> None:
    while True:
        try:
            await service.run_due_schedules()
        except Exception:
            logger.exception("Scheduled grocery refresh failed")
        await asyncio.sleep(60)


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp_app.lifespan(app):
        task = asyncio.create_task(_run_schedules())
        try:
            yield
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            await close_pool()


app = FastAPI(
    title="Grocery MCP",
    description="Direct Kettle Range and Outpost product-link handoffs",
    version="0.1.1",
    lifespan=lifespan,
)
app.include_router(router)
# Mount last so REST routes are matched before FastMCP's root-level OAuth routes.
app.mount("/", mcp_app)
