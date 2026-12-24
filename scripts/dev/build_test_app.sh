#!/bin/bash
# Build Kage.app with the pages inside it, so it opens without the Vite server. It runs this checkout's Python backend.
#   scripts/dev/build_test_app.sh OUT/Kage.app
# Signed with the developer certificate when there is one: macOS then keeps the permissions (microphone, accessibility)
# given to the app. Unsigned, every build is a new program to it, and all of them are asked for again.
set -euo pipefail
app=${1:?where to put Kage.app}
cd "$(dirname "$0")/../../kage-avatar"
npm run build
cd src-tauri
# The packaged backend (dist/kage-server) belongs to a release; this build does not need it.
TAURI_CONFIG='{"bundle":{"resources":[]}}' cargo build -j 4 --features tauri/custom-protocol
target=${CARGO_TARGET_DIR:-target}
mkdir -p "$app/Contents/MacOS"
cp "$target/debug/kage-avatar" "$app/Contents/MacOS/kage-avatar.new"
mv "$app/Contents/MacOS/kage-avatar.new" "$app/Contents/MacOS/kage-avatar"
mkdir -p "$app/Contents/Resources"
cp icons/icon.icns "$app/Contents/Resources/icon.icns"
cp ../../scripts/dev/test-app-Info.plist "$app/Contents/Info.plist"
swiftc -O kage-mic.swift -o "$app/Contents/MacOS/kage-mic"
identity=$(security find-identity -v -p codesigning | awk '/Apple Development/ {print $2; exit}')
codesign --force --sign "${identity:--}" "$app/Contents/MacOS/kage-mic"
codesign --force --sign "${identity:--}" "$app"
