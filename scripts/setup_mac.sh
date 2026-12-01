#!/usr/bin/env bash
set -euo pipefail

# One-command macOS setup for Learning MCP (venv, DB init, Gemini CLI, Codex, Worker autostart, .app launcher).
# Usage:
#   ./scripts/setup_mac.sh [WEB_URL]

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
WEB_URL="${1:-${LEARNING_MCP_WEB_PUBLIC_URL:-https://ai-learning-mcp.vercel.app}}"
DEFAULT_VAULT="${HOME}/Library/Mobile Documents/iCloud~md~obsidian/Documents/Obsidian Vault"
OBSIDIAN_VAULT="${LEARNING_MCP_OBSIDIAN_VAULT:-}"
if [[ -z "${OBSIDIAN_VAULT}" && -d "${DEFAULT_VAULT}" ]]; then
  OBSIDIAN_VAULT="${DEFAULT_VAULT}"
fi
OBSIDIAN_BASE_DIR="${LEARNING_MCP_OBSIDIAN_BASE_DIR:-dev/wiki}"

echo "==> [1/6] Python 환경 준비 (.venv)"
if [[ ! -x "${REPO_DIR}/.venv/bin/python" ]]; then
  if command -v uv >/dev/null 2>&1; then
    (cd "${REPO_DIR}" && uv venv .venv && uv pip install --python .venv/bin/python -e .)
  else
    PYTHON_BIN="$(command -v python3.12 || command -v python3.11 || command -v python3)"
    "${PYTHON_BIN}" -m venv "${REPO_DIR}/.venv"
    "${REPO_DIR}/.venv/bin/pip" install --upgrade pip
    "${REPO_DIR}/.venv/bin/pip" install -e "${REPO_DIR}"
  fi
fi

echo "==> [2/6] 로컬 SQLite DB 초기화"
"${REPO_DIR}/.venv/bin/learning-mcp-cli" init >/dev/null

echo "==> [3/6] Gemini CLI MCP 및 자동 기록 규칙 등록"
mkdir -p "${HOME}/.gemini"
"${REPO_DIR}/.venv/bin/python" - <<PY
import json
from pathlib import Path

settings_path = Path.home() / ".gemini" / "settings.json"
data = json.loads(settings_path.read_text(encoding="utf-8")) if settings_path.is_file() else {}
env = {
    "LEARNING_MCP_HOME": "${REPO_DIR}",
    "LEARNING_MCP_DB": "${REPO_DIR}/data/learning.db",
}
if "${OBSIDIAN_VAULT}":
    env["LEARNING_MCP_OBSIDIAN_VAULT"] = "${OBSIDIAN_VAULT}"
    env["LEARNING_MCP_OBSIDIAN_BASE_DIR"] = "${OBSIDIAN_BASE_DIR}"
data.setdefault("mcpServers", {})["learning-mcp"] = {
    "command": "${REPO_DIR}/.venv/bin/learning-mcp",
    "args": [],
    "env": env,
}
settings_path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY
cp "${REPO_DIR}/config/GEMINI.md" "${HOME}/.gemini/GEMINI.md"

echo "==> [4/6] Codex CLI MCP 등록 (설치된 경우)"
if command -v codex >/dev/null 2>&1; then
  codex mcp remove learning-mcp >/dev/null 2>&1 || true
  if [[ -n "${OBSIDIAN_VAULT}" ]]; then
    codex mcp add learning-mcp \
      --env "LEARNING_MCP_HOME=${REPO_DIR}" \
      --env "LEARNING_MCP_DB=${REPO_DIR}/data/learning.db" \
      --env "LEARNING_MCP_OBSIDIAN_VAULT=${OBSIDIAN_VAULT}" \
      --env "LEARNING_MCP_OBSIDIAN_BASE_DIR=${OBSIDIAN_BASE_DIR}" \
      -- "${REPO_DIR}/.venv/bin/learning-mcp" >/dev/null
  else
    codex mcp add learning-mcp \
      --env "LEARNING_MCP_HOME=${REPO_DIR}" \
      --env "LEARNING_MCP_DB=${REPO_DIR}/data/learning.db" \
      -- "${REPO_DIR}/.venv/bin/learning-mcp" >/dev/null
  fi
  echo "    Codex MCP 등록 완료 (규칙 파일 참고: ${REPO_DIR}/config/CODEX_AGENTS.md)"
else
  echo "    codex 명령을 찾지 못해 건너뛰었습니다."
fi

echo "==> [5/6] 백그라운드 Worker 상시 실행 등록 (LaunchAgent)"
if [[ -n "${OBSIDIAN_VAULT}" ]]; then
  LEARNING_MCP_HOME="${REPO_DIR}" \
  LEARNING_MCP_DB="${REPO_DIR}/data/learning.db" \
  LEARNING_MCP_OBSIDIAN_VAULT="${OBSIDIAN_VAULT}" \
  LEARNING_MCP_OBSIDIAN_BASE_DIR="${OBSIDIAN_BASE_DIR}" \
  "${REPO_DIR}/.venv/bin/learning-mcp-cli" install-worker-autostart >/dev/null
else
  LEARNING_MCP_HOME="${REPO_DIR}" \
  LEARNING_MCP_DB="${REPO_DIR}/data/learning.db" \
  "${REPO_DIR}/.venv/bin/learning-mcp-cli" install-worker-autostart >/dev/null
fi

echo "==> [6/6] macOS 앱 런처 빌드 (${WEB_URL})"
"${REPO_DIR}/scripts/build_macos_launcher.sh" "${WEB_URL}"

echo ""
echo "✅ macOS 세팅이 완료되었습니다!"
if [[ ! -f "${HOME}/.config/learning-mcp/session.json" ]]; then
  echo "👉 마지막으로 클라우드 자동 동기화를 위해 아래 명령으로 Google 로그인을 1회 진행해 주세요:"
  echo "   cd \"${REPO_DIR}\" && .venv/bin/learning-mcp-cloud login --google"
fi
