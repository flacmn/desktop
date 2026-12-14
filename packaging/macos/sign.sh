#!/usr/bin/env bash
# Sign flacmn library.app so macOS knows each build as the same app, and its privacy permissions (This Mac's sound needs
# Screen & System Audio Recording) carry over from one build to the next. An ad-hoc signature is a fingerprint of the
# build itself, so every rebuild lost the permission.
#   packaging/macos/sign.sh ["path/to/flacmn library.app"]
# Uses $FLACMN_SIGN_IDENTITY, else the first of this Mac's "Apple Development" (or "Developer ID Application")
# certificates that works, else ad-hoc (which still lets Apple Silicon run it).
set -euo pipefail
APP="${1:-$(cd "$(dirname "$0")/../.." && pwd)/dist/flacmn library.app}"
[ -d "$APP" ] || { echo "no app at $APP: build it first (pyinstaller packaging/libmn.spec)" >&2; exit 1; }
# each certificate in turn: a keychain can hold expired ones, or ones whose key can't be used (errSecInternalComponent)
IDS="${FLACMN_SIGN_IDENTITY:-$(security find-identity -v -p codesigning 2>/dev/null \
      | sed -nE 's/^ *[0-9]+\) ([0-9A-F]+) "(Developer ID Application|Apple Development): .*"$/\1/p')}"
signed=""
for id in $IDS; do
  if codesign --force --deep --sign "$id" "$APP" 2>/dev/null; then signed=$id; break; fi
  echo "couldn't sign with $id, trying the next" >&2
done
[ -n "$signed" ] || codesign --force --deep --sign - "$APP"
codesign --verify --deep --strict "$APP"
codesign -dv "$APP" 2>&1 | grep -E "^(Authority|TeamIdentifier|Signature)=" | head -2
echo "signed $APP"
