#!/usr/bin/env bash
# Wrap dist/flacmn library.app in a drag-to-Applications disk image.
#   packaging/macos/make_dmg.sh 0.1.0
set -euo pipefail
VERSION="${1:-0.1.0}"
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
ARCH="$(uname -m)"
APP="$ROOT/dist/flacmn library.app"
OUT="$ROOT/dist/libmn-$VERSION-macos-$ARCH.dmg"
[ -d "$APP" ] || { echo "build the app first: pyinstaller packaging/libmn.spec" >&2; exit 1; }

# signed with this Mac's developer certificate if it has one, else ad-hoc (so Apple Silicon runs it at all)
bash "$ROOT/packaging/macos/sign.sh" "$APP"

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
cp -R "$APP" "$STAGE/"
ln -s /Applications "$STAGE/Applications"
cat > "$STAGE/First launch - read me.txt" <<'EOF'
flacmn library is not signed by Apple yet, so the first time:
  1. Drag flacmn library to Applications.
  2. In Applications, right-click (or Control-click) flacmn library and choose Open, then Open again.
After that it opens normally. If macOS still refuses: System Settings > Privacy & Security > "Open Anyway".
EOF
rm -f "$OUT"
hdiutil create -volname "flacmn library $VERSION" -srcfolder "$STAGE" -ov -format ULMO "$OUT" >/dev/null
echo "$OUT"
