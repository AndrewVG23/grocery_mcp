"""MCP App markup for the grocery product widget."""
from pathlib import Path

APP_MIME = "text/html;profile=mcp-app"
PRODUCTS_UI = "ui://grocery/products"


def products_html() -> str:
    return (Path(__file__).with_name("widgets") / "products.html").read_text()
