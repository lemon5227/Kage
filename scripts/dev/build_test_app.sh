#!/bin/bash
# Build Kage.app with the pages inside it, so it opens without the Vite server. It runs this checkout's Python backend.
#   scripts/dev/build_test_app.sh OUT/Kage.app
# macOS asks again for the microphone and folders after each build: the program is a new one to it.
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
[ -f "$app/Contents/Info.plist" ] || cp ../../scripts/dev/test-app-Info.plist "$app/Contents/Info.plist"
codesign --force --sign - "$app"
