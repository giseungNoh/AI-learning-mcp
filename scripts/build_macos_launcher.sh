#!/usr/bin/env bash
set -euo pipefail

# Build a lightweight macOS .app launcher for Learning MCP.
# Usage:
#   ./scripts/build_macos_launcher.sh [https://your-app.vercel.app]

REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"
APP_NAME="Learning MCP"
OUT_DIR="${REPO_DIR}/dist"
APP_DIR="${OUT_DIR}/${APP_NAME}.app"
CONTENTS_DIR="${APP_DIR}/Contents"
MACOS_DIR="${CONTENTS_DIR}/MacOS"
RESOURCES_DIR="${CONTENTS_DIR}/Resources"
TARGET_URL="${1:-}"

rm -rf "${APP_DIR}"
mkdir -p "${MACOS_DIR}" "${RESOURCES_DIR}"

if [[ -f "${REPO_DIR}/scripts/assets/AppIcon.icns" ]]; then
  cp "${REPO_DIR}/scripts/assets/AppIcon.icns" "${RESOURCES_DIR}/AppIcon.icns"
fi

cat > "${CONTENTS_DIR}/Info.plist" << 'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>Learning MCP</string>
  <key>CFBundleDisplayName</key>
  <string>Learning MCP</string>
  <key>CFBundleIdentifier</key>
  <string>com.learningmcp.launcher</string>
  <key>CFBundleVersion</key>
  <string>0.1.0</string>
  <key>CFBundleShortVersionString</key>
  <string>0.1.0</string>
  <key>CFBundleExecutable</key>
  <string>learning-mcp-launcher</string>
  <key>CFBundleIconFile</key>
  <string>AppIcon</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>LSUIElement</key>
  <false/>
</dict>
</plist>
PLIST

if [[ -n "${TARGET_URL}" ]]; then
  mkdir -p "${HOME}/.config/learning-mcp" 2>/dev/null || true
  printf '%s\n' "${TARGET_URL}" > "${RESOURCES_DIR}/default_url.txt"
fi

cat > "${RESOURCES_DIR}/launch.sh" << 'LAUNCHER'
#!/usr/bin/env bash
set -euo pipefail

APP_ROOT="$(cd "$(dirname "$0")/.." && pwd)"
CONFIG_URL_FILE="${HOME}/.config/learning-mcp/web_url"
DEFAULT_URL_FILE="${APP_ROOT}/Resources/default_url.txt"
URL=""

if [[ -f "${CONFIG_URL_FILE}" ]]; then
  URL="$(tr -d '[:space:]' < "${CONFIG_URL_FILE}")"
elif [[ -f "${DEFAULT_URL_FILE}" ]]; then
  URL="$(tr -d '[:space:]' < "${DEFAULT_URL_FILE}")"
fi

if [[ -z "${URL}" ]]; then
  URL="http://127.0.0.1:8765"
  REPO_DIR="__REPO_DIR__"
  if ! /usr/bin/nc -z 127.0.0.1 8765 >/dev/null 2>&1; then
    LOG_DIR="${HOME}/Library/Logs/LearningMCP"
    mkdir -p "${LOG_DIR}"
    nohup "${REPO_DIR}/.venv/bin/python" -m learning_mcp.web.app --env-file "${REPO_DIR}/.env" --port 8765 \
      >"${LOG_DIR}/web.log" 2>&1 &
    for _ in $(seq 1 20); do
      if /usr/bin/nc -z 127.0.0.1 8765 >/dev/null 2>&1; then
        break
      fi
      sleep 0.25
    done
  fi
fi

CHROME_BIN="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
if [[ -x "${CHROME_BIN}" ]]; then
  exec "${CHROME_BIN}" --app="${URL}"
else
  exec /usr/bin/open "${URL}"
fi
LAUNCHER

/usr/bin/sed -i '' "s|__REPO_DIR__|${REPO_DIR}|g" "${RESOURCES_DIR}/launch.sh"
chmod +x "${RESOURCES_DIR}/launch.sh"

TMP_C="$(mktemp /tmp/learning_mcp_launcher.XXXXXX.c)"
cat > "${TMP_C}" << 'CSRC'
#include <libgen.h>
#include <limits.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

int main(void) {
    char exe_path[PATH_MAX];
    uint32_t size = sizeof(exe_path);
    if (_NSGetExecutablePath(exe_path, &size) != 0) {
        return 1;
    }
    char resolved[PATH_MAX];
    if (!realpath(exe_path, resolved)) {
        return 1;
    }
    char *macos_dir = dirname(resolved);
    char script_path[PATH_MAX];
    snprintf(script_path, sizeof(script_path), "%s/../Resources/launch.sh", macos_dir);
    char *args[] = {"/bin/bash", script_path, NULL};
    execv("/bin/bash", args);
    return 1;
}
CSRC

/usr/bin/clang -arch "$(uname -m)" -O2 -o "${MACOS_DIR}/learning-mcp-launcher" "${TMP_C}"
rm -f "${TMP_C}"
chmod +x "${MACOS_DIR}/learning-mcp-launcher"
/usr/bin/codesign --force --deep --sign - "${APP_DIR}" >/dev/null 2>&1 || true

echo "Built: ${APP_DIR}"
if [[ -d "${HOME}/Applications" || -w "${HOME}" ]]; then
  mkdir -p "${HOME}/Applications"
  rm -rf "${HOME}/Applications/${APP_NAME}.app"
  cp -R "${APP_DIR}" "${HOME}/Applications/${APP_NAME}.app"
  echo "Installed: ${HOME}/Applications/${APP_NAME}.app"
fi
