"""Public listing pages and MCP server card for directory scanners."""

from __future__ import annotations

import os

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from grocery_mcp.config import public_base_url
from grocery_mcp.outpost_checkout import (
    load_outpost_cart,
    load_outpost_session,
    plan_json,
    plan_url_for,
    render_outpost_cart_page,
    shop_checkout_path,
)
from grocery_mcp.outpost_proxy import proxy_outpost

DEFAULT_HOST = "https://grocery-mcp-production.up.railway.app"
SERVER_VERSION = "0.1.1"
CONTACT = "vangilder.andrew@gmail.com"


def public_host() -> str:
    configured = public_base_url()
    if configured:
        return configured
    local = os.environ.get("GROCERY_LINK_HOST", "").strip().rstrip("/")
    if local:
        return local
    return DEFAULT_HOST


def _page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body {{ font-family: system-ui, sans-serif; max-width: 40rem; margin: 2rem auto; padding: 0 1rem; line-height: 1.5; }}
a {{ color: #1a365d; }}
code {{ font-size: 0.95em; }}
</style>
</head>
<body>
{body}
</body>
</html>
"""


def register_directory_pages(mcp) -> None:
    @mcp.custom_route("/listing/docs", methods=["GET"])
    async def listing_docs(_: Request) -> HTMLResponse:
        host = public_host()
        body = _page(
            "Grocery MCP",
            f"""<h1>Grocery MCP</h1>
<p>Version {SERVER_VERSION}. Streamable HTTP at <a href="{host}/mcp">{host}/mcp</a>.</p>
<p>Search Kettle Range and Outpost. <code>start_grocery_checkout</code> starts a cart the shopper pays for on the store site. Kettle Range returns the store checkout link. Outpost returns one https link that opens the filled cart. This service does not take a card number or the Outpost password.</p>
<p>OAuth with dynamic client registration is enabled on the hosted deployment. Claude and ChatGPT connectors should use OAuth.</p>
<p><strong>Glama:</strong> the connector health check needs a signed-in token. After you
<a href="https://glama.ai/mcp/connectors/io.github.AndrewVG23/grocery-mcp">claim the listing</a>,
open <strong>Admin → Test Profile</strong> and complete OAuth once so Glama can run
<code>initialize</code> / <code>tools/list</code> on <code>{host}/mcp</code>.</p>
<p>Questions: <a href="mailto:{CONTACT}">{CONTACT}</a>.</p>""",
        )
        return HTMLResponse(body)

    @mcp.custom_route("/listing/support", methods=["GET"])
    async def listing_support(_: Request) -> HTMLResponse:
        host = public_host()
        body = _page(
            "Support",
            f"""<h1>Support</h1>
<p>Email <a href="mailto:{CONTACT}">{CONTACT}</a>.</p>
<p>Include the retailer and the product you searched for. This service does not take a card number and cannot refund a store order. Documentation: <a href="{host}/listing/docs">{host}/listing/docs</a>.</p>""",
        )
        return HTMLResponse(body)

    @mcp.custom_route("/listing/terms", methods=["GET"])
    async def listing_terms(_: Request) -> HTMLResponse:
        body = _page(
            "Terms",
            f"""<h1>Terms</h1>
<p>Grocery MCP searches public Kettle Range and Outpost storefronts and can start a cart the shopper pays for on the retailer site. Product names, prices, and availability come from those storefronts at request time and can change.</p>
<p>This service does not take a card number, store a retailer password, or place the order. The order is placed only after the shopper finishes checkout on the retailer site.</p>
<p>The service is provided as-is, without a warranty of accuracy. Questions: <a href="mailto:{CONTACT}">{CONTACT}</a>.</p>""",
        )
        return HTMLResponse(body)

    @mcp.custom_route("/listing/privacy", methods=["GET"])
    async def listing_privacy(_: Request) -> HTMLResponse:
        body = _page(
            "Privacy",
            f"""<h1>Privacy</h1>
<p>Grocery MCP does not take card numbers or store retailer passwords. A Kettle Range checkout link is a guest session for that cart. An Outpost checkout link is a guest cart the server already filled. The shopper pays on that page. Product names and prices come from each retailer's public storefront at request time. OAuth client registrations, Outpost cart plans, and the store session for an open checkout may be stored when a database is configured.</p>
<p>Contact: <a href="mailto:{CONTACT}">{CONTACT}</a>.</p>""",
        )
        return HTMLResponse(body)

    @mcp.custom_route("/.well-known/mcp/server-card.json", methods=["GET"])
    async def server_card(_: Request) -> JSONResponse:
        host = public_host()
        return JSONResponse(
            {
                "serverInfo": {
                    "name": "grocery",
                    "title": "Grocery MCP",
                    "version": SERVER_VERSION,
                    "documentation": f"{host}/listing/docs",
                },
                "description": "Search grocery storefronts. Kettle Range and Outpost checkout start a cart the shopper pays for on the store site.",
                "documentation": f"{host}/listing/docs",
                "transport": {"type": "streamable-http", "url": f"{host}/mcp"},
                "authentication": {
                    "required": True,
                    "schemes": ["oauth2"],
                },
                "privacy": f"{host}/listing/privacy",
            }
        )

    @mcp.custom_route("/.well-known/glama.json", methods=["GET"])
    async def glama_manifest(_: Request) -> JSONResponse:
        return JSONResponse(
            {
                "$schema": "https://glama.ai/mcp/schemas/server.json",
                "maintainers": ["AndrewVG23"],
            }
        )

    @mcp.custom_route("/outpost-cart/{cart_id}", methods=["GET"])
    async def outpost_cart_page(request: Request) -> HTMLResponse | RedirectResponse:
        host = public_host()
        cart_id = request.path_params["cart_id"]
        plan = await load_outpost_cart(cart_id)
        if plan is None:
            return HTMLResponse("<h1>Cart not found</h1>", status_code=404)
        if await load_outpost_session(cart_id) is None:
            return HTMLResponse(
                render_outpost_cart_page(plan, plan_url_for(host, cart_id), cart_id),
                status_code=410,
            )
        return RedirectResponse(shop_checkout_path(cart_id, plan["storefront_url"]), status_code=307)

    @mcp.custom_route(
        "/outpost-cart/{cart_id}/shop/{path:path}",
        methods=["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"],
    )
    async def outpost_cart_shop(request: Request) -> Response:
        return await proxy_outpost(
            request.path_params["cart_id"],
            request.path_params["path"],
            request,
        )

    @mcp.custom_route("/outpost-cart/{cart_id}/plan.json", methods=["GET"])
    async def outpost_cart_plan(request: Request) -> JSONResponse:
        plan = await load_outpost_cart(request.path_params["cart_id"])
        if plan is None:
            return JSONResponse({"error": "Cart not found"}, status_code=404)
        response = JSONResponse(plan_json(plan))
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Cache-Control"] = "no-store"
        return response
