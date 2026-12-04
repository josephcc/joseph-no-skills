#!/bin/bash
# Builds the iPhone/iPad app and installs it on a connected device (the first one, or one whose
# name or model contains what you pass), registering the device with your developer account if it
# is new. The script and its screenshots are bundled in, so rerun this after editing them.
#   bash support/make-ios.sh            # first connected iPhone/iPad, carrying the example script
#   bash support/make-ios.sh iPhone     # a connected device whose name or model contains "iPhone"
#   PUPPETEER_SCRIPT=~/talks/keynote.md bash support/make-ios.sh    # carrying your own script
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
    # "disconnected" only means no connection is open yet; one opens on demand.
    if hw.get("platform") != "iOS" or d["connectionProperties"].get("tunnelState") == "unavailable":
        continue
    if want in name.lower() or want in hw.get("marketingName", "").lower():
        print(hw["udid"], hw.get("marketingName", ""), name, sep="\t")
        break
EOF
)
if [ -z "$DEST" ]; then
  echo "No connected iPhone/iPad${NAME:+ matching \"$NAME\"}. Plug it in, unlock it, and try again."
  exit 1
fi
UDID=${DEST%%$'\t'*}
MODEL=$(echo "$DEST" | cut -f2)
echo "Building for $(echo "$DEST" | cut -f3)…"
# The script travels with the app, so it is staged before the project is generated.
bash support/stage-script.sh ios/Script
xcodegen generate --spec ios/project.yml --quiet
xcodebuild -project ios/Puppeteer.xcodeproj -scheme PuppeteerTouch -destination "id=$UDID" \
  -derivedDataPath build/ios -allowProvisioningUpdates -allowProvisioningDeviceRegistration -quiet build \
  2> >(grep -v IDERunDestination >&2)
xcrun devicectl device install app --device "$UDID" build/ios/Build/Products/Debug-iphoneos/Puppeteer.app >/dev/null
# The Apple Watch app goes straight onto a reachable watch (its iPhone would only offer it). Only
# with an iPhone: a watch pairs with an iPhone, so an iPad build leaves it alone.
WATCH=$(python3 - "$DEVICES" <<'EOF'
import json, sys
for d in json.load(open(sys.argv[1]))["result"]["devices"]:
    if d["hardwareProperties"].get("platform") == "watchOS" and d["connectionProperties"].get("tunnelState") != "unavailable":
        print(d["identifier"])
        break
EOF
)
if [ -n "$WATCH" ] && [[ "$MODEL" == iPhone* ]]; then
  if xcrun devicectl device install app --device "$WATCH" build/ios/Build/Products/Debug-watchos/Puppeteer.app >/dev/null 2>&1; then
    echo "Installed Puppeteer on the watch too."
  else
    echo "Couldn't reach the watch: raise it so its screen is on, and run this again."
  fi
fi
xcrun devicectl device process launch --device "$UDID" dev.local.prompter.touch >/dev/null 2>&1 \
  && echo "Installed and opened Puppeteer." || echo "Installed. Unlock the device and open Puppeteer."
