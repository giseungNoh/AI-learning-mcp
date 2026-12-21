from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from learning_mcp.gemini_client import OfficialDocsClient


class OfficialDocsClientTests(unittest.TestCase):
    def test_uses_sandboxed_antigravity_search_without_url_reads(self) -> None:
        envelope = {
            "event": "result",
            "result": {
                "status": "SUCCESS",
                "structured_output": {"sources": []},
            },
        }
        completed = subprocess.CompletedProcess(
            args=[], returncode=0, stdout=json.dumps(envelope) + "\n", stderr=""
        )
        with tempfile.TemporaryDirectory() as raw_root, patch(
            "learning_mcp.gemini_client.subprocess.run", return_value=completed
        ) as run:
            output = OfficialDocsClient(executable="agy").generate(
                "Find official docs.",
                {"topics": [{"key": "swift", "label": "Swift Optional"}]},
                Path(raw_root),
                {"type": "object"},
                web_search=True,
            )

        self.assertEqual(output, {"sources": []})
        command = run.call_args.args[0]
        self.assertIn("--sandbox", command)
        self.assertNotIn("--dangerously-skip-permissions", command)
        prompt_event = json.loads(run.call_args.kwargs["input"].strip())
        prompt = prompt_event["message"]["content"]
        self.assertIn("Use only search_web", prompt)
        self.assertIn("Do not open URLs", prompt)

    def test_codex_backend_runs_read_only_and_reads_final_message(self) -> None:
        from learning_mcp.gemini_client import GeminiClient

        def fake_run(command, **kwargs):
            Path(command[command.index("-o") + 1]).write_text('```json\n{"summary": "요약"}\n```', encoding="utf-8")
            return subprocess.CompletedProcess(args=command, returncode=0, stdout="", stderr="")

        with tempfile.TemporaryDirectory() as raw_root, patch(
            "learning_mcp.gemini_client.subprocess.run", side_effect=fake_run
        ) as run:
            client = GeminiClient(executable="codex", backend="codex")
            output = client.generate("Summarize.", {"events": []}, Path(raw_root))
            command = run.call_args.args[0]
            self.assertEqual(output, {"summary": "요약"})
            self.assertEqual(command[1], "exec")
            self.assertEqual(command[command.index("--sandbox") + 1], "read-only")
            self.assertNotIn("--search", command)
            self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", command)
            self.assertIn("Do not use tools", run.call_args.kwargs["input"])
            self.assertFalse((Path(raw_root) / ".gemini").exists())

            client.generate("Find docs.", {"topics": []}, Path(raw_root), web_search=True)
            command = run.call_args.args[0]
            self.assertEqual(command[1:3], ["--search", "exec"])
            self.assertIn("Use only web_search", run.call_args.kwargs["input"])

    def test_codex_missing_or_invalid_output_is_reported(self) -> None:
        from learning_mcp.gemini_client import GeminiClient

        done = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with tempfile.TemporaryDirectory() as raw_root, patch(
            "learning_mcp.gemini_client.subprocess.run", return_value=done
        ):
            client = GeminiClient(executable="codex", backend="codex")
            with self.assertRaises(RuntimeError):
                client.generate("x", {}, Path(raw_root))
            (Path(raw_root) / "codex-last-message.txt").write_text("not json", encoding="utf-8")
            with self.assertRaises(ValueError):
                client.generate("x", {}, Path(raw_root))
        with self.assertRaises(ValueError):
            GeminiClient(backend="other")


if __name__ == "__main__":
    unittest.main()
