"""HTTP entry point: the MCP endpoint at /mcp and /healthz.

The app does no authentication: whoever can reach /mcp reads and marks the user's Miniflux. Access
control belongs to the infrastructure in front of it (ingress auth, NetworkPolicy), as for remarkling.
"""

from __future__ import annotations

import argparse
from contextlib import asynccontextmanager

from fastapi import FastAPI
from mcp.server.transport_security import TransportSecuritySettings
from starlette.responses import JSONResponse

from . import logs
from .config import get_settings
from .miniflux import MinifluxError
from .mcp_server import mcp
from .skim import get_skim


def _mcp_app():
    settings = get_settings()
    security = (
        TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=settings.mcp_allowed_hosts,
                                  allowed_origins=[f"https://{h}" for h in settings.mcp_allowed_hosts]
                                  + ["https://claude.ai"])
        if settings.mcp_allowed_hosts
        else TransportSecuritySettings(enable_dns_rebinding_protection=False)
    )
    return mcp.streamable_http_app(streamable_http_path="/mcp", transport_security=security,
                                   stateless_http=True, host="0.0.0.0")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with mcp.session_manager.run():
        yield
    await get_skim().aclose()


def create_app() -> FastAPI:
    mcp_app = _mcp_app()
    app = FastAPI(title="Skimling", lifespan=lifespan)

    @app.get("/healthz")
    async def healthz():
        """Liveness: the process answers. It does not call Miniflux; /status does."""
        return {"ok": True}

    @app.get("/status")
    async def status():
        """Calls Miniflux: 200 if the API key works, 503 with the reason if not."""
        try:
            return await get_skim().status()
        except MinifluxError as e:
            return JSONResponse({"ok": False, "error": str(e)}, status_code=503)

    app.mount("/", mcp_app)
    return app


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser(prog="skimling")
    sub = parser.add_subparsers(dest="cmd", required=True)
    serve = sub.add_parser("serve", help="run the HTTP server (MCP at /mcp)")
    serve.add_argument("--host", default="0.0.0.0")
    serve.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    logs.setup()
    # log_config=None: keep our JSON handler instead of uvicorn's own format.
    uvicorn.run("skimling.app:create_app", factory=True, host=args.host, port=args.port,
                proxy_headers=True, log_config=None)
