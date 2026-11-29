#!/usr/bin/env bash
# Photo Cropper — 통합 검증 스크립트 (POSIX)

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/.." && pwd)"

resolve_app_dir() {
  for name in opencv ';opencv'; do
    if [[ -d "$REPO_ROOT/$name" ]]; then
      echo "$REPO_ROOT/$name"
      return 0
    fi
  done
  echo "App directory not found (expected opencv/ or ;opencv/)" >&2
  return 1
}

APP_DIR="$(resolve_app_dir)"
echo "==> App directory: $APP_DIR"

# Prefer the project venv when it exists so the gate runs against the
# pinned dependency set even if the ambient Python lacks them (CI has
# no .venv and falls back to PATH binaries, unchanged behavior there).
resolve_tool_path() {
  if [[ -x "$APP_DIR/.venv/bin/$1" ]]; then
    echo "$APP_DIR/.venv/bin/$1"
  else
    echo "$1"
  fi
}

PYTHON="$(resolve_tool_path python)"
RUFF="$(resolve_tool_path ruff)"
PYRIGHT="$(resolve_tool_path pyright)"
echo "==> Python: $PYTHON"

export PYTHONUTF8=1
export QT_QPA_PLATFORM=offscreen
export PHOTOCROPPER_OFFLINE=1

cd "$APP_DIR"

echo "==> compileall"
"$PYTHON" -m compileall -q photo_cropper

echo "==> selftest"
"$PYTHON" -m photo_cropper.selftest

echo "==> pytest (unit)"
"$PYTHON" -m pytest tests/test_path_validation.py tests/test_ui_fluent.py -q

echo "==> ruff"
"$RUFF" check photo_cropper

echo "==> pyright"
PYRIGHT_CONFIG="$REPO_ROOT/pyrightconfig.json"
if [[ ! -f "$PYRIGHT_CONFIG" ]]; then
  PYRIGHT_CONFIG="$APP_DIR/pyrightconfig.json"
fi
"$PYRIGHT" --project "$PYRIGHT_CONFIG"

echo "VERIFY OK"