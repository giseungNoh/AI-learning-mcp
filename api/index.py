from __future__ import annotations

import os
import sys
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from learning_mcp.cloud import CloudError
from learning_mcp.web.app import create_app


def _resolve_public_url() -> str:
    explicit = os.getenv("LEARNING_MCP_WEB_PUBLIC_URL", "").strip()
    if explicit:
        return explicit.rstrip("/")
    prod_host = os.getenv("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
    if prod_host:
        return f"https://{prod_host}"
    vercel_host = os.getenv("VERCEL_URL", "").strip()
    if vercel_host:
        return f"https://{vercel_host}"
    return "http://127.0.0.1:8765"


_public_url = _resolve_public_url()
_hosts = [urlsplit(_public_url).hostname or "127.0.0.1"]
for _env_key in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
    _h = os.getenv(_env_key, "").strip()
    if _h and _h not in _hosts:
        _hosts.append(_h)

try:
    app = create_app(public_url=_public_url, allowed_hosts=_hosts)
except (CloudError, ValueError) as exc:
    _error_msg = str(exc)
    app = FastAPI()

    @app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
    def _config_error(path: str = ""):
        return JSONResponse(
            {
                "error": "Vercel configuration error",
                "detail": _error_msg,
                "required_env": [
                    "LEARNING_MCP_SUPABASE_URL",
                    "LEARNING_MCP_SUPABASE_PUBLISHABLE_KEY",
                    "LEARNING_MCP_WEB_SECRET",
                    "LEARNING_MCP_WEB_PUBLIC_URL",
                ],
            },
            status_code=500,
        )
