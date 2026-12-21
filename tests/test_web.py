from __future__ import annotations

import unittest
import base64
import hashlib
import time
from urllib.parse import parse_qs, urlsplit
from unittest.mock import Mock, patch

from fastapi.testclient import TestClient

from learning_mcp.cloud import CloudConnection, CloudError
from learning_mcp.github import normalize_remote
from learning_mcp.web.app import create_app


OWNER = "00000000-0000-0000-0000-000000000001"
CONNECTION = CloudConnection("https://example.supabase.co", "sb_publishable_test")
HEADERS = {"Origin": "http://testserver", "X-Learning-Request": "1"}


class WebTests(unittest.TestCase):
    def setUp(self):
        self.auth = Mock()
        self.auth.sign_in.return_value = {"access_token": "private-access", "refresh_token": "private-refresh", "expires_in": 3600}
        self.auth.user.return_value = {"id": OWNER, "email": "learner@example.com"}
        self.repo = Mock()
        self.repo.count_records.side_effect = [2, 3, 1]
        self.repo.list_records.return_value = []
        self.repo.get_github_connection.return_value = None
        self.repo.list_devices.return_value = []
        self.factory = Mock(return_value=self.repo)
        self.github = Mock()
        self.client = TestClient(create_app(CONNECTION, public_url="http://testserver", auth=self.auth,
                                            repository_factory=self.factory, github=self.github))

    def login(self):
        return self.client.post('/api/auth/login', headers=HEADERS,
                                json={"email": "learner@example.com", "password": "private-password"})

    def test_app_shell_and_unauthenticated_access(self):
        response = self.client.get('/')
        self.assertEqual(response.status_code, 200)
        self.assertIn('Learning MCP', response.text)
        self.assertIn("frame-ancestors 'none'", response.headers['Content-Security-Policy'])
        self.assertEqual(self.client.get('/api/session').json(), {"authenticated": False})
        for path in ('/api/projects', '/api/records', '/api/overview', '/api/settings'):
            self.assertEqual(self.client.get(path).status_code, 401)
        self.assertFalse(self.factory.called)

    def test_login_cookie_and_ownership_are_server_side(self):
        response = self.login()
        self.assertEqual(response.status_code, 200)
        cookie = response.headers['set-cookie']
        self.assertIn('HttpOnly', cookie)
        self.assertIn('SameSite=strict', cookie)
        for secret in ('private-access', 'private-refresh', 'private-password'):
            self.assertNotIn(secret, response.text + cookie)
        self.assertEqual(self.client.get('/api/session').json()['email'], 'learner@example.com')
        self.assertEqual(self.client.get('/api/overview').json(), {'projects': 2, 'features': 3, 'verified_reviews': 1})
        self.assertEqual(self.repo._owner, OWNER)
        self.assertEqual(self.factory.call_args.args[0].access_token, 'private-access')

    def test_cross_origin_and_missing_csrf_header_are_rejected(self):
        body = {'email': 'learner@example.com', 'password': 'private-password'}
        for headers in ({}, {'Origin': 'http://evil.example', 'X-Learning-Request': '1'}, {'Origin': 'http://testserver'}):
            self.assertEqual(self.client.post('/api/auth/login', headers=headers, json=body).status_code, 403)
        self.assertFalse(self.auth.sign_in.called)

    def test_bad_input_does_not_echo_password_or_provider_errors(self):
        response = self.client.post('/api/auth/login', headers=HEADERS,
                                    json={'email': 'me@example.com', 'password': 'x' * 300})
        self.assertEqual(response.status_code, 422)
        self.assertNotIn('xxx', response.text)
        self.auth.sign_in.side_effect = CloudError('token=private-server-message', 400)
        response = self.login()
        self.assertEqual(response.status_code, 401)
        self.assertNotIn('private-server-message', response.text)

    def test_logout_invalidates_previous_session(self):
        self.login()
        old = self.client.cookies.get('learning_session')
        self.assertEqual(self.client.post('/api/auth/logout', headers=HEADERS, json={}).status_code, 200)
        self.assertEqual(self.client.get('/api/projects').status_code, 401)
        self.client.cookies.set('learning_session', old)
        self.assertEqual(self.client.get('/api/projects').status_code, 401)

    def test_invalid_credentials_is_separate_from_email_confirmation(self):
        self.auth.sign_in.side_effect = CloudError('private provider body', 400, 'invalid_credentials')
        response = self.login()
        self.assertEqual(response.status_code, 401)
        self.assertIn('[invalid_credentials]', response.json()['detail'])
        self.assertNotIn('이메일 인증 여부', response.json()['detail'])
        self.assertNotIn('private', response.text)

    def test_signup_confirmation_does_not_claim_authentication(self):
        self.auth.sign_up.return_value = {'user': {'id': OWNER}}
        response = self.client.post('/api/auth/signup', headers=HEADERS,
                                    json={'email': 'new@example.com', 'password': 'private-password'})
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()['authenticated'])
        self.assertNotIn('set-cookie', response.headers)
        self.assertEqual(self.client.get('/api/projects').status_code, 401)

    def test_email_delivery_failures_have_specific_safe_instructions(self):
        for code, expected, status in (
                ('email_address_not_authorized', 'Custom SMTP', 400),
                ('over_email_send_rate_limit', '발송 한도', 429),
                ('signup_disabled', '신규 가입', 400)):
            self.auth.sign_up.side_effect = CloudError('private provider body', status, code)
            response = self.client.post('/api/auth/signup', headers=HEADERS,
                                        json={'email': 'new@example.com', 'password': 'private-password'})
            self.assertEqual(response.status_code, status)
            self.assertIn(expected, response.json()['detail'])
            self.assertIn(code, response.json()['detail'])
            self.assertNotIn('private', response.text)
            self.assertNotIn('set-cookie', response.headers)

    def test_invalid_filters_and_record_not_found(self):
        self.login()
        self.assertEqual(self.client.get('/api/records?kind=secrets').status_code, 400)
        self.assertEqual(self.client.get('/api/records?offset=-1').status_code, 400)
        self.assertEqual(self.client.get('/api/projects?offset=-1').status_code, 400)
        self.assertEqual(self.client.get('/api/records?kind=reviews&project_id=P-one').status_code, 400)
        self.client.get('/api/records?kind=features&project_id=P-one')
        self.assertEqual(self.repo.list_records.call_args.kwargs['project_id'], 'P-one')
        self.repo.get_record.return_value = None
        self.assertEqual(self.client.get('/api/records/features/F-missing').status_code, 404)

    def test_timeline_merges_kinds_newest_first_with_tags(self):
        self.login()
        rows = {
            'features': [
                {'id': 'F-1', 'device_id': 'dev-a', 'title': 'A 기능', 'goal': 'g', 'project_id': 'P-1',
                 'project_name': 'Alpha', 'status': 'completed', 'started_at': '2026-12-01T00:00:00Z'},
                {'id': 'F-1', 'device_id': 'dev-b', 'title': 'B 기능', 'goal': 'g', 'project_id': 'P-2',
                 'project_name': 'Beta', 'status': 'active', 'started_at': '2026-12-03T00:00:00Z'}],
            'reviews': [
                {'id': 1, 'device_id': 'dev-a', 'feature_id': 'F-1', 'summary': '요약', 'verified': 0,
                 'created_at': '2026-12-02T00:00:00Z',
                 'study_meta_json': '{"tags": ["동적 계획법", "자막"], "concepts": [{"name": "무시"}]}'}],
            'decisions': [
                {'id': 5, 'device_id': 'dev-b', 'feature_id': 'F-1', 'question': '어떤 저장소?',
                 'chosen_option': 'Supabase', 'created_at': '2026-12-04T00:00:00Z'}],
        }
        self.repo.list_records.side_effect = lambda kind, **kwargs: rows.get(kind, [])
        items = self.client.get('/api/timeline').json()['items']
        self.assertEqual([(i['kind'], i['device_id']) for i in items],
                         [('decisions', 'dev-b'), ('features', 'dev-b'), ('reviews', 'dev-a'), ('features', 'dev-a')])
        # Same feature id on two devices: tags and project follow the matching device only.
        self.assertEqual(items[3]['tags'], ['동적 계획법', '자막'])
        self.assertEqual(items[1]['tags'], [])
        self.assertEqual(items[0]['project_name'], 'Beta')
        self.assertEqual(items[2]['title'], 'A 기능')

    def test_study_card_reads_children_from_the_features_device(self):
        self.login()
        self.repo.get_record.return_value = {'id': 'F-1', 'device_id': 'dev-b', 'project_id': None}
        self.repo.list_by_feature.return_value = []
        response = self.client.get('/api/features/F-1/study-card?device_id=dev-b')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.repo.get_record.call_args.kwargs['device_id'], 'dev-b')
        for call in self.repo.list_by_feature.call_args_list:
            self.assertEqual(call.kwargs['device_id'], 'dev-b')
        self.repo.get_record.side_effect = ValueError('Invalid device id')
        self.assertEqual(self.client.get('/api/features/F-1/study-card?device_id=bad%20id').status_code, 404)
        self.assertEqual(self.client.get('/api/records/features/F-1?device_id=bad%20id').status_code, 404)

    def test_rate_limit_and_session_refresh(self):
        self.auth.sign_in.return_value['expires_in'] = 1
        self.login()
        self.auth.refresh.return_value = {"access_token": "refreshed-access", "refresh_token": "new-refresh", "expires_in": 3600}
        self.client.get('/api/projects')
        self.auth.refresh.assert_called_once_with('private-refresh')
        self.assertEqual(self.factory.call_args.args[0].access_token, 'refreshed-access')
        self.auth.sign_in.side_effect = CloudError('wrong login', 400)
        for _ in range(9):
            self.login()
        self.assertEqual(self.login().status_code, 429)

    def test_refresh_identity_mismatch_invalidates_session(self):
        self.auth.sign_in.return_value['expires_in'] = 1
        self.login()
        self.auth.refresh.return_value = {"access_token": "other-access", "refresh_token": "new-refresh"}
        self.auth.user.return_value = {'id': '00000000-0000-0000-0000-000000000002'}
        self.assertEqual(self.client.get('/api/projects').status_code, 401)
        self.assertFalse(self.factory.called)

    def test_https_cookie_and_remote_http_rejection(self):
        with self.assertRaises(ValueError):
            create_app(CONNECTION, public_url='http://public.example')
        secure = TestClient(create_app(CONNECTION, public_url='https://app.example', auth=self.auth), base_url='https://app.example')
        result = secure.post('/api/auth/login', headers={'Origin': 'https://app.example', 'X-Learning-Request': '1'},
                              json={'email': 'learner@example.com', 'password': 'private-password'})
        self.assertIn('Secure', result.headers['set-cookie'])

    def test_google_pkce_roundtrip_and_replay_rejection(self):
        self.auth.request.return_value = {'external': {'google': True}}
        self.auth.exchange_code.return_value = self.auth.sign_in.return_value
        result = self.client.post('/api/auth/google', json={}, headers=HEADERS)
        self.assertEqual(result.status_code, 200)
        params = parse_qs(urlsplit(result.json()['url']).query)
        self.assertEqual(params['provider'], ['google'])
        self.assertEqual(params['code_challenge_method'], ['s256'])
        self.assertEqual(params['redirect_to'], ['http://testserver/auth/callback'])
        self.assertIn('SameSite=lax', result.headers['set-cookie'])
        self.assertIn('HttpOnly', result.headers['set-cookie'])
        callback = self.client.get('/auth/callback?code=provider-code', follow_redirects=False)
        self.assertEqual(callback.status_code, 303)
        self.assertEqual(callback.headers['location'], '/')
        code, verifier = self.auth.exchange_code.call_args.args
        expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
        self.assertEqual(code, 'provider-code')
        self.assertEqual(params['code_challenge'], [expected])
        self.assertNotIn(verifier, result.text + callback.text)
        self.assertNotIn('private-access', callback.text + str(callback.headers))
        self.assertTrue(self.client.get('/api/session').json()['authenticated'])
        replay = self.client.get('/auth/callback?code=provider-code', follow_redirects=False)
        self.assertIn('oauth_incomplete', replay.headers['location'])
        self.assertEqual(self.auth.exchange_code.call_count, 1)

    def test_google_wrong_browser_expiry_and_errors_do_not_create_sessions(self):
        self.auth.request.return_value = {'external': {'google': True}}
        missing = self.client.get('/auth/callback?code=stolen-code', follow_redirects=False)
        self.assertIn('oauth_incomplete', missing.headers['location'])
        self.assertFalse(self.auth.exchange_code.called)
        self.client.post('/api/auth/google', json={}, headers=HEADERS)
        with patch('learning_mcp.web.app.time.time', return_value=time.time() + 601):
            expired = self.client.get('/auth/callback?code=expired-code', follow_redirects=False)
        self.assertIn('oauth_incomplete', expired.headers['location'])
        self.assertFalse(self.auth.exchange_code.called)
        self.client.post('/api/auth/google', json={}, headers=HEADERS)
        self.auth.exchange_code.side_effect = CloudError('private provider error with secret')
        failed = self.client.get('/auth/callback?code=private-code', follow_redirects=False)
        self.assertIn('oauth_failed', failed.headers['location'])
        self.assertNotIn('private', failed.text + str(failed.headers))
        self.assertFalse(self.client.get('/api/session').json()['authenticated'])

    def test_google_start_requires_csrf_and_enabled_provider(self):
        denied = self.client.post('/api/auth/google', json={})
        self.assertEqual(denied.status_code, 403)
        self.assertFalse(self.auth.request.called)
        self.auth.request.return_value = {'external': {'google': False}}
        disabled = self.client.post('/api/auth/google', json={}, headers=HEADERS)
        self.assertEqual(disabled.status_code, 400)
        self.assertNotIn('set-cookie', disabled.headers)

    def test_stateless_cookie_works_across_instances_and_updates_on_refresh(self):
        app_a = create_app(CONNECTION, public_url='https://app.example', auth=self.auth,
                           repository_factory=self.factory, session_secret='shared-vercel-secret')
        app_b = create_app(CONNECTION, public_url='https://app.example', auth=self.auth,
                           repository_factory=self.factory, session_secret='shared-vercel-secret')
        client_a = TestClient(app_a, base_url='https://app.example')
        client_b = TestClient(app_b, base_url='https://app.example')
        headers = {'Origin': 'https://app.example', 'X-Learning-Request': '1'}

        self.auth.request.return_value = {'external': {'google': True}}
        self.auth.exchange_code.return_value = {
            'access_token': 'short-access', 'refresh_token': 'refresh-1', 'expires_in': 1
        }
        start = client_a.post('/api/auth/google', json={}, headers=headers)
        self.assertEqual(start.status_code, 200)
        client_b.cookies.set('learning_oauth', start.cookies.get('learning_oauth'))
        callback = client_b.get('/auth/callback?code=provider-code', follow_redirects=False)
        self.assertEqual(callback.status_code, 303)
        session_cookie = callback.cookies.get('learning_session')
        self.assertTrue(session_cookie)

        self.auth.refresh.return_value = {
            'access_token': 'refreshed-access', 'refresh_token': 'refresh-2', 'expires_in': 3600
        }
        client_a.cookies.set('learning_session', session_cookie)
        res = client_a.get('/api/projects')
        self.assertEqual(res.status_code, 200)
        new_cookie = res.cookies.get('learning_session')
        self.assertTrue(new_cookie)
        self.assertNotEqual(new_cookie, session_cookie)

        self.auth.refresh.reset_mock()
        client_b.cookies.clear()
        client_b.cookies.set('learning_session', new_cookie)
        res2 = client_b.get('/api/session')
        self.assertEqual(res2.status_code, 200)
        self.assertEqual(res2.json()['email'], 'learner@example.com')
        self.assertFalse(self.auth.refresh.called)

    def test_github_connection_repo_listing_linking_and_disconnect(self):
        self.assertEqual(normalize_remote('git@github.com:Owner/Repo.git'), 'github.com/owner/repo')
        self.assertEqual(normalize_remote('https://github.com/Owner/Repo/'), 'github.com/owner/repo')

        self.login()
        self.assertEqual(self.client.get('/api/github/repositories').status_code, 401)

        self.github.get_user.return_value = {
            'id': 42, 'login': 'octocat', 'name': 'Octo', 'html_url': 'https://github.com/octocat'
        }
        self.repo.upsert_github_connection.return_value = {'account_login': 'octocat'}
        conn = self.client.post('/api/connections/github', headers=HEADERS, json={'token': 'ghp_secret_token_12345'})
        self.assertEqual(conn.status_code, 200)
        self.assertTrue(conn.json()['authenticated'])
        self.assertEqual(conn.json()['account_login'], 'octocat')
        self.assertNotIn('ghp_secret_token_12345', conn.text + conn.headers.get('set-cookie', ''))

        self.github.list_repositories.return_value = {
            'items': [{
                'id': 99, 'name': 'AI-learning-mcp', 'full_name': 'octocat/AI-learning-mcp',
                'html_url': 'https://github.com/octocat/AI-learning-mcp',
                'default_branch': 'main', 'private': False,
            }],
            'page': 1, 'has_next': False,
        }
        repos = self.client.get('/api/github/repositories?page=1&q=learning')
        self.assertEqual(repos.status_code, 200)
        self.assertEqual(repos.json()['items'][0]['full_name'], 'octocat/AI-learning-mcp')
        self.github.list_repositories.assert_called_once_with('ghp_secret_token_12345', page=1, query='learning')

        bad_link = self.client.post('/api/projects/connect-github', headers=HEADERS, json={
            'repository_id': 99, 'full_name': 'octocat/AI-learning-mcp',
            'html_url': 'http://evil.example/octocat/AI-learning-mcp',
        })
        self.assertEqual(bad_link.status_code, 400)

        self.repo.connect_github_repository.return_value = {
            'project': {'id': 'P-gh-99', 'name': 'AI-learning-mcp'},
            'repository': {'full_name': 'octocat/AI-learning-mcp'},
        }
        linked = self.client.post('/api/projects/connect-github', headers=HEADERS, json={
            'repository_id': 99, 'full_name': 'octocat/AI-learning-mcp',
            'html_url': 'https://github.com/octocat/AI-learning-mcp',
            'default_branch': 'main', 'private': False,
        })
        self.assertEqual(linked.status_code, 200)
        self.assertEqual(self.repo.connect_github_repository.call_args.kwargs['normalized_key'],
                         'github.com/octocat/ai-learning-mcp')

        disc = self.client.post('/api/connections/github/disconnect', headers=HEADERS, json={})
        self.assertEqual(disc.status_code, 200)
        self.assertFalse(disc.json()['authenticated'])
        self.assertEqual(self.client.get('/api/github/repositories').status_code, 401)

    def test_devices_and_github_activity_sync(self):
        self.login()
        self.repo.list_devices.return_value = [
            {'id': 'dev-1', 'name': 'MacBook', 'platform': 'darwin', 'roots': [{'local_path': '/work/app', 'path_exists': True}]}
        ]
        devs = self.client.get('/api/devices')
        self.assertEqual(devs.status_code, 200)
        self.assertEqual(devs.json()['items'][0]['name'], 'MacBook')
        self.assertEqual(self.client.post('/api/devices/dev-1/remove', headers=HEADERS, json={}).status_code, 200)
        self.repo.delete_device.assert_called_once_with('dev-1')

        self.github.get_user.return_value = {
            'id': 42, 'login': 'octocat', 'name': 'Octo', 'html_url': 'https://github.com/octocat'
        }
        self.repo.upsert_github_connection.return_value = {'account_login': 'octocat'}
        self.client.post('/api/connections/github', headers=HEADERS, json={'token': 'ghp_secret_token_12345'})

        self.repo.get_record.return_value = {
            'id': 'P-1', 'name': 'AI-learning-mcp', 'git_remote': 'https://github.com/octocat/AI-learning-mcp'
        }
        self.repo.list_project_repositories.return_value = []
        self.github.list_commits.return_value = [{
            'kind': 'commit', 'external_id': 'abc1234', 'title': '[abc1234] Init',
            'author': 'octocat', 'html_url': 'https://github.com/octocat/AI-learning-mcp/commit/abc1234',
            'occurred_at': '2026-12-01T00:00:00Z',
        }]
        self.github.list_pull_requests.return_value = [{
            'kind': 'pull_request', 'external_id': '1', 'title': 'PR #1 (merged): Setup',
            'author': 'octocat', 'html_url': 'https://github.com/octocat/AI-learning-mcp/pull/1',
            'occurred_at': '2026-12-01T01:00:00Z',
        }]
        self.repo.upsert_github_activities.return_value = True
        synced = self.client.post('/api/projects/P-1/sync-github', headers=HEADERS, json={})
        self.assertEqual(synced.status_code, 200)
        self.assertEqual(synced.json()['full_name'], 'octocat/ai-learning-mcp')
        self.assertEqual(len(synced.json()['items']), 2)
        self.repo.list_github_activities.return_value = synced.json()['items']
        fetched = self.client.get('/api/projects/P-1/github-activity')
        self.assertEqual(fetched.status_code, 200)
        self.assertEqual(len(fetched.json()['items']), 2)


if __name__ == '__main__':
    unittest.main()
