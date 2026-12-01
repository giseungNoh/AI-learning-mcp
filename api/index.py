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


def _build_app() -> FastAPI:
    public_url = _resolve_public_url()
    hosts = [urlsplit(public_url).hostname or "127.0.0.1"]
    for env_key in ("VERCEL_URL", "VERCEL_PROJECT_PRODUCTION_URL"):
        host = os.getenv(env_key, "").strip()
        if host and host not in hosts:
            hosts.append(host)
    try:
        return create_app(public_url=public_url, allowed_hosts=hosts)
    except (CloudError, ValueError) as exc:
        error_msg = str(exc)
        fallback = FastAPI()

        @fallback.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
        def _config_error(path: str = ""):
            return JSONResponse(
                {
                    "error": "Vercel configuration error",
                    "detail": error_msg,
                    "required_env": [
                        "LEARNING_MCP_SUPABASE_URL",
                        "LEARNING_MCP_SUPABASE_PUBLISHABLE_KEY",
                        "LEARNING_MCP_WEB_SECRET",
                        "LEARNING_MCP_WEB_PUBLIC_URL",
                    ],
                },
                status_code=500,
            )

        return fallback


app = _build_app()
