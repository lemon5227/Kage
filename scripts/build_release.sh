#!/bin/bash
# Kage.app and Kage.dmg for other people: Python, the window and the two helpers inside; models are downloaded by the app.
#   PYTHON_ENV=~/miniconda3/envs/Kage scripts/build_release.sh OUT_FOLDER
# SIGN: a signing identity. Without a paid "Developer ID" (and notarization) macOS warns whoever downloads it.
set -euo pipefail
out=${1:?where to put Kage.app and Kage.dmg}
mkdir -p "$out"; out=$(cd "$out" && pwd)
cd "$(dirname "$0")/.."
root=$PWD
least=$(awk -F'"' '/minimumSystemVersion/ {print $4}' kage-avatar/src-tauri/tauri.conf.json)
helper() { swiftc -O -target "arm64-apple-macos$least" "$1" -o "$2"; }

"${PYTHON_ENV:-$HOME/miniconda3/envs/Kage}/bin/pyinstaller" kage.spec --noconfirm --distpath dist --workpath "$out/work" --log-level WARN
newest=$(find dist -name '*.so' -o -name '*.dylib' | xargs -n1 vtool -show-build 2>/dev/null | awk '/minos/ {print $2}' | sort -V | tail -1)
if [ "$(printf '%s\n' "$least" "$newest" | sort -V | tail -1)" != "$least" ]; then
  echo "a library needs macOS $newest, the app says $least"; exit 1
fi

cd kage-avatar
npm run tauri -- build --bundles app
built=${CARGO_TARGET_DIR:-src-tauri/target}/release/bundle/macos/Kage.app
rm -rf "$out/Kage.app"
ditto "$built" "$out/Kage.app"
cd "$root"
app=$out/Kage.app/Contents
helper kage-avatar/src-tauri/kage-mic.swift "$app/MacOS/kage-mic"
calendar=$app/Helpers/KageCalendar.app
mkdir -p "$calendar/Contents/MacOS"
helper tools/kage-calendar/main.swift "$calendar/Contents/MacOS/kage-calendar"
cp tools/kage-calendar/Info.plist "$calendar/Contents/Info.plist"
# Not the name of the one built by hand: macOS would take the two for one program and refuse the second.
plutil -replace CFBundleIdentifier -string com.wenbo.kage.calendar "$calendar/Contents/Info.plist"

sign=${SIGN:--}                                            # inside first, the app last
codesign --force --sign "$sign" "$calendar"
codesign --force --sign "$sign" "$app/MacOS/kage-mic"
codesign --force --sign "$sign" "$out/Kage.app"
codesign --verify --deep --strict "$out/Kage.app"

rm -rf "$out/disk" "$out/Kage.dmg"
mkdir "$out/disk"
cp -Rc "$out/Kage.app" "$out/disk/"
ln -s /Applications "$out/disk/Applications"
hdiutil create -quiet -volname Kage -srcfolder "$out/disk" -format UDZO "$out/Kage.dmg"
rm -rf "$out/disk" "$out/work"
du -sh "$out/Kage.app" "$out/Kage.dmg"
