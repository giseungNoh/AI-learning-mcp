"""User-scoped GitHub REST API client; never logs or exposes tokens."""

from __future__ import annotations

import json
import re
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .cloud import CloudError


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_SSH_REMOTE_RE = re.compile(r"^(?:ssh://)?git@([^:/]+)[:/](.+?)(?:\.git)?/?$", re.IGNORECASE)


def normalize_remote(url: str | None) -> str:
    """Normalize SSH/HTTPS GitHub remote URLs into 'host/owner/repo'."""
    raw = (url or "").strip()
    if not raw:
        return ""
    ssh_match = _SSH_REMOTE_RE.match(raw)
    if ssh_match:
        host = ssh_match.group(1).lower()
        path = ssh_match.group(2).strip("/").lower()
        return f"{host}/{path}" if path else ""
    parsed = urlsplit(raw)
    if parsed.scheme in ("http", "https") and parsed.hostname:
        path = parsed.path.strip("/")
        if path.lower().endswith(".git"):
            path = path[:-4]
        return f"{parsed.hostname.lower()}/{path.lower()}" if path else ""
    return raw.lower()


class GitHubClient:
    """Minimal GitHub REST API v3 client using per-user tokens."""

    def __init__(self, api_base: str = "https://api.github.com"):
        self.api_base = api_base.rstrip("/")
        self._http = build_opener(_NoRedirect())

    def _request(self, path: str, token: str) -> tuple[Any, dict[str, str]]:
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "Learning-MCP",
        }
        request = Request(self.api_base + path, headers=headers, method="GET")
        try:
            with self._http.open(request, timeout=20) as response:
                data = json.load(response)
                resp_headers = {k.lower(): v for k, v in response.headers.items()}
                return data, resp_headers
        except HTTPError as error:
            status = error.code
            remaining = error.headers.get("X-RateLimit-Remaining", "") if error.headers else ""
            error.close()
            if status == 401:
                raise CloudError("GitHub 토큰이 유효하지 않거나 만료되었습니다.", 401, "github_unauthorized") from None
            if status == 403 and remaining == "0":
                raise CloudError("GitHub API 요청 한도에 도달했습니다. 잠시 후 다시 시도해 주세요.", 429, "github_rate_limit") from None
            if status == 403:
                raise CloudError("GitHub 저장소 접근 권한이 부족합니다.", 403, "github_forbidden") from None
            raise CloudError("GitHub 요청을 처리하지 못했습니다.", status, "github_error") from None
        except (URLError, OSError, ValueError):
            raise CloudError("GitHub에 연결할 수 없습니다. 잠시 후 다시 시도해 주세요.", 502, "github_network") from None

    def get_user(self, token: str) -> dict[str, Any]:
        data, _ = self._request("/user", token)
        if not isinstance(data, dict) or not data.get("id") or not data.get("login"):
            raise CloudError("GitHub 계정 정보를 확인할 수 없습니다.", 502, "github_invalid_user")
        return {
            "id": int(data["id"]),
            "login": str(data["login"]),
            "name": str(data.get("name") or data["login"]),
            "html_url": str(data.get("html_url") or f"https://github.com/{data['login']}"),
        }

    def list_repositories(self, token: str, *, page: int = 1, per_page: int = 20, query: str = "") -> dict[str, Any]:
        page = max(1, page)
        per_page = max(1, min(per_page, 50))
        q = query.strip().lower()
        if q:
            params = urlencode({
                "sort": "updated",
                "direction": "desc",
                "per_page": 100,
                "page": 1,
                "affiliation": "owner,collaborator,organization_member",
            })
            rows, _ = self._request(f"/user/repos?{params}", token)
            if not isinstance(rows, list):
                raise CloudError("GitHub 저장소 목록을 확인할 수 없습니다.", 502)
            filtered = [r for r in rows if isinstance(r, dict) and q in str(r.get("full_name", "")).lower()]
            start = (page - 1) * per_page
            chunk = filtered[start:start + per_page]
            has_next = start + per_page < len(filtered)
        else:
            params = urlencode({
                "sort": "updated",
                "direction": "desc",
                "per_page": per_page,
                "page": page,
                "affiliation": "owner,collaborator,organization_member",
            })
            rows, headers = self._request(f"/user/repos?{params}", token)
            if not isinstance(rows, list):
                raise CloudError("GitHub 저장소 목록을 확인할 수 없습니다.", 502)
            chunk = rows
            has_next = 'rel="next"' in headers.get("link", "") or len(chunk) == per_page
        items = [
            {
                "id": int(repo["id"]),
                "name": str(repo["name"]),
                "full_name": str(repo["full_name"]),
                "html_url": str(repo["html_url"]),
                "default_branch": str(repo.get("default_branch") or "main"),
                "private": bool(repo.get("private")),
            }
            for repo in chunk
            if isinstance(repo, dict) and repo.get("id") and repo.get("full_name")
        ]
        return {"items": items, "page": page, "has_next": has_next}

    @staticmethod
    def _validate_full_name(full_name: str) -> str:
        cleaned = full_name.strip().strip("/")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", cleaned):
            raise ValueError("Invalid GitHub repository full_name")
        return cleaned

    def list_commits(self, token: str, full_name: str, *, per_page: int = 10) -> list[dict[str, Any]]:
        repo_name = self._validate_full_name(full_name)
        per_page = max(1, min(per_page, 30))
        rows, _ = self._request(f"/repos/{repo_name}/commits?per_page={per_page}", token)
        if not isinstance(rows, list):
            return []
        items: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("sha"):
                continue
            commit = row.get("commit") or {}
            author_info = commit.get("author") or {}
            message = str(commit.get("message") or "").splitlines()[0].strip() or str(row["sha"])[:7]
            items.append({
                "kind": "commit",
                "external_id": str(row["sha"])[:40],
                "title": f"[{str(row['sha'])[:7]}] {message[:180]}",
                "author": str((row.get("author") or {}).get("login") or author_info.get("name") or ""),
                "html_url": str(row.get("html_url") or f"https://github.com/{repo_name}/commit/{row['sha']}"),
                "occurred_at": str(author_info.get("date") or ""),
            })
        return items

    def list_pull_requests(self, token: str, full_name: str, *, per_page: int = 10) -> list[dict[str, Any]]:
        repo_name = self._validate_full_name(full_name)
        per_page = max(1, min(per_page, 30))
        params = urlencode({"state": "all", "sort": "updated", "direction": "desc", "per_page": per_page})
        rows, _ = self._request(f"/repos/{repo_name}/pulls?{params}", token)
        if not isinstance(rows, list):
            return []
        items: list[dict[str, Any]] = []
        for row in rows:
            if not isinstance(row, dict) or not row.get("number"):
                continue
            state_label = "merged" if row.get("merged_at") else str(row.get("state") or "open")
            items.append({
                "kind": "pull_request",
                "external_id": str(row["number"]),
                "title": f"PR #{row['number']} ({state_label}): {str(row.get('title') or '').strip()[:160]}",
                "author": str((row.get("user") or {}).get("login") or ""),
                "html_url": str(row.get("html_url") or f"https://github.com/{repo_name}/pull/{row['number']}"),
                "occurred_at": str(row.get("updated_at") or row.get("created_at") or ""),
            })
        return items
