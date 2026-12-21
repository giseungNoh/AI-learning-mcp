from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from cryptography.fernet import Fernet, InvalidToken
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field
from starlette.middleware.trustedhost import TrustedHostMiddleware

from ..cloud import CloudConnection, CloudError, CloudSettings, SupabaseAuth, SupabaseRepository, TABLES, load_env_file
from ..github import GitHubClient, normalize_remote


ROOT = Path(__file__).parent
COOKIE = "learning_session"
OAUTH_COOKIE = "learning_oauth"
GITHUB_COOKIE = "learning_github"
GITHUB_OAUTH_COOKIE = "learning_github_oauth"
RECORD_TYPES = ("features", "decisions", "debug_attempts", "reviews", "daily_reviews", "concepts")
TIMELINE_LIMIT = 300


def _as_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _review_tags(review: dict) -> list[str]:
    """Topic tags of a review; older reviews without tags fall back to their concept names."""
    meta = _as_dict(review.get("study_meta_json"))
    raw = meta.get("tags") if isinstance(meta.get("tags"), list) else []
    if not raw:
        concepts = meta.get("concepts") if isinstance(meta.get("concepts"), list) else []
        raw = [c.get("name") for c in concepts[:4] if isinstance(c, dict)]
    return list(dict.fromkeys(str(t).strip()[:30] for t in raw if isinstance(t, str) and t.strip()))[:6]


def build_timeline(repo: Any) -> dict:
    """Every record kind merged into one newest-first list, so the page filters without refetching.

    Feature ids repeat across devices, so features are matched by (device_id, id).
    """
    rows = {kind: repo.list_records(kind, limit=100, recent=True) for kind in RECORD_TYPES}
    features = {(f.get("device_id"), f.get("id")): f for f in rows["features"]}
    tags: dict[tuple, list[str]] = {}
    for review in rows["reviews"]:  # newest first: the latest review of a feature wins
        tags.setdefault((review.get("device_id"), review.get("feature_id")), _review_tags(review))

    def text(value: Any, limit: int = 160) -> str:
        return " ".join(str(value or "").split())[:limit]

    items = []
    for kind, kind_rows in rows.items():
        for row in kind_rows:
            key = (row.get("device_id"), row.get("id") if kind == "features" else row.get("feature_id"))
            feature = features.get(key, {})
            item = {
                "kind": kind,
                "id": row.get("id"),
                "device_id": row.get("device_id"),
                "feature_id": row.get("feature_id") if kind != "features" else row.get("id"),
                "project_id": row.get("project_id") or feature.get("project_id"),
                "project_name": row.get("project_name") or feature.get("project_name") or "",
                "tags": tags.get(key, []),
                "status": "",
            }
            if kind == "features":
                item |= {"title": text(row.get("title")), "detail": text(row.get("goal")),
                         "date": row.get("started_at"), "status": row.get("status") or ""}
            elif kind == "decisions":
                item |= {"title": text(row.get("question")), "detail": text(row.get("chosen_option")),
                         "date": row.get("created_at")}
            elif kind == "debug_attempts":
                item |= {"title": text(row.get("symptom")), "detail": text(row.get("outcome")),
                         "date": row.get("created_at"), "status": row.get("status") or ""}
            elif kind == "reviews":
                item |= {"title": text(feature.get("title") or row.get("summary"), 90),
                         "detail": text(row.get("summary")), "date": row.get("created_at"),
                         "status": "verified" if row.get("verified") else "draft"}
            elif kind == "daily_reviews":
                item |= {"title": f"{row.get('review_date')} 일간 리뷰",
                         "detail": text(_as_dict(row.get("result_json")).get("summary")),
                         "date": row.get("created_at")}
            else:
                item |= {"title": text(row.get("canonical_name") or row.get("id")),
                         "detail": text(row.get("category") or row.get("concept_type")),
                         "date": row.get("last_seen_at") or row.get("first_seen_at"),
                         "tags": [text(row["category"], 30)] if row.get("category") else []}
            items.append(item)
    items.sort(key=lambda item: str(item.get("date") or ""), reverse=True)
    return {"items": items[:TIMELINE_LIMIT]}


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=256)


class GitHubTokenInput(BaseModel):
    token: str = Field(min_length=10, max_length=300)


class GitHubRepoLink(BaseModel):
    repository_id: int = Field(gt=0)
    full_name: str = Field(min_length=3, max_length=200)
    html_url: str = Field(min_length=10, max_length=300)
    default_branch: str = Field(default="main", min_length=1, max_length=120)
    private: bool = False
    project_id: str | None = Field(default=None, max_length=200)


class DeviceRegisterInput(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    platform: str = Field(default="web", min_length=1, max_length=40)
    device_id: str | None = Field(default=None, max_length=120)
    project_id: str | None = Field(default=None, max_length=200)
    local_path: str | None = Field(default=None, max_length=400)


@dataclass
class Session:
    token: str = field(repr=False)
    refresh: str = field(repr=False)
    user_id: str
    email: str
    expires: float
    lifetime: float
    jti: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)


def _derive_fernet(secret: str | None) -> Fernet:
    if secret and secret.strip():
        digest = hashlib.sha256(secret.strip().encode("utf-8")).digest()
        return Fernet(base64.urlsafe_b64encode(digest))
    return Fernet(Fernet.generate_key())


def create_app(connection: CloudConnection | None = None, *,
               public_url: str = "http://127.0.0.1:8765", auth=None, repository_factory=None,
               session_secret: str | None = None, allowed_hosts: list[str] | None = None,
               github=None, github_client_id: str | None = None,
               github_client_secret: str | None = None) -> FastAPI:
    connection = connection or CloudConnection.from_env()
    origin = urlsplit(public_url)
    if (origin.scheme not in ("http", "https") or not origin.hostname or origin.username
            or origin.password or origin.query or origin.fragment or origin.path not in ("", "/")):
        raise ValueError("Public URL must be an HTTP(S) origin")
    if origin.scheme == "http" and origin.hostname not in ("127.0.0.1", "localhost", "testserver"):
        raise ValueError("Remote deployment requires HTTPS")
    public_url = public_url.rstrip("/")
    app = FastAPI(title="Learning MCP", docs_url=None, redoc_url=None, openapi_url=None)
    hosts = list(dict.fromkeys(allowed_hosts or [origin.hostname]))
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=hosts)
    app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
    templates = Jinja2Templates(directory=ROOT / "templates")
    auth = auth or SupabaseAuth(connection)
    factory = repository_factory or SupabaseRepository
    github_client = github or GitHubClient()
    gh_client_id = (github_client_id if github_client_id is not None else os.getenv("LEARNING_MCP_GITHUB_CLIENT_ID", "")).strip()
    gh_client_secret = (github_client_secret if github_client_secret is not None else os.getenv("LEARNING_MCP_GITHUB_CLIENT_SECRET", "")).strip()
    github_oauth_enabled = bool(gh_client_id and gh_client_secret)
    fernet = _derive_fernet(session_secret if session_secret is not None else os.getenv("LEARNING_MCP_WEB_SECRET"))
    revoked_sessions: dict[str, float] = {}
    used_oauth: dict[str, float] = {}
    sessions_lock = threading.Lock()
    attempts: dict[str, deque] = defaultdict(deque)
    attempts_lock = threading.Lock()

    @app.middleware("http")
    async def boundaries(request: Request, call_next):
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            if request.headers.get("origin") != public_url or request.headers.get("x-learning-request") != "1":
                return JSONResponse({"detail": "허용되지 않은 요청입니다."}, status_code=403)
            try:
                length = int(request.headers.get("content-length", "0"))
            except ValueError:
                length = 65537
            if length > 65536:
                return JSONResponse({"detail": "요청이 너무 큽니다."}, status_code=413)
        response = await call_next(request)
        refreshed = getattr(request.state, "refreshed_session", None)
        if refreshed is not None:
            response.set_cookie(
                COOKIE,
                encode_session(refreshed),
                httponly=True,
                secure=origin.scheme == "https",
                samesite="strict",
                max_age=max(1, int(refreshed.lifetime - time.time())),
                path="/",
            )
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        return response

    @app.exception_handler(CloudError)
    async def cloud_error(request, error):
        status = error.status if error.status in (401, 403, 429) else 502
        if error.code == "github_forbidden":
            return JSONResponse({"detail": "GitHub 토큰 권한이 부족합니다. (403)"}, status_code=403)
        if error.code == "github_unauthorized":
            return JSONResponse({"detail": "GitHub 토큰이 유효하지 않거나 만료되었습니다. (401)"}, status_code=401)
        if error.code == "supabase_forbidden":
            return JSONResponse({"detail": "Supabase 테이블 접근 권한이 거부되었습니다. SQL 마이그레이션과 RLS 정책을 확인해 주세요. (403)"}, status_code=403)
        message = {401: "로그인이 만료되었습니다. 다시 로그인해 주세요.",
                   403: "접근 권한을 확인해 주세요.", 429: "요청이 많습니다. 잠시 후 다시 시도해 주세요."}.get(status,
                      "저장소에 연결하지 못했습니다. 잠시 후 다시 시도해 주세요.")
        return JSONResponse({"detail": message}, status_code=status)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request, error):
        # FastAPI's default validation body can echo a submitted password.
        return JSONResponse({"detail": "입력 형식과 길이를 확인해 주세요."}, status_code=422)

    def prune_revoked(table: dict[str, float]):
        now = time.time()
        for key in [k for k, until in table.items() if until < now]:
            table.pop(key, None)

    def encode_session(session: Session) -> str:
        payload = json.dumps(
            {
                "t": session.token,
                "r": session.refresh,
                "u": session.user_id,
                "e": session.email,
                "x": session.expires,
                "l": session.lifetime,
                "j": session.jti,
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return fernet.encrypt(payload).decode("ascii")

    def decode_session(raw: str) -> Session | None:
        if not raw or len(raw) > 8192:
            return None
        try:
            data = json.loads(fernet.decrypt(raw.encode("ascii"), ttl=86400))
            jti = str(data["j"])
            lifetime = float(data["l"])
            if lifetime < time.time():
                return None
            with sessions_lock:
                prune_revoked(revoked_sessions)
                if jti in revoked_sessions:
                    return None
            return Session(
                token=str(data["t"]),
                refresh=str(data["r"]),
                user_id=str(data["u"]),
                email=str(data["e"]),
                expires=float(data["x"]),
                lifetime=lifetime,
                jti=jti,
            )
        except (InvalidToken, KeyError, TypeError, ValueError, UnicodeDecodeError):
            return None

    def encode_oauth(verifier: str, until: float) -> str:
        payload = json.dumps(
            {"v": verifier, "u": until, "j": secrets.token_urlsafe(16)},
            separators=(",", ":"),
        ).encode("utf-8")
        return fernet.encrypt(payload).decode("ascii")

    def decode_oauth(raw: str) -> tuple[str, float, str] | None:
        if not raw or len(raw) > 4096:
            return None
        try:
            data = json.loads(fernet.decrypt(raw.encode("ascii"), ttl=600))
            verifier = str(data["v"])
            until = float(data["u"])
            jti = str(data["j"])
            if until < time.time():
                return None
            with sessions_lock:
                prune_revoked(used_oauth)
                if jti in used_oauth:
                    return None
            return verifier, until, jti
        except (InvalidToken, KeyError, TypeError, ValueError, UnicodeDecodeError):
            return None

    def revoke_cookie(raw: str | None):
        session = decode_session(raw or "")
        if session and session.jti:
            with sessions_lock:
                prune_revoked(revoked_sessions)
                if len(revoked_sessions) >= 2000:
                    revoked_sessions.clear()
                revoked_sessions[session.jti] = session.lifetime

    def set_session(data: dict, previous: str | None = None):
        token = data.get("access_token")
        refresh = data.get("refresh_token")
        if not isinstance(token, str) or not token or not isinstance(refresh, str) or not refresh:
            raise CloudError("인증 세션을 확인할 수 없습니다.")
        # Trust the verified Auth endpoint, not a decoded/unsigned token payload.
        user = auth.user(token)
        try:
            user_id = str(UUID(user["id"]))
            ttl = max(1, min(int(data.get("expires_in", 3600)), 86400))
        except (KeyError, TypeError, ValueError):
            raise CloudError("인증 사용자를 확인할 수 없습니다.") from None
        if previous:
            revoke_cookie(previous)
        now = time.time()
        session = Session(token, refresh, user_id, str(user.get("email", "")), now + ttl, now + 86400, secrets.token_urlsafe(16))
        return encode_session(session), session

    def active_session(request: Request) -> Session:
        raw = request.cookies.get(COOKIE, "")
        session = decode_session(raw)
        if not session:
            raise HTTPException(401, "로그인이 필요합니다.")
        if session.expires <= time.time() + 30:
            try:
                data = auth.refresh(session.refresh)
                user = auth.user(data["access_token"])
                if user["id"] != session.user_id:
                    raise CloudError("세션 사용자가 일치하지 않습니다.", 401)
                session.token = data["access_token"]
                session.refresh = data["refresh_token"]
                session.expires = time.time() + max(1, min(int(data.get("expires_in", 3600)), 86400))
                request.state.refreshed_session = session
            except (CloudError, KeyError, ValueError, TypeError):
                revoke_cookie(raw)
                raise HTTPException(401, "다시 로그인해 주세요.") from None
        return session

    def encode_github(token: str, user: dict, auth_type: str = "pat") -> str:
        payload = json.dumps(
            {
                "t": token,
                "id": int(user["id"]),
                "login": str(user["login"]),
                "url": str(user.get("html_url", "")),
                "at": auth_type,
                "sc": list(user.get("scopes") or []),
                "pr": user.get("has_private_scope"),
            },
            separators=(",", ":"),
        ).encode("utf-8")
        return fernet.encrypt(payload).decode("ascii")

    def decode_github(raw: str | None) -> dict | None:
        if not raw or len(raw) > 4096:
            return None
        try:
            data = json.loads(fernet.decrypt(raw.encode("ascii"), ttl=2592000))
            if not isinstance(data.get("t"), str) or not data.get("login"):
                return None
            return data
        except (InvalidToken, KeyError, TypeError, ValueError, UnicodeDecodeError):
            return None

    def encode_github_oauth(state: str, until: float) -> str:
        payload = json.dumps(
            {"s": state, "u": until, "j": secrets.token_urlsafe(16)},
            separators=(",", ":"),
        ).encode("utf-8")
        return fernet.encrypt(payload).decode("ascii")

    def decode_github_oauth(raw: str | None) -> tuple[str, float, str] | None:
        if not raw or len(raw) > 4096:
            return None
        try:
            data = json.loads(fernet.decrypt(raw.encode("ascii"), ttl=600))
            state = str(data["s"])
            until = float(data["u"])
            jti = str(data["j"])
            if until < time.time():
                return None
            with sessions_lock:
                prune_revoked(used_oauth)
                if jti in used_oauth:
                    return None
            return state, until, jti
        except (InvalidToken, KeyError, TypeError, ValueError, UnicodeDecodeError):
            return None

    def repository(request: Request):
        session = active_session(request)
        repo = factory(CloudSettings(connection.url, connection.publishable_key, session.token))
        repo._owner = session.user_id
        return repo

    def rate_limit(request: Request, email: str):
        now = time.monotonic()
        client = request.client.host if request.client else "unknown"
        # Never log/store submitted email or passwords in rate-limit state.
        keys = ("ip:" + client, "email:" + hashlib.sha256(email.strip().lower().encode()).hexdigest())
        with attempts_lock:
            for key in list(attempts):
                while attempts[key] and attempts[key][0] < now - 300:
                    attempts[key].popleft()
                if not attempts[key]:
                    del attempts[key]
            for key in keys:
                if len(attempts[key]) >= 10:
                    raise HTTPException(429, "요청이 많습니다. 5분 뒤 다시 시도해 주세요.")
            for key in keys:
                attempts[key].append(now)

    def cookie_response(key, session, *, redirect: bool = False):
        result = RedirectResponse("/", status_code=303) if redirect else JSONResponse({"authenticated": True, "email": session.email})
        result.set_cookie(COOKIE, key, httponly=True, secure=origin.scheme == "https", samesite="strict",
                          max_age=86400, path="/")
        return result

    @app.get("/")
    def index(request: Request):
        return templates.TemplateResponse(request=request, name="index.html", context={})

    @app.get("/api/session")
    def session_info(request: Request):
        if not request.cookies.get(COOKIE):
            return {"authenticated": False}
        session = active_session(request)
        return {"authenticated": True, "email": session.email}

    @app.post("/api/auth/google")
    def google_start(request: Request):
        rate_limit(request, "oauth:google")
        if not auth.request("/settings").get("external", {}).get("google"):
            raise HTTPException(400, "프로젝트에서 Google 로그인이 활성화되어 있지 않습니다.")
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        oauth_token = encode_oauth(verifier, time.time() + 600)
        params = urlencode({"provider": "google", "redirect_to": public_url + "/auth/callback",
                            "code_challenge": challenge, "code_challenge_method": "s256",
                            "prompt": "select_account"})
        result = JSONResponse({"url": connection.url.rstrip("/") + "/auth/v1/authorize?" + params})
        # Lax allows the top-level callback from the provider; the session cookie stays Strict.
        result.set_cookie(OAUTH_COOKIE, oauth_token, httponly=True, secure=origin.scheme == "https",
                          samesite="lax", max_age=600, path="/auth")
        return result

    @app.get("/auth/callback")
    def google_callback(request: Request):
        flow = decode_oauth(request.cookies.get(OAUTH_COOKIE, ""))
        if flow:
            with sessions_lock:
                prune_revoked(used_oauth)
                if len(used_oauth) >= 2000:
                    used_oauth.clear()
                used_oauth[flow[2]] = flow[1]
        code = request.query_params.get("code", "")
        if not flow or flow[1] < time.time() or not code or len(code) > 2048 or request.query_params.get("error"):
            response = RedirectResponse("/?auth_error=oauth_incomplete", status_code=303)
        else:
            try:
                data = auth.exchange_code(code, flow[0])
                key, session = set_session(data, request.cookies.get(COOKIE))
                response = cookie_response(key, session, redirect=True)
            except (CloudError, KeyError, TypeError, ValueError):
                # Never reflect provider error descriptions or authorization codes into HTML.
                response = RedirectResponse("/?auth_error=oauth_failed", status_code=303)
        response.delete_cookie(OAUTH_COOKIE, path="/auth", secure=origin.scheme == "https",
                               httponly=True, samesite="lax")
        return response

    @app.post("/api/auth/login")
    def login(request: Request, credentials: Credentials):
        rate_limit(request, credentials.email)
        if "@" not in credentials.email:
            raise HTTPException(400, "이메일 주소를 확인해 주세요.")
        try:
            data = auth.sign_in(credentials.email.strip(), credentials.password)
        except CloudError as error:
            if error.code == "invalid_credentials":
                raise HTTPException(401, "이메일과 비밀번호 조합이 일치하지 않습니다. 기존 계정의 재가입은 비밀번호 재설정이 아닙니다. 소셜 로그인으로 만든 계정인지도 확인해 주세요. [invalid_credentials]") from None
            if error.code == "email_not_confirmed":
                raise HTTPException(401, "이메일 인증이 아직 완료되지 않았습니다. 메일이 오지 않으면 프로젝트의 Auth 발송 로그를 확인해 주세요. [email_not_confirmed]") from None
            if error.code in ("captcha_failed", "captcha_required"):
                raise HTTPException(400, "프로젝트에서 CAPTCHA 인증을 요구합니다. 현재 로그인 화면에 CAPTCHA 연동이 필요합니다.") from None
            if error.code == "user_banned":
                raise HTTPException(403, "이 계정의 로그인이 제한되어 있습니다. 프로젝트 관리자에게 확인해 주세요.") from None
            if error.status in (400, 401, 422):
                raise HTTPException(401, "이메일·비밀번호 또는 이메일 인증 여부를 확인해 주세요.") from None
            raise
        key, session = set_session(data, request.cookies.get(COOKIE))
        return cookie_response(key, session)

    @app.post("/api/auth/signup")
    def signup(request: Request, credentials: Credentials):
        rate_limit(request, credentials.email)
        if "@" not in credentials.email or len(credentials.password) < 8:
            raise HTTPException(400, "이메일과 8자 이상의 비밀번호를 입력해 주세요.")
        try:
            data = auth.sign_up(credentials.email.strip(), credentials.password)
        except CloudError as error:
            diagnostics = {
                "email_address_not_authorized": (400, "기본 메일 발송기는 프로젝트 조직 구성원의 이메일에만 보낼 수 있습니다. 해당 이메일을 사용하거나 Custom SMTP를 설정해 주세요."),
                "over_email_send_rate_limit": (429, "프로젝트의 인증 메일 발송 한도를 초과했습니다. 반복 가입하지 말고 Auth 로그에서 재시도 시점을 확인해 주세요."),
                "over_request_rate_limit": (429, "인증 요청 한도에 도달했습니다. 잠시 기다린 뒤 다시 시도해 주세요."),
                "signup_disabled": (400, "이 프로젝트는 신규 가입이 꺼져 있습니다. 기존 앱 계정으로 로그인하거나 관리자가 사용자를 등록해야 합니다."),
                "email_provider_disabled": (400, "이 프로젝트에서 이메일 로그인이 비활성화되어 있습니다."),
                "email_address_invalid": (400, "이메일 주소 형식을 확인해 주세요."),
                "weak_password": (400, "프로젝트의 비밀번호 보안 조건을 만족하지 않습니다. 더 강한 비밀번호를 사용해 주세요."),
            }
            if error.code in diagnostics:
                status, message = diagnostics[error.code]
                raise HTTPException(status, f"{message} [{error.code}]") from None
            if error.status in (400, 401, 422):
                raise HTTPException(400, "계정을 만들 수 없습니다. 입력값과 프로젝트 가입 설정을 확인해 주세요.") from None
            raise
        if data.get("access_token"):
            key, session = set_session(data, request.cookies.get(COOKIE))
            return cookie_response(key, session)
        return {"authenticated": False, "message": "이메일 인증이 필요할 수 있습니다. 받은 메일을 확인한 뒤 로그인해 주세요."}

    @app.post("/api/auth/logout")
    def logout(request: Request):
        revoke_cookie(request.cookies.get(COOKIE))
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(COOKIE, path="/", secure=origin.scheme == "https", httponly=True, samesite="strict")
        return response

    @app.get("/api/overview")
    def overview(request: Request):
        repo = repository(request)
        return {"projects": repo.count_records("projects"), "features": repo.count_records("features"),
                "verified_reviews": repo.count_records("reviews", verified=True)}

    @app.get("/api/projects")
    def projects(request: Request, offset: int = 0):
        if offset < 0:
            raise HTTPException(400, "잘못된 페이지입니다.")
        return {"items": repository(request).list_records("projects", limit=20, offset=offset, recent=True)}

    @app.get("/api/records")
    def records(request: Request, kind: str = "features", offset: int = 0, project_id: str | None = None):
        if kind not in RECORD_TYPES or offset < 0:
            raise HTTPException(400, "잘못된 기록 종류 또는 페이지입니다.")
        if project_id and (kind != "features" or len(project_id) > 200):
            raise HTTPException(400, "프로젝트 필터는 기능 기록에서 사용해 주세요.")
        return {"kind": kind, "items": repository(request).list_records(
            kind, limit=20, offset=offset, project_id=project_id, recent=True)}

    @app.get("/api/timeline")
    def timeline(request: Request):
        return build_timeline(repository(request))

    @app.get("/api/records/{kind}/{record_id}")
    def detail(request: Request, kind: str, record_id: str, device_id: str | None = None):
        if kind not in RECORD_TYPES or len(record_id) > 200:
            raise HTTPException(404, "기록을 찾을 수 없습니다.")
        try:
            record = repository(request).get_record(kind, record_id, device_id=device_id)
        except ValueError:
            raise HTTPException(404, "기록을 찾을 수 없습니다.") from None
        if record is None:
            raise HTTPException(404, "기록을 찾을 수 없습니다.")
        return {"kind": kind, "record": record}

    @app.get("/api/features/{feature_id}/study-card")
    def feature_study_card(request: Request, feature_id: str, device_id: str | None = None):
        if len(feature_id) > 200:
            raise HTTPException(404, "기록을 찾을 수 없습니다.")
        repo = repository(request)
        try:
            feature = repo.get_record("features", feature_id, device_id=device_id)
        except ValueError:
            raise HTTPException(404, "기록을 찾을 수 없습니다.") from None
        if feature is None:
            raise HTTPException(404, "기록을 찾을 수 없습니다.")
        # Feature ids repeat across devices; children must come from the feature's own device.
        scope = feature.get("device_id")
        scope = scope if isinstance(scope, str) and scope else None
        reviews = repo.list_by_feature("reviews", feature_id, limit=5, device_id=scope)
        decisions = repo.list_by_feature("decisions", feature_id, limit=20, device_id=scope)
        debug_attempts = repo.list_by_feature("debug_attempts", feature_id, limit=20, device_id=scope)
        project_id = feature.get("project_id")
        github_activities = (
            repo.list_github_activities(str(project_id))[:10]
            if project_id and hasattr(repo, "list_github_activities") else []
        )
        return {
            "feature": feature,
            "review": reviews[0] if reviews else None,
            "decisions": decisions,
            "debug_attempts": debug_attempts,
            "github_activities": github_activities,
        }

    @app.get("/api/settings")
    def settings(request: Request):
        repo = repository(request)
        gh = decode_github(request.cookies.get(GITHUB_COOKIE))
        db_conn = repo.get_github_connection()
        if gh:
            gh_status = f"연결됨 (@{gh['login']})"
        elif db_conn:
            gh_status = f"이 기기에서 토큰 재확인 필요 (@{db_conn.get('account_login', '')})"
        else:
            gh_status = "아직 연결하지 않음"
        return {"storage": "Supabase", "project_host": urlsplit(connection.url).hostname,
                "github": gh_status, "obsidian": "기기 연결 기능 준비 중",
                "recording": "기존 MCP 기록의 자동 중앙 전송 준비 중"}

    @app.get("/api/connections/github")
    def github_status(request: Request):
        repo = repository(request)
        gh = decode_github(request.cookies.get(GITHUB_COOKIE))
        db_conn = repo.get_github_connection()
        if gh:
            if db_conn is None:
                db_conn = repo.upsert_github_connection(int(gh["id"]), str(gh["login"]), str(gh.get("at") or "oauth"))
            return {
                "authenticated": True,
                "oauth_enabled": github_oauth_enabled,
                "auth_type": gh.get("at") or "pat",
                "account_login": gh["login"],
                "account_url": gh.get("url") or f"https://github.com/{gh['login']}",
                "scopes": gh.get("sc") or [],
                "private_repo_access": gh.get("pr"),
                "persisted": db_conn is not None,
            }
        return {
            "authenticated": False,
            "oauth_enabled": github_oauth_enabled,
            "auth_type": None,
            "account_login": db_conn.get("account_login") if db_conn else None,
            "account_url": None,
            "scopes": [],
            "private_repo_access": None,
            "persisted": db_conn is not None,
        }

    @app.post("/api/connections/github/oauth/start")
    def github_oauth_start(request: Request):
        active_session(request)
        if not github_oauth_enabled:
            raise HTTPException(
                400,
                "서버에 GitHub OAuth(LEARNING_MCP_GITHUB_CLIENT_ID / LEARNING_MCP_GITHUB_CLIENT_SECRET)가 설정되지 않았습니다.",
            )
        state = secrets.token_urlsafe(32)
        redirect_uri = f"{public_url}/auth/github/callback"
        url = github_client.authorize_url(gh_client_id, redirect_uri, state, scope="repo read:user")
        response = JSONResponse({"url": url})
        response.set_cookie(
            GITHUB_OAUTH_COOKIE,
            encode_github_oauth(state, time.time() + 600),
            httponly=True,
            secure=origin.scheme == "https",
            samesite="lax",
            max_age=600,
            path="/auth/github",
        )
        return response

    @app.get("/auth/github/callback")
    def github_oauth_callback(request: Request):
        flow = decode_github_oauth(request.cookies.get(GITHUB_OAUTH_COOKIE, ""))
        if flow:
            with sessions_lock:
                prune_revoked(used_oauth)
                if len(used_oauth) >= 2000:
                    used_oauth.clear()
                used_oauth[flow[2]] = flow[1]
        code = request.query_params.get("code", "")
        state = request.query_params.get("state", "")
        if (
            not github_oauth_enabled
            or not flow
            or flow[1] < time.time()
            or not code
            or len(code) > 2048
            or not secrets.compare_digest(flow[0], state)
            or request.query_params.get("error")
        ):
            response = RedirectResponse("/?github_error=oauth_incomplete", status_code=303)
        else:
            try:
                redirect_uri = f"{public_url}/auth/github/callback"
                token_data = github_client.exchange_oauth_code(gh_client_id, gh_client_secret, code, redirect_uri)
                user = github_client.get_user(token_data["access_token"])
                if not user.get("scopes") and token_data.get("scopes"):
                    user["scopes"] = token_data["scopes"]
                    user["has_private_scope"] = "repo" in token_data["scopes"]
                response = RedirectResponse("/?github_connected=1", status_code=303)
                response.set_cookie(
                    GITHUB_COOKIE,
                    encode_github(token_data["access_token"], user, auth_type="oauth"),
                    httponly=True,
                    secure=origin.scheme == "https",
                    samesite="lax",
                    max_age=2592000,
                    path="/",
                )
            except (CloudError, KeyError, TypeError, ValueError):
                response = RedirectResponse("/?github_error=oauth_failed", status_code=303)
        response.delete_cookie(
            GITHUB_OAUTH_COOKIE,
            path="/auth/github",
            secure=origin.scheme == "https",
            httponly=True,
            samesite="lax",
        )
        return response

    @app.post("/api/connections/github")
    def github_connect(request: Request, body: GitHubTokenInput):
        repo = repository(request)
        token = body.token.strip()
        user = github_client.get_user(token)
        persisted = repo.upsert_github_connection(user["id"], user["login"], "pat") is not None
        response = JSONResponse({
            "authenticated": True,
            "oauth_enabled": github_oauth_enabled,
            "auth_type": "pat",
            "account_login": user["login"],
            "account_url": user["html_url"],
            "scopes": user.get("scopes") or [],
            "private_repo_access": user.get("has_private_scope"),
            "persisted": persisted,
        })
        response.set_cookie(
            GITHUB_COOKIE,
            encode_github(token, user, auth_type="pat"),
            httponly=True,
            secure=origin.scheme == "https",
            samesite="strict",
            max_age=2592000,
            path="/",
        )
        return response

    @app.post("/api/connections/github/disconnect")
    def github_disconnect(request: Request):
        repo = repository(request)
        repo.delete_github_connection()
        response = JSONResponse({"authenticated": False})
        response.delete_cookie(GITHUB_COOKIE, path="/", secure=origin.scheme == "https",
                               httponly=True, samesite="strict")
        return response

    @app.get("/api/github/repositories")
    def github_repositories(request: Request, page: int = 1, q: str = ""):
        active_session(request)
        gh = decode_github(request.cookies.get(GITHUB_COOKIE))
        if not gh:
            raise HTTPException(401, "GitHub 계정을 먼저 연결해 주세요.")
        if page < 1 or len(q) > 100:
            raise HTTPException(400, "잘못된 검색 또는 페이지입니다.")
        return github_client.list_repositories(gh["t"], page=page, query=q)

    @app.post("/api/projects/connect-github")
    def github_connect_repo(request: Request, body: GitHubRepoLink):
        repo = repository(request)
        gh = decode_github(request.cookies.get(GITHUB_COOKIE))
        if not gh:
            raise HTTPException(401, "GitHub 계정을 먼저 연결해 주세요.")
        parsed = urlsplit(body.html_url)
        if parsed.scheme != "https" or parsed.hostname != "github.com":
            raise HTTPException(400, "올바른 GitHub 저장소 주소를 확인해 주세요.")
        normalized = normalize_remote(body.html_url)
        result = repo.connect_github_repository(
            project_id=body.project_id,
            repo={
                "id": body.repository_id,
                "name": body.full_name.split("/")[-1],
                "full_name": body.full_name,
                "html_url": body.html_url,
                "default_branch": body.default_branch,
                "private": body.private,
            },
            normalized_key=normalized,
        )
        return {"connected": True, "project": result["project"], "repository": result["repository"]}

    @app.get("/api/devices")
    def devices(request: Request):
        repo = repository(request)
        return {"items": repo.list_devices()}

    @app.post("/api/devices/register")
    def register_device(request: Request, body: DeviceRegisterInput):
        repo = repository(request)
        dev_id = (body.device_id or "").strip() or f"dev-{secrets.token_hex(8)}"
        roots: list[dict] = []
        if body.project_id and body.local_path and body.local_path.strip():
            roots.append({
                "project_id": body.project_id.strip(),
                "local_path": body.local_path.strip(),
                "path_exists": True,
            })
        persisted = repo.upsert_device_and_roots(dev_id, body.name.strip(), body.platform.strip(), roots)
        if not persisted:
            raise HTTPException(400, "Supabase에 202612010004_devices_and_github_sync.sql 마이그레이션을 먼저 적용해 주세요.")
        return {"registered": True, "device_id": dev_id}

    @app.post("/api/devices/{device_id}/remove")
    def remove_device(request: Request, device_id: str):
        if not device_id or len(device_id) > 120:
            raise HTTPException(400, "잘못된 기기 ID입니다.")
        repo = repository(request)
        repo.delete_device(device_id)
        return {"removed": True}

    def _project_github_full_name(repo, project_id: str) -> str:
        project = repo.get_record("projects", project_id)
        if project is None:
            raise HTTPException(404, "프로젝트를 찾을 수 없습니다.")
        linked = next((r for r in repo.list_project_repositories() if r.get("project_id") == project_id), None)
        if linked and linked.get("full_name"):
            return str(linked["full_name"])
        norm = normalize_remote(project.get("git_remote"))
        if norm.startswith("github.com/"):
            return norm[len("github.com/"):]
        raise HTTPException(400, "이 프로젝트에는 GitHub 저장소가 연결되어 있지 않습니다.")

    @app.get("/api/projects/{project_id}/github-activity")
    def project_github_activity(request: Request, project_id: str):
        if len(project_id) > 200:
            raise HTTPException(404, "프로젝트를 찾을 수 없습니다.")
        repo = repository(request)
        return {"items": repo.list_github_activities(project_id)}

    @app.post("/api/projects/{project_id}/sync-github")
    def project_sync_github(request: Request, project_id: str):
        if len(project_id) > 200:
            raise HTTPException(404, "프로젝트를 찾을 수 없습니다.")
        repo = repository(request)
        gh = decode_github(request.cookies.get(GITHUB_COOKIE))
        if not gh:
            raise HTTPException(401, "GitHub 계정을 먼저 연결해 주세요.")
        full_name = _project_github_full_name(repo, project_id)
        commits = github_client.list_commits(gh["t"], full_name, per_page=10)
        pulls = github_client.list_pull_requests(gh["t"], full_name, per_page=10)
        items = commits + pulls
        persisted = repo.upsert_github_activities(project_id, items)
        return {"synced": True, "full_name": full_name, "persisted": persisted, "items": items}

    return app


def main():
    import uvicorn
    parser = argparse.ArgumentParser(description="Learning MCP cloud dashboard")
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.env_file.is_file():
        load_env_file(args.env_file)
    origin = os.getenv("LEARNING_MCP_WEB_PUBLIC_URL", f"http://{args.host}:{args.port}")
    app = create_app(public_url=origin)
    uvicorn.run(app, host=args.host, port=args.port, access_log=False, proxy_headers=False)


if __name__ == "__main__":
    main()
