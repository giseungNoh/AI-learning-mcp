from __future__ import annotations

import unittest

from learning_mcp.learning import _MAX_FILE_DIFF, _code_changes
from learning_mcp.obsidian import _format_concept_bullet, _format_key_changes
from learning_mcp.schemas import validate_feature_review


def diff(path: str, body: str = "+new line") -> str:
    return f"diff --git a/{path} b/{path}\nindex 1..2 100644\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n{body}\n"


def row(summary: str, content: str) -> dict:
    return {"id": 1, "kind": "git-snapshot", "summary": summary, "content": content, "source_ref": f"F-1:{summary}"}


OWNERSHIP = {area: {"label": "shared", "confidence": 0.5, "reason": "기록", "evidence_refs": []}
             for area in ("requirements", "architecture", "implementation", "debugging", "testing")}


class CodeChangesTests(unittest.TestCase):
    def test_mentioned_source_files_come_before_data_files(self):
        working = diff("data/project.json") + diff("util.py") + diff("captions.py") + diff(".env", "+SECRET=1")
        changes = _code_changes([row("git:working-final", working)], None, mentions="captions.py 수정")
        self.assertEqual([c["file"] for c in changes], ["captions.py", "util.py", "data/project.json"])
        self.assertTrue(changes[0]["diff"].startswith("@@"))
        self.assertEqual(changes[0]["ref"], "F-1:git:working-final")

    def test_committed_diff_wins_and_binary_or_huge_files_are_bounded(self):
        committed = diff("a.py", "+committed")
        working = diff("a.py", "+working") + diff("big.py", "+" + "x" * (_MAX_FILE_DIFF * 2)) + (
            "diff --git a/img.png b/img.png\nGIT binary patch\nliteral 1\n")
        changes = _code_changes([row("git:working-final", working), row("git:feature-diff", committed)], None)
        by_file = {c["file"]: c["diff"] for c in changes}
        self.assertIn("+committed", by_file["a.py"])
        self.assertNotIn("img.png", by_file)
        self.assertTrue(by_file["big.py"].endswith("(diff truncated)"))


class ReviewShapeTests(unittest.TestCase):
    def review(self, **extra):
        return {"summary": "요약", "code_flow": "1. 실행", "ownership": OWNERSHIP,
                "alternatives": [], "weaknesses": [], "next_topics": []} | extra

    def test_study_aids_are_kept_and_trimmed_not_rejected(self):
        result = validate_feature_review(self.review(
            tags=["#동적 계획법", "동적 계획법", " 자막 ", 3, "x" * 80],
            key_changes=[{"file": "a.py", "what_changed": "w", "why": "y", "code": "\n  line()\n" + "z" * 5000},
                         {"what_changed": "파일 없음"}],
            concepts=[{"name": "DP", "intuition": "i", "explanation": "e", "example": "x", "pitfalls": "p",
                       "code_snippet": "\n  f()\n"}],
        ), set())
        self.assertEqual(result["tags"], ["동적 계획법", "자막", "x" * 30])
        self.assertEqual(len(result["key_changes"]), 1)
        self.assertTrue(result["key_changes"][0]["code"].startswith("  line()"))
        self.assertEqual(len(result["key_changes"][0]["code"]), 3000)
        self.assertEqual(result["concepts"][0]["code_snippet"], "  f()")
        self.assertEqual(result["concepts"][0]["explanation"], "e")

    def test_reviews_without_study_aids_still_validate(self):
        result = validate_feature_review(self.review(), set())
        self.assertEqual((result["tags"], result["key_changes"]), ([], []))


class ObsidianNoteTests(unittest.TestCase):
    def test_key_changes_and_concepts_render_code_blocks(self):
        lines = _format_key_changes({"key_changes": [
            {"file": "web/app.js", "what_changed": "textarea로 변경", "why": "줄바꿈 유지", "code": "a ``` b"}]})
        text = "\n".join(lines)
        self.assertIn("## 바뀐 코드", text)
        self.assertIn("### `web/app.js`", text)
        self.assertIn("````javascript", text)  # fence grows past the backticks inside the code
        self.assertEqual(_format_key_changes({}), [])
        bullet = _format_concept_bullet({"name": "DP", "intuition": "작게 나눠 푼다", "explanation": "설명",
                                         "code_snippet": "f()", "code_location": "a.py"})
        self.assertIn("- 자세히: 설명", bullet)
        self.assertIn("```python", bullet)
        self.assertEqual(_format_concept_bullet({"name": "DP", "intuition": "i"}), "- **DP**: i")


if __name__ == "__main__":
    unittest.main()
