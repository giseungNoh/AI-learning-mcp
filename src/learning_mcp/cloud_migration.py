"""Prepare a reviewable cloud snapshot without changing the source SQLite DB."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import tempfile
from pathlib import Path

from .cloud import CloudError, CloudSettings, SupabaseRepository, TABLES
from .db import Database
from .redaction import redact_text


def _digest(value: object) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _scrub(value: object) -> object:
    """Scrub values without treating 'token usage' field names as credentials."""
    if isinstance(value, str):
        return re.sub(r"\b(?:ghp_|github_pat_|sb_secret_)[A-Za-z0-9_-]{12,}",
                      "[REDACTED_SECRET]", redact_text(value))
    if isinstance(value, list):
        return [_scrub(item) for item in value]
    if isinstance(value, dict):
        credential_keys = {"api_key", "apikey", "access_token", "refresh_token", "token",
                           "password", "secret", "authorization", "cookie", "private_key"}
        return {key: "[REDACTED_SECRET]" if key.lower() in credential_keys else _scrub(item)
                for key, item in value.items()}
    return value


def prepare_snapshot(source: Path, *, include_private_evidence: bool = False) -> dict:
    source = source.expanduser().resolve(strict=True)
    if not source.is_file():
        raise ValueError("Source must be an existing SQLite file")
    # SQLite backup API includes committed WAL pages and gives a consistent snapshot.
    # Legacy column migrations run on a temporary copy only.
    with tempfile.TemporaryDirectory(prefix="learning-cloud-") as tmp:
        copy = Path(tmp) / "snapshot.db"
        origin = sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
        target = sqlite3.connect(copy)
        try:
            origin.backup(target)
        finally:
            target.close()
            origin.close()
        db = Database(copy)
        tables: dict[str, list[dict]] = {}
        counts: dict[str, int] = {}
        excluded: dict[str, int] = {}
        changed = 0
        with db.connect() as connection:
            for table in TABLES:
                rows = [dict(row) for row in connection.execute(f'SELECT * FROM "{table}" ORDER BY id')]
                counts[table] = len(rows)
                tables[table] = []
                for row in rows:
                    # Events can contain full conversation/diff payloads too.
                    if not include_private_evidence and (table == "events" or (
                            table == "evidence" and (row["kind"].startswith("conversation")
                                                    or row["kind"] == "git-snapshot"))):
                        excluded[table] = excluded.get(table, 0) + 1
                        continue
                    for key in row:
                        if key.endswith("_json") and row[key] is not None:
                            row[key] = json.loads(row[key])
                    clean = _scrub(row)
                    changed += clean != row
                    tables[table].append(clean)
            # Fail locally on orphaned legacy project references instead of partial upload.
            project_ids = {row["id"] for row in tables["projects"]}
            if any(row.get("project_id") is not None and row["project_id"] not in project_ids
                   for table in TABLES for row in tables[table]):
                raise ValueError("Legacy project references need repair before cloud import")
            local_only = {}
            for table in ("project_roots", "sessions", "jobs", "runtime_state"):
                local_only[table] = connection.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
        return {"format": "learning-mcp-cloud-v1", "tables": tables,
                "manifest": {"source_counts": counts,
                             "export_counts": {name: len(rows) for name, rows in tables.items()},
                             "excluded_private": excluded, "local_only_counts": local_only,
                             "redacted_rows": changed, "tables_sha256": _digest(tables),
                             "includes_private_evidence": include_private_evidence}}


def save_snapshot(path: Path, snapshot: dict) -> None:
    # Never overwrite a previous export and keep evidence private on shared computers.
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        json.dump(snapshot, stream, ensure_ascii=False, indent=2)
        stream.write("\n")


def load_snapshot(path: Path) -> dict:
    snapshot = json.loads(path.read_text(encoding="utf-8"))
    if snapshot.get("format") != "learning-mcp-cloud-v1":
        raise ValueError("Unsupported snapshot format")
    tables = snapshot["tables"]
    if not isinstance(tables, dict) or set(tables) != set(TABLES):
        raise ValueError("Snapshot table set does not match this version")
    if _digest(tables) != snapshot["manifest"]["tables_sha256"]:
        raise ValueError("Snapshot integrity check failed")
    return snapshot


def main() -> None:
    parser = argparse.ArgumentParser(description="Prepare or import a user-scoped Supabase snapshot")
    commands = parser.add_subparsers(dest="command", required=True)
    prepare = commands.add_parser("prepare", help="Read-only local preparation; never contacts Supabase")
    prepare.add_argument("--source", type=Path, required=True)
    prepare.add_argument("--output", type=Path)
    prepare.add_argument("--include-private-evidence", action="store_true")
    commands.add_parser("check", help="Verify the Supabase user and read access; no data writes")
    upload = commands.add_parser("import", help="Explicitly upload a reviewed snapshot in one transaction")
    upload.add_argument("snapshot", type=Path)
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            snapshot = prepare_snapshot(args.source, include_private_evidence=args.include_private_evidence)
            if args.output:
                save_snapshot(args.output, snapshot)
            result = {"uploaded": False, "snapshot_saved": bool(args.output), **snapshot["manifest"]}
        else:
            repo = SupabaseRepository(CloudSettings.from_env())
            if args.command == "check":
                repo.current_user()
                repo.list_records("projects", limit=1)
                result = {"authenticated": True, "schema_readable": True, "uploaded": False}
            else:
                snapshot = load_snapshot(args.snapshot)
                result = {"uploaded": True, "counts": repo.import_snapshot(snapshot["tables"])}
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (CloudError, ValueError, KeyError, TypeError, OSError, sqlite3.Error):
        # Snapshot files and URLs can contain private text. Keep CLI errors bounded.
        parser.exit(1, "Cloud operation failed. Check configuration, schema and snapshot; no secret details were printed.\n")


if __name__ == "__main__":
    main()
