"""Headless model CLI boundary (Antigravity, Gemini or Codex); model output is data, never a file operation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from .redaction import safe_json


BACKENDS = ("agy", "gemini", "codex")


def _installed_backend(default: str = "gemini") -> str:
    """First supported CLI found on PATH, so a machine with only Codex still produces reviews."""
    return next((name for name in BACKENDS if shutil.which(name)), default)


def _json_text(text: str) -> str:
    # Codex returns plain text; tolerate a Markdown code fence around the JSON object.
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text.strip()


class GeminiClient:
    def __init__(self, executable: str | None = None, timeout: int = 180,
                 backend: str | None = None):
        self.backend = backend or os.getenv("LEARNING_MCP_GEMINI_BACKEND") or _installed_backend()
        if self.backend not in BACKENDS:
            raise ValueError(f"unsupported model backend: {self.backend}")
        name = executable or os.getenv("LEARNING_MCP_GEMINI_EXECUTABLE", self.backend)
        self.executable = shutil.which(name) or name
        # Codex starts an agent session per call and is slower than a single completion.
        self.timeout = max(timeout, 420) if self.backend == "codex" else timeout
        self.label = "Codex CLI" if self.backend == "codex" else "Gemini CLI"

    def generate(self, instruction: str, packet: dict[str, Any], cwd: Path,
                 schema: dict[str, Any] | None = None, *, web_search: bool = False) -> dict[str, Any]:
        if self.backend != "codex":
            project_settings = cwd / ".gemini" / "settings.json"
            project_settings.parent.mkdir(parents=True, exist_ok=True)
            core_tools = ["google_web_search"] if web_search else []
            project_settings.write_text(json.dumps({"tools": {"core": core_tools}, "mcp": {"allowed": []},
                                                    "context": {"includeDirectoryTree": False}}), encoding="utf-8")
        if web_search:
            search_tool = {"agy": "search_web", "codex": "web_search"}.get(self.backend, "google_web_search")
            boundary = (
                f"Return exactly one JSON object, without Markdown. Use only {search_tool}. "
                "Do not open URLs, access files, execute commands, drive a browser, or use MCP tools. "
                "Use URLs shown directly in live search results and never invent or reconstruct a URL. "
            )
            label = "Topics"
        else:
            boundary = (
                "Return exactly one JSON object, without Markdown. Do not use tools or access files. "
                "Use only the evidence JSON supplied here. Never invent evidence refs. "
            )
            label = "Evidence"
        prompt = boundary + "\n\n" + instruction + f"\n\n{label}:\n" + safe_json(packet)
        output_path = cwd / "codex-last-message.txt"
        if self.backend == "codex" and schema:
            # Codex gets no --output-schema, so the expected shape and value ranges go in the prompt.
            prompt += "\n\nThe JSON object must conform to this JSON Schema:\n" + json.dumps(schema, ensure_ascii=False)
        if self.backend == "codex":
            # Read-only sandbox in an empty scratch directory; the answer is the final message only.
            # No --output-schema: the review schemas are not strict-mode schemas, and callers validate.
            command = [self.executable, *(["--search"] if web_search else []), "exec",
                       "--sandbox", "read-only", "--skip-git-repo-check", "--ephemeral", "--ignore-rules",
                       "--color", "never", "-C", str(cwd), "-o", str(output_path)]
            model = os.getenv("LEARNING_MCP_CODEX_MODEL")
            if model:
                command.extend(["-m", model])
            command.append("-")
            input_text = prompt
        elif self.backend == "agy":
            schema_path = cwd / "response-schema.json"
            schema_path.write_text(json.dumps(schema or {"type": "object"}), encoding="utf-8")
            command = [self.executable, "--input-format", "stream-json", "--output-format", "stream-json",
                       "--sandbox",
                       "--model", os.getenv("LEARNING_MCP_GEMINI_MODEL", "gemini-3.8-flash-medium"),
                       "--json-schema", str(schema_path)]
            input_text = json.dumps({"event": "user", "message": {"content": prompt}}, ensure_ascii=False) + "\n"
        else:
            command = [self.executable, "--output-format", "json", "--skip-trust"]
            if web_search:
                command.extend(["--approval-mode", "plan", "--allowed-tools", "google_web_search"])
            command.extend(["--prompt", prompt])
            input_text = None
        try:
            result = subprocess.run(
                command,
                input=input_text,
                cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=self.timeout, check=False,
            )
        except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError(f"{self.label} unavailable: {exc}") from exc
        if result.returncode:
            # Codex logs its whole session to stderr; the cause of a failure is at the end.
            detail = result.stderr[-1000:] if self.backend == "codex" else result.stderr[:1000]
            raise RuntimeError(f"{self.label} exited {result.returncode}: {detail}")
        if self.backend == "codex":
            try:
                output = json.loads(_json_text(output_path.read_text(encoding="utf-8")))
            except OSError as exc:
                raise RuntimeError(f"Codex CLI wrote no final message: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise ValueError(f"Codex response is malformed JSON at {exc.pos}") from exc
            if not isinstance(output, dict):
                raise ValueError("Codex response must be an object")
            return output
        try:
            if self.backend == "agy":
                records = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
                outcomes = [record["result"] for record in records if record.get("event") == "result"]
                envelope = outcomes[-1] if outcomes else {}
            else:
                envelope = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Gemini CLI envelope is malformed JSON at {exc.pos}") from exc
        if envelope.get("status") == "ERROR" or envelope.get("error"):
            raise RuntimeError(f"Gemini CLI error: {str(envelope.get('error'))[:1000]}")
        response = envelope.get("structured_output") or envelope.get("response")
        try:
            output = json.loads(response) if isinstance(response, str) else response
        except json.JSONDecodeError as exc:
            raise ValueError(f"Gemini response is malformed JSON at {exc.pos}") from exc
        if not isinstance(output, dict):
            raise ValueError("Gemini response must be an object "
                             f"(status={envelope.get('status')}, keys={sorted(envelope)}, "
                             f"structured={type(envelope.get('structured_output')).__name__}, "
                             f"response={type(envelope.get('response')).__name__})")
        return output


class OfficialDocsClient(GeminiClient):
    """Dedicated read-only web-search client for official technical sources."""

    def __init__(self, executable: str | None = None, timeout: int = 180):
        executable = executable or os.getenv("LEARNING_MCP_OFFICIAL_DOCS_EXECUTABLE")
        # Antigravity stays the default; Codex web search covers machines without it.
        backend = os.getenv("LEARNING_MCP_OFFICIAL_DOCS_BACKEND") or (
            "agy" if executable or shutil.which("agy") or not shutil.which("codex") else "codex")
        super().__init__(executable=executable or backend, timeout=timeout, backend=backend)
