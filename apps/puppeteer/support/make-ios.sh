#!/bin/bash
# Builds the iPhone/iPad app and installs it on a connected device (the first one, or the one whose
# name you pass). The demo script and screenshots are bundled in, so rerun this after editing them.
#   bash support/make-ios.sh            # first connected iPhone/iPad
#   bash support/make-ios.sh "iPad"     # a device whose name contains "iPad"
set -euo pipefail
cd "$(dirname "$0")/.."
xcodegen generate --spec ios/project.yml --quiet
NAME="${1:-}"
DEST=$(xcodebuild -project ios/Prompter.xcodeproj -scheme PrompterTouch -showdestinations 2>/dev/null \
  | grep 'platform:iOS, arch' | grep -i "name:[^}]*${NAME}" | head -1 | sed -E 's/.*id:([^,]+),.*/\1/')
if [ -z "$DEST" ]; then echo "No connected iPhone/iPad${NAME:+ matching \"$NAME\"}. Plug it in, unlock it, and try again."; exit 1; fi
xcodebuild -project ios/Prompter.xcodeproj -scheme PrompterTouch -destination "id=$DEST" \
  -derivedDataPath build/ios -allowProvisioningUpdates -quiet build
xcrun devicectl device install app --device "$DEST" build/ios/Build/Products/Debug-iphoneos/Prompter.app >/dev/null
xcrun devicectl device process launch --device "$DEST" dev.local.prompter.touch >/dev/null 2>&1 \
  && echo "Installed and opened Prompter." || echo "Installed. Unlock the device and open Prompter."
