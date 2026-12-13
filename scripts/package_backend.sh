#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

cd "$ROOT_DIR"
poetry run pyinstaller --clean -y "$ROOT_DIR/pyinstaller/gui_api.spec"

suffix=""
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) suffix=".exe" ;;
esac

bundle_tool() {
  local name="$1" source="$2" target="$ROOT_DIR/dist/backend/$1$suffix"
  if [[ -z "$source" ]]; then
    source="$(command -v "$name$suffix")" || { echo "Missing $name" >&2; exit 1; }
  fi
  cp -L "$source" "$target"
  chmod +x "$target"
  "$target" -version
}

if [[ -n "${MEDIA_TOOLS_DIR:-}" ]]; then
  FFMPEG_BIN="$MEDIA_TOOLS_DIR/bin/ffmpeg$suffix"
  FFPROBE_BIN="$MEDIA_TOOLS_DIR/bin/ffprobe$suffix"
  cp -R "$MEDIA_TOOLS_DIR/licenses" dist/backend/
fi

bundle_tool ffmpeg "${FFMPEG_BIN:-}"
bundle_tool ffprobe "${FFPROBE_BIN:-}"
