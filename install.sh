#!/usr/bin/env bash
set -euo pipefail

REPO_URL="${V0X_GIT_URL:-git+https://github.com/MartinWZX/V0x.git}"
TARGET="${V0X_TARGET:-all}"

if command -v uv >/dev/null 2>&1; then
  echo "[v0x] Installing CLI via uv tool install..."
  uv tool install --force "${REPO_URL}"
elif command -v pipx >/dev/null 2>&1; then
  echo "[v0x] Installing CLI via pipx..."
  pipx install --force "${REPO_URL}"
else
  echo "[v0x] Error: neither 'uv' nor 'pipx' was found on PATH." >&2
  echo "[v0x] Install uv first: curl -LsSf https://astral.sh/uv/install.sh | sh" >&2
  exit 1
fi

V0X_BIN="$(command -v v0x || true)"
if [ -z "${V0X_BIN}" ] && [ -x "${HOME}/.local/bin/v0x" ]; then
  V0X_BIN="${HOME}/.local/bin/v0x"
fi

if [ -n "${V0X_BIN}" ]; then
  echo "[v0x] Registering /v0x (\$v0x) skills globally for target=${TARGET}..."
  "${V0X_BIN}" setup --global --target "${TARGET}"
else
  echo "[v0x] Registering /v0x (\$v0x) skills globally via uv tool run..."
  uv tool run --from "${REPO_URL}" v0x setup --global --target "${TARGET}"
fi

echo ""
echo "[v0x] Installation complete!"
echo "  - Explicit invocation: /v0x (Antigravity / Claude Code / Cursor) or \$v0x (Codex)"
echo "  - Examples: /v0x | /v0x <your goal or change request> (AI handles auto-detection, Grill-me & threshold)"
