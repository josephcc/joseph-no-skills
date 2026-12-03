#!/bin/bash
# Builds the iPhone/iPad app and installs it on a connected device (the first one, or one whose
# name or model contains what you pass), registering the device with your developer account if it
# is new. The demo script and screenshots are bundled in, so rerun this after editing them.
#   bash support/make-ios.sh            # first connected iPhone/iPad
#   bash support/make-ios.sh iPhone     # a connected device whose name or model contains "iPhone"
set -euo pipefail
cd "$(dirname "$0")/.."
NAME="${1:-}"
DEVICES=$(mktemp)
trap 'rm -f "$DEVICES"' EXIT
xcrun devicectl list devices --json-output "$DEVICES" >/dev/null 2>&1
DEST=$(python3 - "$DEVICES" "$NAME" <<'EOF'
import json, sys
devices, want = json.load(open(sys.argv[1]))["result"]["devices"], sys.argv[2].lower()
for d in devices:
    hw, name = d["hardwareProperties"], d["deviceProperties"].get("name", "")
    if hw.get("platform") != "iOS" or d["connectionProperties"].get("tunnelState") != "connected":
        continue
    if want in name.lower() or want in hw.get("marketingName", "").lower():
        print(hw["udid"], name, sep="\t")
        break
EOF
)
if [ -z "$DEST" ]; then
  echo "No connected iPhone/iPad${NAME:+ matching \"$NAME\"}. Plug it in, unlock it, and try again."
  exit 1
fi
UDID=${DEST%%$'\t'*}
echo "Building for ${DEST#*$'\t'}…"
xcodegen generate --spec ios/project.yml --quiet
xcodebuild -project ios/Puppeteer.xcodeproj -scheme PuppeteerTouch -destination "id=$UDID" \
  -derivedDataPath build/ios -allowProvisioningUpdates -allowProvisioningDeviceRegistration -quiet build \
  2> >(grep -v IDERunDestination >&2)
xcrun devicectl device install app --device "$UDID" build/ios/Build/Products/Debug-iphoneos/Puppeteer.app >/dev/null
xcrun devicectl device process launch --device "$UDID" dev.local.prompter.touch >/dev/null 2>&1 \
  && echo "Installed and opened Puppeteer." || echo "Installed. Unlock the device and open Puppeteer."
