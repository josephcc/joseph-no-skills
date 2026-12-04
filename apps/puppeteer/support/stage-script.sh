#!/bin/bash
# Stages the script an app build carries, with its screenshots, into DEST (a folder named Script,
# which the app finds with Bundle.main.url(forResource:"script", subdirectory:"Script")):
#
#   bash support/stage-script.sh build/Puppeteer.app/Contents/Resources/Script
#   PUPPETEER_SCRIPT=~/talks/keynote.md bash support/stage-script.sh ios/Script
#
# The script is the one PUPPETEER_SCRIPT points at, or the example. Only the screenshots it
# actually references come along, each at the path it uses, so <img src="shots/x.jpg"> resolves on
# a device that has never seen your repo.
set -euo pipefail
cd "$(dirname "$0")/.."
DEST="$1"
SCRIPT="${PUPPETEER_SCRIPT:-examples/example-script.md}"
if [ ! -f "$SCRIPT" ]; then
  echo "No script at $SCRIPT (PUPPETEER_SCRIPT points at it)." >&2
  exit 1
fi
rm -rf "$DEST"
mkdir -p "$DEST"
python3 - "$SCRIPT" "$DEST" <<'EOF'
import os, re, shutil, sys
src, dest = sys.argv[1], sys.argv[2]
base = os.path.dirname(os.path.abspath(src))
shutil.copy(src, os.path.join(dest, "script.md"))
staged = missing = 0
for rel in re.findall(r'<img[^>]*\ssrc="([^"]+)"', open(src, encoding="utf-8").read()):
    if rel.startswith(("http:", "https:", "data:", "/")):
        continue
    path = os.path.join(base, rel)
    if not os.path.exists(path):
        missing += 1
        continue
    out = os.path.join(dest, rel)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    shutil.copy(path, out)
    staged += 1
note = f", {missing} not found" if missing else ""
shots = "screenshot" if staged == 1 else "screenshots"
print(f"  script: {os.path.basename(src)} ({staged} {shots}{note})")
EOF
