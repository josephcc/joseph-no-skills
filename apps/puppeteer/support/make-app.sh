#!/bin/bash
# Builds Puppeteer.app and installs it in /Applications (replacing the copy there), so it's in
# Launchpad and Spotlight. Signs it with your Apple Development certificate if you have one, so
# macOS keeps the microphone and speech permissions across rebuilds; otherwise signs it ad hoc.
set -euo pipefail
cd "$(dirname "$0")/.."
swift build -c release --product Puppeteer
APP=build/Puppeteer.app
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cp .build/release/Puppeteer "$APP/Contents/MacOS/Puppeteer"
cp support/Info.plist "$APP/Contents/Info.plist"
cp support/icon/AppIcon.icns "$APP/Contents/Resources/AppIcon.icns"
IDENTITY=$(security find-identity -v -p codesigning 2>/dev/null | awk '/Apple Development/ {print $2; exit}')
codesign --force --sign "${IDENTITY:--}" "$APP" >/dev/null 2>&1
# One copy only: two bundles with the same id make Spotlight and `open` pick either.
rm -rf /Applications/Puppeteer.app
mv "$APP" /Applications/Puppeteer.app
if [ -n "$IDENTITY" ]; then SIGNED="signed with your Apple Development certificate"; else SIGNED="signed ad hoc"; fi
echo "installed /Applications/Puppeteer.app ($SIGNED)"
