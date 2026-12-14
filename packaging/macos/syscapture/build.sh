#!/usr/bin/env bash
# Build flacmn-syscapture (the Mac's own sound, ScreenCaptureKit) into packaging/bin, from where the spec puts it in
# the app's bin/. Universal (arm64 and x86_64), macOS 13 or later. Needs the Xcode command line tools.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
BIN="$HERE/../../bin"
mkdir -p "$BIN"
for arch in arm64 x86_64; do
  swiftc -O -target "$arch-apple-macos13.0" -o "$HERE/.syscapture-$arch" "$HERE/main.swift"
done
lipo -create -output "$BIN/flacmn-syscapture" "$HERE/.syscapture-arm64" "$HERE/.syscapture-x86_64"
rm -f "$HERE"/.syscapture-*
codesign --force --sign - "$BIN/flacmn-syscapture" 2>/dev/null || true
echo "built $BIN/flacmn-syscapture"
