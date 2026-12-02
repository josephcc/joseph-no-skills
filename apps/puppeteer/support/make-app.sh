#!/bin/bash
# Builds build/Prompter.app. Signs it with your Apple Development certificate if you have one, so
# macOS keeps the microphone and speech permissions across rebuilds; otherwise signs it ad hoc.
set -euo pipefail
cd "$(dirname "$0")/.."
swift build -c release --product Prompter
APP=build/Prompter.app
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp .build/release/Prompter "$APP/Contents/MacOS/Prompter"
cp support/Info.plist "$APP/Contents/Info.plist"
IDENTITY=$(security find-identity -v -p codesigning 2>/dev/null | awk '/Apple Development/ {print $2; exit}')
codesign --force --sign "${IDENTITY:--}" "$APP" >/dev/null 2>&1
if [ -n "$IDENTITY" ]; then echo "built $APP (signed with your Apple Development certificate)"; else echo "built $APP (signed ad hoc)"; fi
