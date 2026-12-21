from __future__ import annotations

import json
import io
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from learning_mcp.cloud import CloudConnection, CloudError, CloudSettings, SupabaseAuth, SupabaseRepository, TABLES
from learning_mcp.cloud_migration import _scrub, load_snapshot, prepare_snapshot, save_snapshot
from learning_mcp.db import Database


OWNER = "00000000-0000-0000-0000-000000000001"


class CloudMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.source = Path(self.temp.name) / "source.db"
        self.db = Database(self.source)
        with self.db.connect() as c:
            c.execute("INSERT INTO projects VALUES ('P-one','Sample','remote:test',NULL,'2026-12-01','2026-12-01')")
            c.execute("""INSERT INTO features (id,project_name,project_slug,project_root,title,goal,
                success_conditions_json,user_owned_scope_json,ai_allowed_scope_json,started_at,project_id)
                VALUES ('F-one','Sample','sample','/old/device','Test','token=1234567890',
                        '[]','[]','[]','2026-12-01','P-one')""")
            for ident, kind in enumerate(('scope', 'conversation-user', 'git-snapshot'), 1):
                c.execute("INSERT INTO evidence (id,feature_id,kind,summary,content,created_at) VALUES (?, 'F-one', ?, 'summary', 'private body', '2026-12-01')", (ident, kind))

    def test_prepare_is_read_only_and_excludes_private_payloads(self):
        original = self.source.read_bytes()
        snapshot = prepare_snapshot(self.source)
        self.assertEqual(original, self.source.read_bytes())
        self.assertEqual(len(snapshot['tables']['evidence']), 1)
        self.assertEqual(snapshot['manifest']['excluded_private'], {'evidence': 2})
        self.assertEqual(snapshot['tables']['features'][0]['success_conditions_json'], [])
        self.assertNotIn('1234567890', json.dumps(snapshot))
        self.assertEqual(snapshot['tables']['features'][0]['project_id'], 'P-one')

    def test_private_opt_in_and_export_integrity(self):
        snapshot = prepare_snapshot(self.source, include_private_evidence=True)
        self.assertEqual(len(snapshot['tables']['evidence']), 3)
        output = Path(self.temp.name) / 'snapshot.json'
        save_snapshot(output, snapshot)
        self.assertEqual(output.stat().st_mode & 0o777, 0o600)
        self.assertEqual(load_snapshot(output), snapshot)
        with self.assertRaises(FileExistsError):
            save_snapshot(output, snapshot)
        snapshot['tables']['projects'][0]['name'] = 'tampered'
        output.write_text(json.dumps(snapshot))
        with self.assertRaisesRegex(ValueError, 'integrity'):
            load_snapshot(output)

    def test_wal_committed_pages_are_included(self):
        connection = sqlite3.connect(self.source)
        self.addCleanup(connection.close)
        connection.execute('PRAGMA journal_mode=WAL')
        connection.execute("UPDATE projects SET name='In WAL'")
        connection.commit()
        self.assertEqual(prepare_snapshot(self.source)['tables']['projects'][0]['name'], 'In WAL')

    def test_missing_source_does_not_create_a_database(self):
        missing = self.source.parent / 'missing.db'
        with self.assertRaises(FileNotFoundError):
            prepare_snapshot(missing)
        self.assertFalse(missing.exists())

    def test_structured_credentials_are_removed_without_losing_usage_counts(self):
        result = _scrub({'access_token': 'bare-value', 'input_tokens': 123,
                         'nested': ['ghp_' + 'a' * 20, 'sb_secret_' + 'b' * 20]})
        self.assertEqual(result['access_token'], '[REDACTED_SECRET]')
        self.assertEqual(result['input_tokens'], 123)
        self.assertEqual(result['nested'], ['[REDACTED_SECRET]', '[REDACTED_SECRET]'])


class SupabaseRepositoryTests(unittest.TestCase):
    def setUp(self):
        self.settings = CloudSettings('https://example.supabase.co', 'sb_publishable_test', 'test-user-jwt')
        self.repo = SupabaseRepository(self.settings)

    def test_requires_https_origin_and_publishable_key(self):
        for url in ('http://example.com', 'https://user:pass@example.com', 'https://example.com/rest', 'https://example.com?x=1'):
            with self.assertRaises(ValueError):
                CloudSettings(url, 'sb_publishable_test', 'jwt')
        with self.assertRaises(ValueError):
            CloudSettings('https://example.com', 'sb_secret_private', 'jwt')
        self.assertNotIn('test-user-jwt', repr(self.settings))

    def test_read_verifies_user_and_bounds_query(self):
        with patch.object(self.repo, '_request', side_effect=[{'id': OWNER}, []]) as call:
            self.assertEqual(self.repo.list_records('projects', limit=5), [])
            self.assertEqual(call.call_args_list[0].args[0], '/auth/v1/user')
            self.assertIn('owner_id=eq.' + OWNER, call.call_args.args[0])
            self.assertIn('limit=5', call.call_args.args[0])
        for table, limit in [('arbitrary', 5), ('projects', 500)]:
            with self.assertRaises(ValueError):
                self.repo.list_records(table, limit=limit)

    def test_get_record_returns_owner_scoped_row(self):
        row = {'id': 'F-one', 'title': 'Test'}
        self.repo._owner = OWNER
        with patch.object(self.repo, '_request', return_value=[row]) as call:
            self.assertEqual(self.repo.get_record('features', 'F-one'), row)
            path = call.call_args.args[0]
            self.assertTrue(path.startswith('/rest/v1/learning_features?'))
            self.assertIn('owner_id=eq.' + OWNER, path)
            self.assertIn('id=eq.F-one', path)
        with patch.object(self.repo, '_request', return_value=[]):
            self.assertIsNone(self.repo.get_record('features', 'missing'))
        for table, ident in [('arbitrary', 'x'), ('features', ''), ('features', 'x' * 201)]:
            with self.assertRaises(ValueError):
                self.repo.get_record(table, ident)

    def test_one_atomic_rpc_and_count_verification(self):
        tables = {name: [] for name in TABLES}
        counts = {name: 0 for name in TABLES}
        with patch.object(self.repo, '_request', side_effect=[{'id': OWNER}, counts]) as call:
            self.assertEqual(self.repo.import_snapshot(tables, 'dev-a'), counts)
            self.assertEqual(call.call_count, 2)
            self.assertEqual(call.call_args.args, ('/rest/v1/rpc/learning_import_snapshot',
                                                   {'p_tables': tables, 'p_device_id': 'dev-a'}))
        with patch.object(self.repo, '_request', side_effect=[{'id': OWNER}, {}]):
            with self.assertRaises(CloudError):
                self.repo.import_snapshot(tables, 'dev-a')
        with self.assertRaises(ValueError):
            self.repo.import_snapshot({'projects': [{'owner_id': OWNER}]}, 'dev-a')

    def test_sync_sends_device_id_and_rejects_reserved_or_forged_scope(self):
        tables = {'features': [{'id': 'F-20261201-001'}]}
        with patch.object(self.repo, '_request', side_effect=[{'id': OWNER}, {'features': 1}]) as call:
            self.repo.sync_snapshot(tables, 'dev-a')
            self.assertEqual(call.call_args.args, ('/rest/v1/rpc/learning_sync_snapshot',
                                                   {'p_tables': tables, 'p_device_id': 'dev-a'}))
        with patch.object(self.repo, '_request') as call:
            for bad in ('legacy', '', 'dev a', 'x' * 121):
                with self.assertRaises(ValueError):
                    self.repo.sync_snapshot(tables, bad)
            with self.assertRaises(ValueError):
                self.repo.sync_snapshot({'features': [{'id': 'F', 'device_id': 'dev-b'}]}, 'dev-a')
            call.assert_not_called()

    def test_device_filter_on_scoped_reads(self):
        self.repo._owner = OWNER
        with patch.object(self.repo, '_request', return_value=[]) as call:
            self.repo.get_record('features', 'F-1', device_id='legacy')
            self.assertIn('device_id=eq.legacy', call.call_args.args[0])
            self.repo.get_record('projects', 'P-1', device_id='dev-a')
            self.assertNotIn('device_id', call.call_args.args[0])
            self.repo.list_by_feature('reviews', 'F-1', device_id='dev-a')
            self.assertIn('device_id=eq.dev-a', call.call_args.args[0])
        with self.assertRaises(ValueError):
            self.repo.get_record('features', 'F-1', device_id='dev&id=eq.x')

    def test_invalid_identity_and_http_errors_do_not_leak_tokens(self):
        with patch.object(self.repo, '_request', return_value={'id': 'fake'}):
            with self.assertRaises(CloudError):
                self.repo.current_user()
        self.repo._http = Mock()
        self.repo._http.open.side_effect = HTTPError('https://secret-url', 403, 'token=private', {}, None)
        with self.assertRaises(CloudError) as caught:
            self.repo.current_user()
        self.assertNotIn('private', str(caught.exception))
        self.assertNotIn('secret-url', str(caught.exception))

    def test_transport_uses_user_token_and_timeout(self):
        response = Mock()
        response.read.return_value = json.dumps({'id': OWNER}).encode()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        self.repo._http = Mock()
        self.repo._http.open.return_value = response
        self.assertEqual(self.repo.current_user(), OWNER)
        request = self.repo._http.open.call_args.args[0]
        self.assertEqual(request.get_header('Authorization'), 'Bearer test-user-jwt')
        self.assertEqual(self.repo._http.open.call_args.kwargs['timeout'], 30)

    def test_auth_error_preserves_only_known_delivery_code(self):
        auth = SupabaseAuth(CloudConnection('https://example.supabase.co', 'sb_publishable_test'))
        auth._http = Mock()
        for provider_code, expected in [('email_address_not_authorized', 'email_address_not_authorized'),
                                        ('private-unknown-code', None)]:
            body = io.BytesIO(json.dumps({'error_code': provider_code, 'msg': 'secret-email@example.com'}).encode())
            auth._http.open.side_effect = HTTPError('https://example.supabase.co', 400, 'error', {}, body)
            with self.assertRaises(CloudError) as caught:
                auth.sign_up('private@example.com', 'private-password')
            self.assertEqual(caught.exception.code, expected)
            self.assertNotIn('secret-email', str(caught.exception))

    def test_cloud_session_store_save_load_and_clear(self):
        import stat
        from learning_mcp.cloud import CloudSessionStore
        with tempfile.TemporaryDirectory() as tmp:
            session_file = Path(tmp) / 'session.json'
            store = CloudSessionStore(session_file)
            conn = CloudConnection('https://example.supabase.co', 'sb_publishable_test')
            saved = store.save(conn, {'access_token': 'tok-1', 'refresh_token': 'ref-1', 'expires_in': 3600})
            self.assertEqual(saved.access_token, 'tok-1')
            self.assertEqual(stat.S_IMODE(session_file.stat().st_mode), 0o600)
            loaded = store.load_settings()
            self.assertIsNotNone(loaded)
            self.assertEqual(loaded.access_token, 'tok-1')
            store.clear()
            self.assertIsNone(store.load_settings())


if __name__ == '__main__':
    unittest.main()
