from grocery_mcp.app_ui import PRODUCTS_UI, products_html
from grocery_mcp.mcp_server import mcp


async def test_product_widget_is_an_mcp_app():
    html = products_html()
    assert html.startswith("<!DOCTYPE html>")
    assert "search_grocery_products" in html
    assert "start_grocery_checkouts" in html
    tool = (await mcp.get_tools())["search_grocery_products"]
    assert tool.meta["ui"]["resourceUri"] == PRODUCTS_UI
    resource = (await mcp.get_resources())[PRODUCTS_UI]
    assert resource.mime_type == "text/html;profile=mcp-app"
