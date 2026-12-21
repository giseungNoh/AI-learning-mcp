"""Build bounded evidence packets and persist validated learning results."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any

from .db import Database
from .redaction import ignored, redact
from .schemas import validate_daily


DAILY_PROMPT = """Analyze the day's development evidence. Return JSON with keys:
summary (string), decisions (array of {title, summary, user_reasoning, evidence_refs}),
development_concepts and cs_concepts (arrays of {name, canonical_id, explanation,
why_it_appeared or connection_to_today, related_concepts, evidence_refs}),
weaknesses (array of {concept, reason, confidence, evidence_refs}),
review_candidates (array of strings). Cite only supplied refs. Do not infer a user weakness
from AI-authored text or token counts. Use empty arrays when evidence is insufficient.
Limits (the whole answer is rejected if one is broken): every confidence is a number from 0 to 1; decision titles and concept names are at most 200 characters; canonical_id is lowercase like dev.some-topic or cs.some-topic and at most 120 characters; each array has at most 30 items and each evidence_refs at most 20.
Language: write every natural-language string value in Korean, because the developer studies these records in Korean. Keep JSON keys, code identifiers, file paths, commands, error messages, canonical_id values, evidence refs and ownership labels exactly as they are."""

FEATURE_PROMPT = """You are writing a study card for a developer who wants to learn from a feature they just finished, and later turn it into an Obsidian study book. Assume the reader is a junior developer who has NOT seen the code and does not know the CS terms: explain so that anyone can follow. Use only the supplied evidence. `code_changes` holds the real diff of this feature.

Return JSON with:
- summary: 3 to 6 plain sentences. What problem existed, what was changed, and what the result is. No jargon without a short explanation in the same sentence.
- before_after_flow: write "이전: ..." then "이후: ..." as two short paragraphs. Describe behaviour a user or caller would notice, then the new data and control flow with the key file and function names.
- code_flow: numbered steps, one per line ("1. ...", "2. ..."), tracing what happens at runtime through the actual files and functions in code_changes.
- key_changes: the 2 to 6 most important code changes, as [{file, what_changed, why, code}]. `code` is copied verbatim from code_changes: the changed lines with enough surrounding lines to read on their own, without the leading +/- diff markers, at most 30 lines. Never write code that is not in code_changes. If code_changes is empty, return [].
- concepts: the 3 to 6 technical or CS concepts needed to understand this change, as [{name, intuition, explanation, example, pitfalls, code_location, code_snippet, known_lang_comparison}].
  - intuition: one sentence, everyday wording.
  - explanation: 4 to 8 sentences teaching the concept from zero: what it is, what problem it solves, how it works step by step, and why it was the right tool here. Define every term you use.
  - example: a tiny worked example with concrete values (input, steps, output), independent of this project.
  - pitfalls: common mistakes or limits to watch for.
  - code_location: file and function where it appears.
  - code_snippet: the lines from code_changes that show the concept, verbatim, at most 20 lines; empty string if none.
  - known_lang_comparison: compare with Swift or a general concept when it helps; otherwise empty string.
- tags: 3 to 6 short topic tags for filtering (technology, concept or area, e.g. "동적 계획법", "자막", "textarea"). No sentence, no '#'.
- role_split: {user_decided: [decisions/designs made by the human], ai_generated: [implementation delegated to AI], user_refined: [defects or edge cases the human caught or refined]}.
- unresolved_questions: open questions or edge cases worth revisiting later.
- ownership (requirements, architecture, implementation, debugging, testing; each {label, confidence, reason, evidence_refs}).
- alternatives, weaknesses, next_topics.
Ownership labels: human-led, shared, ai-led-verified, ai-led-unverified. Do not infer ownership from token counts. Never invent events not present in the evidence.
Writing rules: put evidence refs only in evidence_refs arrays, never inside prose such as "[event:7]". Do not fill summary, flows or concepts with remarks about missing evidence; state what the evidence shows, and list gaps once under weaknesses. Cite only supplied refs.
Limits (the whole answer is rejected if one is broken): every ownership confidence is a number from 0 to 1 and its reason is at most 1000 characters; summary and code_flow are nonempty and at most 4000 characters each; next_topics has at most 3 items of at most 200 characters; weaknesses items are at most 200 characters; alternatives items are at most 500 characters; each evidence_refs has at most 20 refs. key_changes has at most 6 items and each code is at most 3000 characters; concepts has at most 6 items, each explanation at most 2500 characters and each code_snippet at most 2000 characters; tags has at most 6 items of at most 30 characters.
Language: write every natural-language string value in Korean, because the developer studies these records in Korean. Keep JSON keys, code identifiers, file paths, commands, error messages, canonical_id values, evidence refs and ownership labels exactly as they are."""


def _safe_git_listing(content: str, root: Path | None) -> str:
    lines = []
    for line in content.splitlines():
        path = line.split("\t")[-1].strip().removeprefix("?? ")
        if not ignored(path, root):
            lines.append(line)
    return "\n".join(lines)


def daily_packet(db: Database, project_id: str, review_date: str) -> tuple[dict[str, Any], set[str]]:
    date.fromisoformat(review_date)
    with db.connect() as connection:
        project = connection.execute("SELECT id, name FROM projects WHERE id = ?", (project_id,)).fetchone()
        if project is None:
            raise ValueError("unknown project")
        alias = connection.execute("SELECT local_root FROM project_roots WHERE project_id=? "
                                   "ORDER BY last_seen_at DESC LIMIT 1", (project_id,)).fetchone()
        root = Path(alias["local_root"]) if alias else None
        features = connection.execute(
            "SELECT id, title, goal, baseline_commit, end_commit FROM features "
            "WHERE project_id = ? AND (substr(started_at, 1, 10) = ? OR substr(finished_at, 1, 10) = ?) "
            "ORDER BY started_at LIMIT 30", (project_id, review_date, review_date)).fetchall()
        events = connection.execute(
            "SELECT id, event_type, payload_json, feature_id FROM events "
            "WHERE project_id = ? AND substr(created_at, 1, 10) = ? ORDER BY id LIMIT 100",
            (project_id, review_date)).fetchall()
        decisions = connection.execute(
            "SELECT d.id, d.feature_id, d.question, d.chosen_option, d.reason, d.decided_by "
            "FROM decisions d JOIN features f ON f.id=d.feature_id "
            "WHERE f.project_id=? AND substr(d.created_at, 1, 10)=? ORDER BY d.id LIMIT 50",
            (project_id, review_date)).fetchall()
        debugging = connection.execute(
            "SELECT d.id, d.feature_id, d.symptom, d.hypotheses_json, d.verification, d.outcome "
            "FROM debug_attempts d JOIN features f ON f.id=d.feature_id "
            "WHERE f.project_id=? AND substr(d.created_at, 1, 10)=? ORDER BY d.id LIMIT 50",
            (project_id, review_date)).fetchall()
        evidence = connection.execute(
            "SELECT e.id, e.kind, e.summary, e.content, e.source_ref, e.feature_id "
            "FROM evidence e JOIN features f ON f.id=e.feature_id "
            "WHERE f.project_id=? AND substr(e.created_at, 1, 10)=? "
            "AND e.kind IN ('conversation-user', 'git-snapshot', 'scope') ORDER BY e.id LIMIT 80",
            (project_id, review_date)).fetchall()
    refs: set[str] = set()
    packed_events = []
    for row in events:
        ref = f"event:{row['id']}"
        refs.add(ref)
        packed_events.append({"ref": ref, "type": row["event_type"], "feature_id": row["feature_id"],
                              "payload": row["payload_json"][:1000]})
    packed_decisions = []
    for row in decisions:
        ref = f"decision:{row['id']}"
        refs.add(ref)
        packed_decisions.append({key: (value[:1000] if isinstance(value, str) else value)
                                 for key, value in dict(row).items()} | {"ref": ref})
    packed_debugging = []
    for row in debugging:
        ref = f"debug:{row['id']}"
        refs.add(ref)
        packed_debugging.append({key: (value[:1000] if isinstance(value, str) else value)
                                 for key, value in dict(row).items()} | {"ref": ref})
    packed_evidence = []
    for row in evidence:
        if row["kind"] == "git-snapshot" and row["summary"] not in {
            "git:commits", "git:changed-files", "git:status-final", "git:untracked-final"}:
            continue
        if ignored(row["summary"], root):
            continue
        ref = row["source_ref"] or f"evidence:{row['id']}"
        refs.add(ref)
        content = row["content"]
        if row["summary"] in {"git:changed-files", "git:status-final", "git:untracked-final"}:
            content = _safe_git_listing(content, root)
        packed_evidence.append({"ref": ref, "kind": row["kind"], "summary": row["summary"][:240],
                                "content": content[:1000], "feature_id": row["feature_id"]})
    packet = {"date": review_date, "project": dict(project),
              "features": [dict(row) for row in features], "events": packed_events,
              "decisions": packed_decisions, "debugging": packed_debugging,
              "evidence": packed_evidence}
    return redact(packet), refs


# Diff evidence handed to the reviewer, most specific first. The working tree may also hold
# unrelated edits, so the committed feature diff wins when it exists.
_DIFF_SUMMARIES = ("git:feature-diff", "git:staged-final", "git:working-final")
_MAX_FILE_DIFF = 6000
_MAX_TOTAL_DIFF = 36000


_DATA_SUFFIXES = (".json", ".lock", ".csv", ".tsv", ".svg", ".map", ".min.js", ".snap", ".txt", ".gitignore")


def _code_changes(rows: list[Any], root: Path | None, mentions: str = "") -> list[dict[str, str]]:
    """Split stored diffs into per-file chunks for the reviewer.

    Ignored and binary files are dropped. Files the feature's own records mention come first,
    then source files, then data and config files, until the size budget is spent.
    """
    by_summary = {row["summary"]: row for row in rows if row["kind"] == "git-snapshot"}
    candidates: list[tuple[int, int, dict[str, str]]] = []
    seen: set[str] = set()
    for summary in _DIFF_SUMMARIES:
        row = by_summary.get(summary)
        if row is None or not row["content"]:
            continue
        ref = row["source_ref"] or f"evidence:{row['id']}"
        for chunk in ("\n" + row["content"]).split("\ndiff --git ")[1:]:
            header, _, body = chunk.partition("\n")
            path = header.rsplit(" b/", 1)[-1].strip()
            if not path or path in seen or ignored(path, root):
                continue
            if "GIT binary patch" in body or "Binary files " in body:
                continue
            start = body.find("@@")
            if start < 0:
                continue
            seen.add(path)
            text = body[start:]
            if len(text) > _MAX_FILE_DIFF:
                text = text[:_MAX_FILE_DIFF] + "\n... (diff truncated)"
            name = path.rsplit("/", 1)[-1]
            if path in mentions or name in mentions:
                rank = 0
            elif path.lower().endswith(_DATA_SUFFIXES):
                rank = 2
            else:
                rank = 1
            candidates.append((rank, len(candidates), {"ref": ref, "file": path, "diff": text}))
    changes: list[dict[str, str]] = []
    total = 0
    for _, _, item in sorted(candidates, key=lambda entry: entry[:2]):
        if total + len(item["diff"]) > _MAX_TOTAL_DIFF:
            continue
        total += len(item["diff"])
        changes.append(item)
    return changes


def feature_packet(db: Database, feature_id: str) -> tuple[dict[str, Any], set[str]]:
    with db.connect() as connection:
        feature = connection.execute("SELECT id, title, goal, baseline_commit, end_commit, project_id "
                                     "FROM features WHERE id=?", (feature_id,)).fetchone()
        if feature is None:
            raise ValueError("unknown feature")
        alias = connection.execute("SELECT local_root FROM project_roots WHERE project_id=? "
                                   "ORDER BY last_seen_at DESC LIMIT 1", (feature["project_id"],)).fetchone()
        root = Path(alias["local_root"]) if alias else None
        decisions = connection.execute("SELECT id, question, chosen_option, reason, decided_by FROM decisions "
                                       "WHERE feature_id=? ORDER BY id LIMIT 50", (feature_id,)).fetchall()
        debugging = connection.execute("SELECT id, symptom, hypotheses_json, verification, outcome FROM debug_attempts "
                                       "WHERE feature_id=? ORDER BY id LIMIT 50", (feature_id,)).fetchall()
        events = connection.execute("SELECT id, event_type, payload_json FROM events WHERE feature_id=? "
                                    "ORDER BY id LIMIT 100", (feature_id,)).fetchall()
        evidence = connection.execute("SELECT id, kind, summary, content, source_ref FROM evidence "
                                      "WHERE feature_id=? ORDER BY id LIMIT 100", (feature_id,)).fetchall()
    refs: set[str] = set()
    items = []
    for row in evidence:
        if row["kind"] == "git-snapshot" and row["summary"] not in {
            "git:commits", "git:changed-files", "git:status-final", "git:untracked-final"}:
            continue
        ref = row["source_ref"] or f"evidence:{row['id']}"
        refs.add(ref)
        content = row["content"]
        if row["summary"] in {"git:changed-files", "git:status-final", "git:untracked-final"}:
            content = _safe_git_listing(content, root)
        items.append({"ref": ref, "kind": row["kind"], "summary": row["summary"],
                      "content": content[:1000]})
    decision_items = []
    for row in decisions:
        ref = f"decision:{row['id']}"
        refs.add(ref)
        decision_items.append(dict(row) | {"ref": ref})
    debug_items = []
    for row in debugging:
        ref = f"debug:{row['id']}"
        refs.add(ref)
        debug_items.append(dict(row) | {"ref": ref})
    event_items = []
    for row in events:
        ref = f"event:{row['id']}"
        refs.add(ref)
        event_items.append({"ref": ref, "type": row["event_type"], "payload": row["payload_json"][:1000]})
    mentions = " ".join([feature["title"], feature["goal"], *(item["payload"] for item in event_items),
                         *(str(item.get("reason", "")) for item in decision_items)])
    code_changes = _code_changes(evidence, root, mentions)
    refs.update(item["ref"] for item in code_changes)
    return redact({"feature": dict(feature), "decisions": decision_items,
                   "debugging": debug_items, "events": event_items, "evidence": items,
                   "code_changes": code_changes}), refs


def store_daily(db: Database, project_id: str, review_date: str,
                raw: dict[str, Any], allowed_refs: set[str], vault: Path | None,
                official_sources: list[dict[str, str]] | None = None,
                obsidian_base_dir: Path = Path("dev/wiki")) -> dict[str, Any]:
    from .learning_notes import write_daily, write_concept
    from .official_sources import group_sources

    result = validate_daily(raw, allowed_refs)
    sources_by_topic = group_sources(official_sources or [])
    for concept in result["concepts"]:
        concept["official_sources"] = sources_by_topic.get(concept["id"], [])
    with db.connect() as connection:
        existing = connection.execute("SELECT id, obsidian_path FROM daily_reviews "
                                      "WHERE project_id=? AND review_date=?", (project_id, review_date)).fetchone()
        if existing:
            return {"review_id": existing["id"], "obsidian_path": existing["obsidian_path"], "deduplicated": True}
        project = connection.execute("SELECT name FROM projects WHERE id=?", (project_id,)).fetchone()
        if project is None:
            raise ValueError("unknown project")
        from .jobs import now
        timestamp = now()
        path = write_daily(vault, project["name"], review_date, result, obsidian_base_dir) if vault else None
        cursor = connection.execute(
            "INSERT INTO daily_reviews(project_id, review_date, result_json, obsidian_path, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (project_id, review_date, json.dumps(result, ensure_ascii=False), path, timestamp))
        for concept in result["concepts"]:
            concept_path = write_concept(vault, concept, review_date, obsidian_base_dir) if vault else None
            connection.execute(
                "INSERT INTO concepts(id, canonical_name, concept_type, category, obsidian_path, first_seen_at, last_seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET last_seen_at=excluded.last_seen_at, "
                "obsidian_path=COALESCE(concepts.obsidian_path, excluded.obsidian_path)",
                (concept["id"], concept["name"], concept["type"],
                 concept["id"].split(".")[1], concept_path, timestamp, timestamp))
            for ref in concept["evidence_refs"]:
                connection.execute(
                    "INSERT OR IGNORE INTO concept_occurrences "
                    "(concept_id, project_id, feature_id, evidence_ref, role, created_at) "
                    "VALUES (?, ?, NULL, ?, 'discussed', ?)",
                    (concept["id"], project_id, ref, timestamp))
        return {"review_id": cursor.lastrowid, "obsidian_path": path, "concepts": len(result["concepts"])}
