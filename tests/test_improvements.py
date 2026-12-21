from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from learning_mcp import jobs
from learning_mcp.cloud import CloudConnection
from learning_mcp.codex_usage import scan_incremental
from learning_mcp.db import Database
from learning_mcp.github import GitHubClient
from learning_mcp.obsidian import render_book_evidence_bundle
from learning_mcp.web.app import create_app
from learning_mcp.worker import _rate_limit_delay_seconds


class FakeAuth:
    def user(self, token: str):
        return {"id": "11111111-1111-4111-8111-111111111111", "email": "dev@example.com"}

    def sign_in(self, email: str, password: str):
        return {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600}


class FakeRepo:
    def __init__(self, settings):
        self.gh_conn = None

    def get_github_connection(self):
        return self.gh_conn

    def upsert_github_connection(self, github_user_id: int, account_login: str, auth_type: str = "oauth"):
        self.gh_conn = {"github_user_id": github_user_id, "account_login": account_login, "auth_type": auth_type}
        return self.gh_conn

    def get_record(self, table: str, record_id: str, *, device_id=None):
        if table == "features" and record_id == "F-1":
            return {"id": "F-1", "title": "OAuth", "goal": "Add GitHub OAuth", "project_id": "P-1"}
        return None

    def list_by_feature(self, table: str, feature_id: str, *, limit: int = 50, device_id=None):
        if table == "reviews":
            return [{"id": 1, "feature_id": feature_id, "summary": "OAuth done", "code_flow": "start -> callback"}]
        if table == "decisions":
            return [{"id": 2, "question": "PAT vs OAuth", "chosen_option": "OAuth", "reason": "One-click"}]
        return []

    def list_github_activities(self, project_id: str):
        return [{"kind": "commit", "title": "[abc1234] Add OAuth", "html_url": "https://github.com/o/r/commit/abc1234"}]


class FakeGitHub(GitHubClient):
    def exchange_oauth_code(self, client_id: str, client_secret: str, code: str, redirect_uri: str):
        if code != "valid-code":
            raise ValueError("bad code")
        return {"access_token": "gho_test_token_123456", "scopes": ["repo", "read:user"], "token_type": "bearer"}

    def get_user(self, token: str):
        return {
            "id": 42,
            "login": "octocat",
            "name": "Octocat",
            "html_url": "https://github.com/octocat",
            "scopes": ["repo", "read:user"],
            "has_private_scope": True,
        }


class ImprovementsTest(unittest.TestCase):
    def test_github_oauth_flow_and_state_protection(self):
        repo_holder: dict[str, FakeRepo] = {}

        def factory(settings):
            repo_holder.setdefault("repo", FakeRepo(settings))
            return repo_holder["repo"]

        app = create_app(
            CloudConnection("https://example.supabase.co", "sb_publishable_test"),
            public_url="http://127.0.0.1:8765",
            auth=FakeAuth(),
            repository_factory=factory,
            session_secret="test-secret-key",
            allowed_hosts=["127.0.0.1", "testserver"],
            github=FakeGitHub(),
            github_client_id="cid_123",
            github_client_secret="csec_456",
        )
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        headers = {"Origin": "http://127.0.0.1:8765", "X-Learning-Request": "1"}

        login = client.post("/api/auth/login", json={"email": "dev@example.com", "password": "pw"}, headers=headers)
        self.assertEqual(login.status_code, 200)

        start = client.post("/api/connections/github/oauth/start", json={}, headers=headers)
        self.assertEqual(start.status_code, 200)
        auth_url = start.json()["url"]
        self.assertIn("https://github.com/login/oauth/authorize", auth_url)
        self.assertIn("scope=repo+read%3Auser", auth_url)
        state = auth_url.split("state=")[1].split("&")[0]

        # Wrong state must fail cleanly
        bad_cb = client.get(f"/auth/github/callback?code=valid-code&state=wrong", follow_redirects=False)
        self.assertEqual(bad_cb.status_code, 303)
        self.assertIn("github_error=oauth_incomplete", bad_cb.headers["location"])

        # Re-start and succeed with valid state
        start2 = client.post("/api/connections/github/oauth/start", json={}, headers=headers)
        state2 = start2.json()["url"].split("state=")[1].split("&")[0]
        good_cb = client.get(f"/auth/github/callback?code=valid-code&state={state2}", follow_redirects=False)
        self.assertEqual(good_cb.status_code, 303)
        self.assertEqual(good_cb.headers["location"], "/?github_connected=1")

        status = client.get("/api/connections/github")
        self.assertEqual(status.status_code, 200)
        body = status.json()
        self.assertTrue(body["authenticated"])
        self.assertTrue(body["oauth_enabled"])
        self.assertEqual(body["auth_type"], "oauth")
        self.assertTrue(body["private_repo_access"])
        self.assertEqual(body["account_login"], "octocat")

    def test_github_repo_search_paginates_past_100_repos(self):
        client = GitHubClient()
        page1 = [
            {"id": i, "name": f"pub-{i}", "full_name": f"me/pub-{i}", "html_url": f"https://github.com/me/pub-{i}", "private": False}
            for i in range(1, 101)
        ]
        page2 = [
            {"id": 101, "name": "secret-project", "full_name": "me/secret-project", "html_url": "https://github.com/me/secret-project", "private": True}
        ]

        def fake_req(path: str, token: str):
            if "&page=1" in path or path.endswith("page=1"):
                return page1, {"link": '<https://api.github.com/user/repos?page=2>; rel="next"'}
            return page2, {}

        with patch.object(client, "_request", side_effect=fake_req):
            result = client.list_repositories("tok", query="secret")
        self.assertEqual(len(result["items"]), 1)
        self.assertEqual(result["items"][0]["full_name"], "me/secret-project")
        self.assertTrue(result["items"][0]["private"])

    def test_worker_rate_limit_delay_and_job_run_after(self):
        delay = _rate_limit_delay_seconds("RESOURCE_EXHAUSTED (code 429): Individual quota reached. Resets in 1h30m10s.")
        self.assertEqual(delay, 1 * 3600 + 30 * 60 + 10 + 30)
        self.assertIsNone(_rate_limit_delay_seconds("normal validation error"))

        with tempfile.TemporaryDirectory() as tmp:
            db = Database(Path(tmp) / "test.db")
            job_id = jobs.enqueue(db, "feature_review", {"feature_id": "F-1"})
            claimed = jobs.claim(db)
            self.assertIsNotNone(claimed)
            jobs.fail(db, job_id, "RESOURCE_EXHAUSTED (code 429)", delay_seconds=3600, preserve_retry=True)
            # Should not be claimed before run_after
            self.assertIsNone(jobs.claim(db))
            # Move run_after into the past and verify it becomes claimable
            with db.connect() as conn:
                conn.execute("UPDATE jobs SET run_after = '2000-01-01T00:00:00+00:00' WHERE id = ?", (job_id,))
            reclaimed = jobs.claim(db)
            self.assertIsNotNone(reclaimed)
            self.assertEqual(reclaimed["id"], job_id)

    def test_claude_code_session_jsonl_parser(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "claude-session.jsonl"
            lines = [
                json.dumps({
                    "type": "user",
                    "timestamp": "2026-12-12T10:00:00Z",
                    "message": {"role": "user", "content": "Fix the GitHub OAuth flow"},
                }),
                json.dumps({
                    "type": "assistant",
                    "timestamp": "2026-12-12T10:00:05Z",
                    "message": {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Implemented OAuth callback and tests."}],
                        "usage": {"input_tokens": 120, "cache_read_input_tokens": 40, "output_tokens": 80},
                    },
                }),
            ]
            log.write_text("\n".join(lines) + "\n", encoding="utf-8")
            usage, line_no, cursor, events = scan_incremental(log)
            self.assertEqual(line_no, 2)
            self.assertGreater(cursor, 0)
            self.assertEqual(usage["input_tokens"], 120)
            self.assertEqual(usage["cached_input_tokens"], 40)
            self.assertEqual(usage["output_tokens"], 80)
            self.assertEqual(usage["total_tokens"], 240)
            self.assertEqual(len(events), 2)
            self.assertEqual(events[0]["role"], "user")
            self.assertEqual(events[1]["role"], "assistant")

    def test_study_card_endpoint_and_book_evidence_bundle(self):
        app = create_app(
            CloudConnection("https://example.supabase.co", "sb_publishable_test"),
            public_url="http://127.0.0.1:8765",
            auth=FakeAuth(),
            repository_factory=FakeRepo,
            session_secret="test-secret-key",
            allowed_hosts=["127.0.0.1", "testserver"],
            github=FakeGitHub(),
        )
        client = TestClient(app, base_url="http://127.0.0.1:8765")
        headers = {"Origin": "http://127.0.0.1:8765", "X-Learning-Request": "1"}
        client.post("/api/auth/login", json={"email": "dev@example.com", "password": "pw"}, headers=headers)
        res = client.get("/api/features/F-1/study-card")
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual(body["feature"]["id"], "F-1")
        self.assertEqual(body["review"]["summary"], "OAuth done")
        self.assertEqual(len(body["decisions"]), 1)
        self.assertEqual(len(body["github_activities"]), 1)

        md = render_book_evidence_bundle(
            {
                "id": "F-1", "title": "OAuth 전환", "project_slug": "learning-mcp",
                "started_at": "2026-12-12T10:00:00Z", "finished_at": "2026-12-12T11:00:00Z",
                "baseline_commit": "aaaa1111", "end_commit": "bbbb2222",
                "goal": "GitHub OAuth 전환", "user_owned_scope": ["인증 정책"], "ai_allowed_scope": ["라우트 구현"],
            },
            {
                "summary": "PAT에서 OAuth로 전환", "code_flow": "start -> callback", "verified": False,
                "study_meta": {
                    "before_after_flow": "Before: PAT 수동 -> After: OAuth 원클릭",
                    "concepts": [{"name": "OAuth State CSRF", "intuition": "상태 토큰 검증", "code_location": "web/app.py", "known_lang_comparison": "ASWebAuthenticationSession"}],
                    "role_split": {"user_decided": ["OAuth 전환 결정"], "ai_generated": ["콜백 라우트"], "user_refined": ["SameSite 쿠키 이슈"]},
                    "unresolved_questions": ["GitHub App 전환 시점은?"],
                },
            },
            decisions=[{"id": 7, "question": "PAT vs OAuth", "chosen_option": "OAuth", "reason": "편의성", "decided_by": "human"}],
            source_files=["src/learning_mcp/web/app.py"],
        )
        self.assertIn("status: ready", md)
        self.assertIn("type: learning-book-evidence", md)
        self.assertIn("OAuth State CSRF", md)
        self.assertIn("ASWebAuthenticationSession", md)
        self.assertIn("decision:7", md)


if __name__ == "__main__":
    unittest.main()
