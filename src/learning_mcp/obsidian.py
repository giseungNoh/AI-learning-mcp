"""
Obsidian 내보내기 및 마크다운 렌더링 모듈입니다.

학습 회고/리뷰 결과를 YAML Frontmatter가 포함된 마크다운 문서로 변환하고,
설정된 Obsidian Vault(보관소) 디렉토리 구조에 맞춰 안전하게 파일(.md)로 저장합니다.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from pathlib import Path
from typing import Any


def _yaml_list(values: list[str]) -> str:
    """리스트 형태의 문자열을 YAML 대괄호 배열 형태(예: ["item1", "item2"]) 문자열로 변환합니다."""
    if not values:
        return "[]"
    escaped = [value.replace('"', '\\"') for value in values]
    return "[" + ", ".join(f'"{value}"' for value in escaped) + "]"


def _filename_slug(value: str, max_length: int = 80) -> str:
    """한글을 포함한 제목은 유지하고 경로에 부적합한 문자는 하이픈으로 바꿉니다."""
    normalized = unicodedata.normalize("NFKC", value).strip().lower()
    slug = re.sub(r"[\W_]+", "-", normalized, flags=re.UNICODE).strip("-")
    return slug[:max_length].rstrip("-") or "feature"


def _format_concept_bullet(concept: dict[str, Any]) -> str:
    name = str(concept.get("name") or "").strip()
    loc = str(concept.get("code_location") or "").strip()
    intuition = str(concept.get("intuition") or "").strip()
    cmp_text = str(concept.get("known_lang_comparison") or "").strip()
    loc_part = f" (`{loc}`)" if loc else ""
    cmp_part = f" _(비교: {cmp_text})_" if cmp_text else ""
    lines = [f"- **{name}**{loc_part}: {intuition}{cmp_part}"]
    # Older reviews only have the one-line intuition; newer ones teach the concept in full.
    for label, key in (("자세히", "explanation"), ("예시", "example"), ("주의할 점", "pitfalls")):
        text = str(concept.get(key) or "").strip()
        if text:
            lines.append(f"  - {label}: " + text.replace("\n", "\n    "))
    snippet = str(concept.get("code_snippet") or "").strip("\n")
    if snippet:
        lines.extend(_fenced(snippet, loc, indent="  "))
    return "\n".join(lines)


def _fenced(code: str, path: str = "", indent: str = "") -> list[str]:
    """A fenced code block; the fence grows past any backtick run inside the code."""
    fence = "```"
    while fence in code:
        fence += "`"
    suffix = path.rsplit(".", 1)[-1].split()[0] if "." in path else ""
    language = {"py": "python", "js": "javascript", "ts": "typescript", "tsx": "tsx", "swift": "swift",
                "css": "css", "html": "html", "sql": "sql", "sh": "bash", "json": "json"}.get(suffix, "")
    return [f"{indent}{fence}{language}", *(indent + line for line in code.splitlines()), f"{indent}{fence}"]


def _format_key_changes(study_meta: dict[str, Any]) -> list[str]:
    changes = study_meta.get("key_changes") if isinstance(study_meta.get("key_changes"), list) else []
    lines: list[str] = []
    for item in changes:
        if not isinstance(item, dict) or not str(item.get("file") or "").strip():
            continue
        file = str(item["file"]).strip()
        lines.extend([f"### `{file}`", ""])
        if item.get("what_changed"):
            lines.extend([str(item["what_changed"]).strip(), ""])
        if item.get("why"):
            lines.extend([f"왜: {str(item['why']).strip()}", ""])
        if item.get("code"):
            lines.extend([*_fenced(str(item["code"]).strip("\n"), file), ""])
    return ["## 바뀐 코드", "", *lines] if lines else []


def render_review(feature: dict[str, Any], review: dict[str, Any], token_usage: dict[str, int]) -> str:
    """
    기능(feature) 정보, 회고 리뷰(review), 토큰 사용량(token_usage)을 Obsidian 마크다운 텍스트로 렌더링합니다.

    Args:
        feature: 기능 상세 데이터 딕셔너리
        review: 학습 리뷰 데이터 딕셔너리
        token_usage: 항목별 토큰 사용량 딕셔너리

    Returns:
        YAML Frontmatter 헤더와 마크다운 본문이 결합된 문자열
    """
    ownership = review["ownership"]
    study_meta = review.get("study_meta") if isinstance(review.get("study_meta"), dict) else {}
    before_after = str(study_meta.get("before_after_flow") or "").strip()
    concepts = study_meta.get("concepts") if isinstance(study_meta.get("concepts"), list) else []
    role_split = study_meta.get("role_split") if isinstance(study_meta.get("role_split"), dict) else {}
    unresolved = study_meta.get("unresolved_questions") if isinstance(study_meta.get("unresolved_questions"), list) else []
    lines = [
        "---",
        "type: feature-learning-review",
        f"project: {feature['project_slug']}",
        f"feature_id: {feature['id']}",
        f"status: {'verified' if review['verified'] else 'ready'}",
        f"started: {feature['started_at']}",
        f"finished: {feature.get('finished_at') or ''}",
        f"weaknesses: {_yaml_list(review['weaknesses'])}",
        f"next_topics: {_yaml_list(review['next_topics'])}",
        "tokens:",
    ]
    for key, value in token_usage.items():
        label = value["label"] if isinstance(value, dict) else value
        lines.append(f"  {key}: {json.dumps(label, ensure_ascii=False)}")
    lines.extend(["ownership:"])
    for key, value in ownership.items():
        lines.append(f"  {key}: {value}")
    lines.extend(
        [
            "---",
            "",
            f"# {feature['id']} — {feature['title']}",
            "",
            "## 요청한 기능",
            "",
            feature["goal"],
            "",
            "## 내가 맡기로 한 판단 범위",
            "",
            *[f"- {item}" for item in feature["user_owned_scope"]],
            "",
            "## 리뷰 요약",
            "",
            review["summary"],
            "",
            "## 코드 실행 흐름",
            "",
            *([before_after, ""] if before_after else []),
            review["code_flow"],
            "",
            *_format_key_changes(study_meta),
            "## 이번 커밋의 핵심 개념",
            "",
            *(
                [_format_concept_bullet(c) for c in concepts if isinstance(c, dict) and c.get("name")]
                or ["- 추출된 개념 없음"]
            ),
            "",
            "## 역할 분리 (나 vs AI)",
            "",
            f"- **내가 설계·결정**: {', '.join(role_split.get('user_decided') or feature['user_owned_scope']) or '기록 없음'}",
            f"- **AI에게 위임**: {', '.join(role_split.get('ai_generated') or feature['ai_allowed_scope']) or '기록 없음'}",
            *(
                [f"- **내가 검수·수정한 결함**: {', '.join(role_split['user_refined'])}"]
                if role_split.get("user_refined") else []
            ),
            "",
            "## 기여도 판정",
            "",
            "| 영역 | 판정 |",
            "|---|---|",
            *[f"| {key} | {value['label'] if isinstance(value, dict) else value} |" for key, value in ownership.items()],
            "",
            "## 다른 기술과 대안",
            "",
            *[f"- {item}" for item in review["alternatives"]],
            "",
            "## 반복 약점",
            "",
            *[f"- {item}" for item in review["weaknesses"]],
            "",
            "## 다음 학습 주제",
            "",
            *[f"- {item}" for item in review["next_topics"]],
            "",
            *(
                ["## 더 파볼 질문 (미해결)", "", *[f"- {q}" for q in unresolved], ""]
                if unresolved else []
            ),
            "## 공식 문서",
            "",
            *(
                [f"- [{item['title']}]({item['url']}) — {item['publisher']}: {item['reason']}"
                 for item in review.get("official_sources", [])]
                or ["- 검색으로 확인된 공식 문서 없음"]
            ),
            "",
            "## 토큰 사용량",
            "",
            "| 항목 | 토큰 |",
            "|---|---:|",
            *[f"| {key} | {value:,} |" for key, value in token_usage.items()],
            "",
        ]
    )
    return "\n".join(lines)


def export_review(vault: Path, feature: dict[str, Any], content: str,
                  base_dir: Path = Path("dev/wiki")) -> tuple[str, str]:
    """
    렌더링된 마크다운 텍스트를 Obsidian Vault 내부 디렉토리에 파일로 저장합니다.

    경로 탈출(Directory Traversal)을 검증하여 Vault 바깥에 저장되지 않도록 안전하게 보호합니다.

    Args:
        vault: Obsidian Vault 루트 디렉토리 Path
        feature: 기능 데이터 딕셔너리
        content: 렌더링된 마크다운 문자열

    Returns:
        (Vault 기준 상대 경로, SHA256 해시값) 튜플

    Raises:
        ValueError: 대상 경로가 Vault 내부를 벗어나는 경우
    """
    filename = f"review-{_filename_slug(feature['title'])}.md"
    relative = base_dir / "projects" / feature["project_slug"] / "features" / feature["id"] / filename
    destination = (vault / relative).resolve()
    vault_resolved = vault.resolve()
    # 상위 경로에 Vault 루트가 포함되어 있는지 검증 (경로 탈출 방지)
    if vault_resolved not in destination.parents:
        raise ValueError("resolved Obsidian path escapes the configured vault")
    destination.parent.mkdir(parents=True, exist_ok=True)
    marker_start = "<!-- learning-mcp:review:start -->"
    marker_end = "<!-- learning-mcp:review:end -->"
    if "\n---\n" in content:
        frontmatter, body = content.split("\n---\n", 1)
        frontmatter += "\n---\n"
    else:
        frontmatter, body = "", content
    if destination.exists():
        previous = destination.read_text(encoding="utf-8")
        if marker_start in previous and marker_end in previous:
            prefix, rest = previous.split(marker_start, 1)
            _, suffix = rest.split(marker_end, 1)
            stored = prefix + marker_start + "\n" + body.strip() + "\n" + marker_end + suffix
        else:
            stored = previous.rstrip() + "\n\n" + marker_start + "\n" + body.strip() + "\n" + marker_end + "\n"
    else:
        stored = frontmatter + "\n" + marker_start + "\n" + body.strip() + "\n" + marker_end + "\n"
    destination.write_text(stored, encoding="utf-8")
    # 내용 검증용 SHA256 다이제스트 계산
    digest = hashlib.sha256(stored.encode("utf-8")).hexdigest()
    return str(relative), digest


def render_book_evidence_bundle(
    feature: dict[str, Any],
    review: dict[str, Any],
    *,
    decisions: list[dict[str, Any]] | None = None,
    debug_attempts: list[dict[str, Any]] | None = None,
    commits: list[str] | None = None,
    source_files: list[str] | None = None,
    review_path: str | None = None,
) -> str:
    """Render an Obsidian book-evidence bundle compatible with /write-book without requiring manual verify."""
    study_meta = review.get("study_meta") if isinstance(review.get("study_meta"), dict) else {}
    concepts = study_meta.get("concepts") if isinstance(study_meta.get("concepts"), list) else []
    before_after = str(study_meta.get("before_after_flow") or "").strip()
    role_split = study_meta.get("role_split") if isinstance(study_meta.get("role_split"), dict) else {}
    unresolved = study_meta.get("unresolved_questions") if isinstance(study_meta.get("unresolved_questions"), list) else []
    decisions = decisions or []
    debug_attempts = debug_attempts or []
    commit_list = list(dict.fromkeys([
        *(commits or []),
        *(c for c in (feature.get("baseline_commit"), feature.get("end_commit")) if c),
    ]))
    file_list = list(dict.fromkeys(source_files or []))
    decision_refs = [f"decision:{d['id']}" for d in decisions if d.get("id")]
    debug_refs = [f"debug:{d['id']}" for d in debug_attempts if d.get("id")]
    created_day = str(feature.get("started_at") or "")[:10]
    updated_day = str(feature.get("finished_at") or feature.get("started_at") or "")[:10]
    status = "verified" if review.get("verified") else "ready"
    lines = [
        "---",
        "type: learning-book-evidence",
        f'title: "{str(feature["title"]).replace(chr(34), chr(39))}"',
        f"project: {feature['project_slug']}",
        f"status: {status}",
        f"created: {created_day}",
        f"updated: {updated_day}",
        f"feature_refs: {_yaml_list([feature['id']])}",
        f"decision_refs: {_yaml_list(decision_refs)}",
        f"debug_refs: {_yaml_list(debug_refs)}",
        f"commits: {_yaml_list(commit_list)}",
        f"source_files: {_yaml_list(file_list)}",
        "---",
        "",
        f"# 책 집필 Evidence Bundle — {feature['title']}",
        "",
        "## 가르칠 핵심 개념",
        "",
        *(
            [_format_concept_bullet(c) for c in concepts if isinstance(c, dict) and c.get("name")]
            or [f"- {t}" for t in (review.get("next_topics") or [])]
            or ["- (리뷰 개념 미추출)"]
        ),
        "",
        "## 변경 전/후 플로우 및 구현 요약",
        "",
        review.get("summary") or feature.get("goal") or "",
        "",
        *([before_after, ""] if before_after else []),
        review.get("code_flow") or "",
        "",
        "## 역할 분리 (나 vs AI)",
        "",
        f"- 내가 설계·결정: {', '.join(role_split.get('user_decided') or feature.get('user_owned_scope') or []) or '기록 없음'}",
        f"- AI 위임 구현: {', '.join(role_split.get('ai_generated') or feature.get('ai_allowed_scope') or []) or '기록 없음'}",
        *(
            [f"- 내가 검수·수정한 결함: {', '.join(role_split['user_refined'])}"]
            if role_split.get("user_refined") else []
        ),
        "",
        "## 코드 근거",
        "",
        "| 상태 | Commit | 파일 | 비고 |",
        "|---|---|---|---|",
        *(
            [f"| current | `{(feature.get('end_commit') or feature.get('baseline_commit') or '')[:10]}` | `{fp}` | feature diff |" for fp in file_list]
            or [f"| current | `{(feature.get('end_commit') or feature.get('baseline_commit') or '')[:10]}` | - | {review_path or feature['id']} |"]
        ),
        "",
        "## 기술 결정과 대안",
        "",
        *(
            [f"- **[{d.get('decided_by', 'human')}] {d['question']}** → `{d['chosen_option']}`: {d['reason']} (`decision:{d['id']}`)" for d in decisions]
            or [f"- {alt}" for alt in (review.get("alternatives") or [])]
            or ["- 기록된 설계 결정 없음"]
        ),
        "",
        "## 디버깅 사례",
        "",
        *(
            [f"- **{d['symptom']}** · 검증: {d['verification']} · 결과: {d.get('outcome') or d.get('status')} (`debug:{d['id']}`)" for d in debug_attempts]
            or ["- 기록된 디버깅 사례 없음"]
        ),
        "",
        "## 아직 불확실한 내용",
        "",
        *([f"- {q}" for q in unresolved] or ["- 없음"]),
        "",
        "## 챕터에서 금지할 주장",
        "",
        "- 위 근거(커밋·파일·결정·디버깅 기록)에 없는 시나리오를 실제 경험처럼 서술하지 않는다.",
        "",
    ]
    return "\n".join(lines)


def export_book_evidence_bundle(
    vault: Path,
    feature: dict[str, Any],
    content: str,
    base_dir: Path = Path("dev/wiki"),
) -> tuple[str, str]:
    """Write a book-evidence bundle under <base_dir>/projects/<project_slug>/book-evidence/."""
    filename = f"{feature['id']}-{_filename_slug(feature['title'])}.md"
    relative = base_dir / "projects" / feature["project_slug"] / "book-evidence" / filename
    destination = (vault / relative).resolve()
    vault_resolved = vault.resolve()
    if vault_resolved not in destination.parents:
        raise ValueError("resolved Obsidian path escapes the configured vault")
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return str(relative), digest
