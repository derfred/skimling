import pytest
from fastapi.testclient import TestClient

from mcp.server.mcpserver.exceptions import ToolError

from skimling.app import create_app
from skimling.mcp_server import mcp
from skimling.skim import get_skim


def test_healthz_and_status_without_token(monkeypatch):
    monkeypatch.setenv("MINIFLUX_URL", "http://miniflux.test")
    monkeypatch.setenv("MINIFLUX_API_TOKEN", "")
    get_skim.cache_clear()
    with TestClient(create_app()) as client:
        assert client.get("/healthz").json() == {"ok": True}
        r = client.get("/status")
        assert r.status_code == 503 and "not set" in r.json()["error"]


async def test_tools_are_registered():
    names = {t.name for t in await mcp.list_tools()}
    assert names == {"list_categories", "list_unread", "list_saved", "get_entry", "mark_entries", "miniflux_status"}


async def test_miniflux_errors_reach_the_model(monkeypatch):
    monkeypatch.setenv("MINIFLUX_URL", "http://miniflux.test")
    monkeypatch.setenv("MINIFLUX_API_TOKEN", "")
    get_skim.cache_clear()
    with pytest.raises(ToolError, match="MINIFLUX_API_TOKEN is not set"):
        await mcp.call_tool("list_unread", {"limit": 5})
