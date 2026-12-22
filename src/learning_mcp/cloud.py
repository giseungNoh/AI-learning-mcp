"""User-scoped Supabase migration and read access; never uses an admin key."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import UUID


TABLES = (
    "projects", "features", "decisions", "debug_attempts", "reviews", "concepts",
    "concept_occurrences", "daily_reviews", "pending_questions", "evidence", "events",
)
# Rows keyed by (owner_id, device_id, id): their ids are local sequences, so the same id on two
# devices names two different records. projects and concepts stay shared across devices.
DEVICE_SCOPED_TABLES = frozenset(TABLES) - {"projects", "concepts"}
_DEVICE_ID = re.compile(r"[A-Za-z0-9._-]{1,120}")


def _check_device_id(device_id: str, *, allow_legacy: bool = False) -> str:
    # 'legacy' marks rows synced before device scoping: readable, but no device may write as it.
    if (not isinstance(device_id, str) or not _DEVICE_ID.fullmatch(device_id)
            or (device_id == "legacy" and not allow_legacy)):
        raise ValueError("Invalid device id")
    return device_id


class CloudError(RuntimeError):
    """A sanitized error safe to display without HTTP bodies or credentials."""

    def __init__(self, message: str, status: int | None = None, code: str | None = None):
        super().__init__(message)
        self.status = status
        self.code = code


@dataclass(frozen=True)
class CloudConnection:
    url: str
    publishable_key: str = field(repr=False)

    def __post_init__(self) -> None:
        parsed = urlsplit(self.url)
        if (parsed.scheme != "https" or not parsed.hostname or parsed.username
                or parsed.password or parsed.query or parsed.fragment
                or parsed.path not in ("", "/")):
            raise ValueError("Supabase URL must be an HTTPS origin without credentials")
        if not self.publishable_key.startswith("sb_publishable_"):
            raise ValueError("Use a Supabase publishable key, never a secret/service-role key")

    @classmethod
    def from_env(cls) -> "CloudConnection":
        names = ("LEARNING_MCP_SUPABASE_URL", "LEARNING_MCP_SUPABASE_PUBLISHABLE_KEY")
        missing = [name for name in names if not os.getenv(name)]
        if missing:
            raise ValueError("Missing settings: " + ", ".join(missing))
        return cls(*(os.environ[name] for name in names))


@dataclass(frozen=True)
class CloudSettings(CloudConnection):
    access_token: str = field(repr=False)

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.access_token.strip() or any(c.isspace() for c in self.access_token):
            raise ValueError("A signed-in user's access token is required")

    @classmethod
    def from_env(cls) -> "CloudSettings":
        required = ("LEARNING_MCP_SUPABASE_URL", "LEARNING_MCP_SUPABASE_PUBLISHABLE_KEY",
                    "LEARNING_MCP_SUPABASE_ACCESS_TOKEN")
        missing = [key for key in required if not os.getenv(key)]
        if missing:
            raise ValueError("Missing settings: " + ", ".join(missing))
        return cls(*(os.environ[key] for key in required))


class _NoRedirect(HTTPRedirectHandler):
    # Do not forward Authorization/apikey headers to another origin.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class SupabaseRepository:
    """All reads/writes use the user's JWT and are subject to database RLS."""

    def __init__(self, settings: CloudSettings):
        self.settings = settings
        self._owner: str | None = None
        self._http = build_opener(_NoRedirect())

    def _request(self, path: str, data: Any = None, *, method: str | None = None,
                 extra_headers: dict[str, str] | None = None) -> Any:
        headers = {
            "apikey": self.settings.publishable_key,
            "Authorization": "Bearer " + self.settings.access_token,
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if extra_headers:
            headers.update(extra_headers)
        request = Request(
            self.settings.url.rstrip("/") + path,
            data=None if data is None else json.dumps(data, ensure_ascii=False).encode(),
            headers=headers,
            method=method or ("GET" if data is None else "POST"),
        )
        try:
            with self._http.open(request, timeout=30) as response:
                raw = response.read()
                return json.loads(raw) if raw else None
        except HTTPError as error:
            code = error.code
            error.close()
            detail = {401: "Sign in again", 403: "Access denied; check user policies",
                      404: "Apply the Learning MCP schema migration first",
                      409: "Existing data conflicts with this import"}.get(code, "Request failed")
            err_code = "supabase_forbidden" if code == 403 else None
            raise CloudError(f"Supabase HTTP {code}: {detail}", code, err_code) from None
        except (URLError, TimeoutError, OSError):
            raise CloudError("Supabase connection failed; no credentials were logged") from None
        except (ValueError, UnicodeError):
            raise CloudError("Supabase returned an invalid response") from None

    def current_user(self) -> str:
        # Verify with Auth; decoding a JWT locally is not identity verification.
        result = self._request("/auth/v1/user")
        try:
            self._owner = str(UUID(result["id"]))
        except (KeyError, TypeError, ValueError):
            raise CloudError("Supabase did not return a valid signed-in user") from None
        return self._owner

    def list_records(self, table: str, *, limit: int = 50, offset: int = 0,
                     project_id: str | None = None, recent: bool = False) -> list[dict]:
        if table not in TABLES:
            raise ValueError("Unsupported record type")
        if not 1 <= limit <= 100 or offset < 0:
            raise ValueError("Invalid page bounds")
        owner = self._owner or self.current_user()
        params = {"select": "*", "owner_id": f"eq.{owner}",
                  "order": "id.asc", "limit": limit, "offset": offset}
        if recent:
            date_field = {"features": "started_at", "projects": "updated_at",
                          "concepts": "last_seen_at"}.get(table, "created_at")
            params["order"] = f"{date_field}.desc,id.asc"
        if project_id is not None:
            if table not in ("features", "daily_reviews", "events", "pending_questions", "concept_occurrences"):
                raise ValueError("This record type has no project filter")
            params["project_id"] = "eq." + project_id
        query = urlencode(params)
        result = self._request(f"/rest/v1/learning_{table}?{query}")
        if not isinstance(result, list) or any(not isinstance(row, dict) for row in result):
            raise CloudError("Supabase returned invalid records")
        return result

    def get_record(self, table: str, record_id: str, *, device_id: str | None = None) -> dict | None:
        """Without device_id a device-scoped id may match several devices; the first is returned."""
        if table not in TABLES or not record_id or len(record_id) > 200:
            raise ValueError("Invalid record reference")
        owner = self._owner or self.current_user()
        params = {"select": "*", "owner_id": "eq." + owner, "id": "eq." + record_id, "limit": 1}
        if device_id is not None and table in DEVICE_SCOPED_TABLES:
            params["device_id"] = "eq." + _check_device_id(device_id, allow_legacy=True)
        params = urlencode(params)
        rows = self._request(f"/rest/v1/learning_{table}?{params}")
        if not isinstance(rows, list):
            raise CloudError("Supabase returned invalid records")
        return rows[0] if rows else None

    def list_by_feature(self, table: str, feature_id: str, *, limit: int = 50,
                        device_id: str | None = None) -> list[dict]:
        if table not in ("reviews", "decisions", "debug_attempts", "events", "concept_occurrences"):
            raise ValueError("Unsupported feature-linked table")
        if not feature_id or len(feature_id) > 200:
            return []
        owner = self._owner or self.current_user()
        params = {
            "select": "*",
            "owner_id": f"eq.{owner}",
            "feature_id": f"eq.{feature_id}",
            "order": "created_at.desc,id.desc",
            "limit": max(1, min(limit, 100)),
        }
        if device_id is not None:
            params["device_id"] = "eq." + _check_device_id(device_id, allow_legacy=True)
        try:
            result = self._request(f"/rest/v1/learning_{table}?{urlencode(params)}")
        except CloudError:
            return []
        return result if isinstance(result, list) else []

    def count_records(self, table: str, *, verified: bool = False) -> int:
        if table not in TABLES or (verified and table != "reviews"):
            raise ValueError("Invalid count query")
        owner = self._owner or self.current_user()
        params = {"select": "id", "owner_id": "eq." + owner, "limit": 0}
        if verified:
            params["verified"] = "eq.1"
        request = Request(self.settings.url.rstrip("/") + f"/rest/v1/learning_{table}?" + urlencode(params),
                          headers={"apikey": self.settings.publishable_key,
                                   "Authorization": "Bearer " + self.settings.access_token,
                                   "Prefer": "count=exact"})
        try:
            with self._http.open(request, timeout=20) as response:
                return int(response.headers["Content-Range"].rsplit("/", 1)[1])
        except HTTPError as error:
            status = error.code
            error.close()
            raise CloudError("기록 개수를 조회할 수 없습니다.", status) from None
        except (URLError, OSError, ValueError, TypeError, KeyError):
            raise CloudError("기록 개수를 조회할 수 없습니다.") from None

    def import_snapshot(self, tables: dict[str, list[dict]], device_id: str) -> dict:
        if set(tables) - set(TABLES):
            raise ValueError("Unsupported import table")
        if any(not isinstance(rows, list) or any(not isinstance(row, dict) or "owner_id" in row or "device_id" in row
               for row in rows) for rows in tables.values()):
            raise ValueError("Invalid import rows")
        _check_device_id(device_id)
        self.current_user()
        # One RPC means all tables commit or roll back together; never upsert over live data.
        result = self._request("/rest/v1/rpc/learning_import_snapshot",
                               {"p_tables": tables, "p_device_id": device_id})
        expected = {table: len(rows) for table, rows in tables.items()}
        if result != expected:
            raise CloudError("Import counts differ; check cloud state before retrying")
        return result

    def sync_snapshot(self, tables: dict[str, list[dict]], device_id: str) -> dict:
        if set(tables) - set(TABLES):
            raise ValueError("Unsupported sync table")
        if any(not isinstance(rows, list) or any(not isinstance(row, dict) or "owner_id" in row or "device_id" in row
               for row in rows) for rows in tables.values()):
            raise ValueError("Invalid sync rows")
        _check_device_id(device_id)
        self.current_user()
        result = self._request("/rest/v1/rpc/learning_sync_snapshot",
                               {"p_tables": tables, "p_device_id": device_id})
        expected = {table: len(rows) for table, rows in tables.items()}
        if result != expected:
            raise CloudError("Sync counts differ; check cloud state before retrying")
        return result

    def get_github_connection(self) -> dict | None:
        owner = self._owner or self.current_user()
        params = urlencode({"select": "host,account_id,account_login,auth_method,verified_at",
                            "owner_id": f"eq.{owner}", "host": "eq.github.com", "limit": 1})
        try:
            rows = self._request(f"/rest/v1/learning_github_connections?{params}")
        except CloudError as error:
            if error.status == 404:
                return None
            raise
        if not isinstance(rows, list):
            return None
        return rows[0] if rows else None

    def upsert_github_connection(self, account_id: int, account_login: str, auth_method: str = "pat") -> dict | None:
        from datetime import datetime, timezone
        owner = self._owner or self.current_user()
        now = datetime.now(timezone.utc).isoformat()
        payload = {
            "owner_id": owner,
            "host": "github.com",
            "account_id": int(account_id),
            "account_login": account_login,
            "auth_method": auth_method,
            "verified_at": now,
            "updated_at": now,
        }
        try:
            rows = self._request(
                "/rest/v1/learning_github_connections?on_conflict=owner_id,host",
                payload,
                extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            )
            return rows[0] if isinstance(rows, list) and rows else payload
        except CloudError as error:
            if error.status == 404:
                return None
            raise

    def delete_github_connection(self) -> None:
        owner = self._owner or self.current_user()
        params = urlencode({"owner_id": f"eq.{owner}", "host": "eq.github.com"})
        try:
            self._request(f"/rest/v1/learning_github_connections?{params}", method="DELETE")
        except CloudError as error:
            if error.status != 404:
                raise

    def list_project_repositories(self) -> list[dict]:
        owner = self._owner or self.current_user()
        params = urlencode({"select": "*", "owner_id": f"eq.{owner}"})
        try:
            rows = self._request(f"/rest/v1/learning_project_repositories?{params}")
            return rows if isinstance(rows, list) else []
        except CloudError as error:
            if error.status == 404:
                return []
            raise

    def connect_github_repository(self, *, project_id: str | None, repo: dict, normalized_key: str) -> dict:
        from datetime import datetime, timezone
        owner = self._owner or self.current_user()
        now = datetime.now(timezone.utc).isoformat()
        existing = self.list_records("projects", limit=100, offset=0)
        target = None
        if project_id:
            target = next((p for p in existing if p["id"] == project_id), None)
            if target is None:
                raise CloudError("연결할 프로젝트를 찾을 수 없습니다.", 404)
        else:
            from .github import normalize_remote
            for item in existing:
                repo_key = str(item.get("repository_key") or "").removeprefix("remote:")
                if normalize_remote(repo_key) == normalized_key:
                    target = item
                    break
                if normalize_remote(item.get("git_remote")) == normalized_key:
                    target = item
                    break

        if target is None:
            new_id = f"P-gh-{repo['id']}"
            project_payload = {
                "owner_id": owner,
                "id": new_id,
                "name": str(repo["name"]),
                "repository_key": normalized_key,
                "git_remote": str(repo["html_url"]),
                "created_at": now,
                "updated_at": now,
            }
            created = self._request(
                "/rest/v1/learning_projects?on_conflict=owner_id,id",
                project_payload,
                extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            )
            target = created[0] if isinstance(created, list) and created else project_payload
        else:
            params = urlencode({"owner_id": f"eq.{owner}", "id": f"eq.{target['id']}"})
            updated = self._request(
                f"/rest/v1/learning_projects?{params}",
                {"git_remote": str(repo["html_url"]), "repository_key": normalized_key, "updated_at": now},
                method="PATCH",
                extra_headers={"Prefer": "return=representation"},
            )
            if isinstance(updated, list) and updated:
                target = updated[0]

        repo_payload = {
            "owner_id": owner,
            "project_id": target["id"],
            "host": "github.com",
            "repository_id": str(repo["id"]),
            "full_name": str(repo["full_name"]),
            "html_url": str(repo["html_url"]),
            "default_branch": str(repo.get("default_branch") or "main"),
            "is_private": bool(repo.get("private")),
            "connected_at": now,
        }
        try:
            # Remove any stale link holding the same (owner_id, host, repository_id) on a different project_id
            # so PostgREST on_conflict=owner_id,project_id does not fail with 409 on the secondary unique key.
            stale_params = urlencode({
                "owner_id": f"eq.{owner}",
                "host": "eq.github.com",
                "repository_id": f"eq.{repo['id']}",
                "project_id": f"neq.{target['id']}",
            })
            self._request(
                f"/rest/v1/learning_project_repositories?{stale_params}",
                method="DELETE",
                extra_headers={"Prefer": "return=minimal"},
            )
            self._request(
                "/rest/v1/learning_project_repositories?on_conflict=owner_id,project_id",
                repo_payload,
                extra_headers={"Prefer": "resolution=merge-duplicates,return=representation"},
            )
        except CloudError as error:
            if error.status != 404:
                raise
        return {"project": target, "repository": repo_payload}

    def upsert_device_and_roots(self, device_id: str, name: str, platform_name: str,
                                roots: list[dict[str, Any]]) -> bool:
        from datetime import datetime, timezone
        owner = self._owner or self.current_user()
        now = datetime.now(timezone.utc).isoformat()
        try:
            self._request(
                "/rest/v1/learning_devices?on_conflict=owner_id,id",
                {"owner_id": owner, "id": device_id, "name": name, "platform": platform_name, "last_seen_at": now},
                extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
            )
            for root in roots:
                self._request(
                    "/rest/v1/learning_device_project_roots?on_conflict=owner_id,device_id,project_id",
                    {
                        "owner_id": owner,
                        "device_id": device_id,
                        "project_id": str(root["project_id"]),
                        "local_path": str(root["local_path"]),
                        "obsidian_vault": root.get("obsidian_vault"),
                        "path_exists": bool(root.get("path_exists", True)),
                        "checked_at": now,
                    },
                    extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
                )
            return True
        except CloudError as error:
            if error.status == 404:
                return False
            raise

    def list_devices(self) -> list[dict]:
        owner = self._owner or self.current_user()
        try:
            devices = self._request(
                "/rest/v1/learning_devices?" + urlencode({"select": "*", "owner_id": f"eq.{owner}", "order": "last_seen_at.desc"})
            )
            roots = self._request(
                "/rest/v1/learning_device_project_roots?" + urlencode({"select": "*", "owner_id": f"eq.{owner}"})
            )
        except CloudError as error:
            if error.status == 404:
                return []
            raise
        if not isinstance(devices, list):
            return []
        roots_by_device: dict[str, list[dict]] = {}
        for r in (roots if isinstance(roots, list) else []):
            roots_by_device.setdefault(str(r.get("device_id", "")), []).append(r)
        for d in devices:
            d["roots"] = roots_by_device.get(str(d.get("id", "")), [])
        return devices

    def delete_device(self, device_id: str) -> None:
        owner = self._owner or self.current_user()
        try:
            self._request(
                "/rest/v1/learning_devices?" + urlencode({"owner_id": f"eq.{owner}", "id": f"eq.{device_id}"}),
                method="DELETE",
            )
        except CloudError as error:
            if error.status != 404:
                raise

    def upsert_github_activities(self, project_id: str, items: list[dict[str, Any]]) -> bool:
        from datetime import datetime, timezone
        owner = self._owner or self.current_user()
        now = datetime.now(timezone.utc).isoformat()
        if not items:
            return True
        payload = [
            {
                "owner_id": owner,
                "project_id": project_id,
                "kind": str(item["kind"]),
                "external_id": str(item["external_id"]),
                "title": str(item["title"]),
                "author": item.get("author") or None,
                "html_url": str(item["html_url"]),
                "occurred_at": str(item.get("occurred_at") or now),
                "synced_at": now,
            }
            for item in items
        ]
        try:
            self._request(
                "/rest/v1/learning_github_activities?on_conflict=owner_id,project_id,kind,external_id",
                payload,
                extra_headers={"Prefer": "resolution=merge-duplicates,return=minimal"},
            )
            return True
        except CloudError as error:
            if error.status == 404:
                return False
            raise

    def list_github_activities(self, project_id: str, *, limit: int = 20) -> list[dict]:
        owner = self._owner or self.current_user()
        params = urlencode({
            "select": "*",
            "owner_id": f"eq.{owner}",
            "project_id": f"eq.{project_id}",
            "order": "occurred_at.desc",
            "limit": max(1, min(limit, 50)),
        })
        try:
            rows = self._request(f"/rest/v1/learning_github_activities?{params}")
            return rows if isinstance(rows, list) else []
        except CloudError as error:
            if error.status == 404:
                return []
            raise


def load_env_file(path) -> None:
    """Read explicit dotenv settings without shell evaluation or overriding the process."""
    from pathlib import Path
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, separator, value = line.partition("=")
        name = name.strip()
        if not separator or not name.startswith("LEARNING_MCP_") or not name.replace("_", "").isalnum():
            raise ValueError("Invalid Learning MCP environment file")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(name, value)


class SupabaseAuth:
    """Password auth against the existing project's settings, without administrative access."""

    def __init__(self, connection: CloudConnection):
        self.connection = connection
        self._http = build_opener(_NoRedirect())

    def request(self, path: str, body: Any = None, token: str | None = None) -> Any:
        headers = {"apikey": self.connection.publishable_key, "Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        request = Request(self.connection.url.rstrip("/") + "/auth/v1" + path,
                          data=None if body is None else json.dumps(body).encode(), headers=headers,
                          method="GET" if body is None else "POST")
        try:
            with self._http.open(request, timeout=20) as response:
                return json.load(response)
        except HTTPError as error:
            status = error.code
            # Preserve only known diagnostic codes, never provider messages or submitted data.
            known_codes = {"email_address_not_authorized", "over_email_send_rate_limit",
                           "over_request_rate_limit", "email_not_confirmed", "signup_disabled",
                           "email_provider_disabled", "email_address_invalid", "weak_password",
                           "invalid_credentials", "user_banned", "captcha_failed", "captcha_required"}
            code = None
            try:
                payload = json.loads(error.read(4096))
                candidate = payload.get("error_code") or payload.get("code")
                if candidate in known_codes:
                    code = candidate
            except (ValueError, TypeError, AttributeError, OSError):
                pass
            error.close()
            raise CloudError("Supabase 인증 요청에 실패했습니다.", status, code) from None
        except (URLError, OSError, ValueError):
            raise CloudError("Supabase에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.") from None

    def sign_in(self, email: str, password: str) -> dict:
        return self.request("/token?grant_type=password", {"email": email, "password": password})

    def sign_up(self, email: str, password: str) -> dict:
        return self.request("/signup", {"email": email, "password": password})

    def refresh(self, refresh_token: str) -> dict:
        return self.request("/token?grant_type=refresh_token", {"refresh_token": refresh_token})

    def exchange_code(self, code: str, verifier: str) -> dict:
        return self.request("/token?grant_type=pkce", {"auth_code": code, "code_verifier": verifier})

    def user(self, access_token: str) -> dict:
        return self.request("/user", token=access_token)


class CloudSessionStore:
    """Manage a user's local Supabase session file (0600) for CLI and background sync."""

    def __init__(self, path=None):
        from pathlib import Path
        default = Path(os.getenv("LEARNING_MCP_CLOUD_SESSION", Path.home() / ".config" / "learning-mcp" / "session.json"))
        self.path = Path(path) if path is not None else default

    def save(self, connection: CloudConnection, auth_data: dict) -> CloudSettings:
        import time
        token = str(auth_data["access_token"])
        refresh = str(auth_data["refresh_token"])
        ttl = max(60, int(auth_data.get("expires_in", 3600)))
        payload = {
            "url": connection.url,
            "publishable_key": connection.publishable_key,
            "access_token": token,
            "refresh_token": refresh,
            "expires_at": time.time() + ttl,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        os.replace(tmp, self.path)
        return CloudSettings(connection.url, connection.publishable_key, token)

    def clear(self) -> None:
        try:
            self.path.unlink()
        except FileNotFoundError:
            pass

    def load_settings(self) -> CloudSettings | None:
        import time
        if os.getenv("LEARNING_MCP_SUPABASE_ACCESS_TOKEN"):
            return CloudSettings.from_env()
        try:
            if not self.path.is_file():
                return None
            data = json.loads(self.path.read_text(encoding="utf-8"))
            conn = CloudConnection(str(data["url"]), str(data["publishable_key"]))
            token = str(data["access_token"])
            refresh = str(data["refresh_token"])
            expires_at = float(data.get("expires_at", 0))
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if expires_at <= time.time() + 60:
            refreshed = SupabaseAuth(conn).refresh(refresh)
            return self.save(conn, refreshed)
        return CloudSettings(conn.url, conn.publishable_key, token)


def get_or_create_device_id(path=None) -> str:
    """Return a persistent local device identifier stored with 0600 permissions."""
    from pathlib import Path
    import secrets
    target = Path(path) if path is not None else Path(
        os.getenv("LEARNING_MCP_DEVICE_ID_FILE", Path.home() / ".config" / "learning-mcp" / "device_id")
    )
    if target.is_file():
        existing = target.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    device_id = f"dev-{secrets.token_hex(8)}"
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(device_id + "\n")
    return device_id
