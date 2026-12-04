#!/bin/bash
# Renders icon.svg into the two app icons. Both outputs are committed, so builds don't need this;
# rerun it only after editing icon.svg. Needs rsvg-convert and ImageMagick (brew install librsvg imagemagick).
#   iOS:  ios/Assets.xcassets/AppIcon.appiconset/AppIcon.png  (1024 square, opaque; iOS rounds it)
#   Mac:  support/icon/AppIcon.icns  (Apple's grid: an 824 rounded square on a 1024 canvas, with a shadow)
set -euo pipefail
cd "$(dirname "$0")"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

IOS=../../ios/Assets.xcassets/AppIcon.appiconset
mkdir -p "$IOS"
rsvg-convert -w 1024 -h 1024 icon.svg | magick - -alpha off "$IOS/AppIcon.png"

rsvg-convert -w 824 -h 824 icon.svg -o "$TMP/art.png"
magick "$TMP/art.png" -alpha set \( -size 824x824 xc:none -fill white -draw "roundrectangle 0,0 823,823 185,185" \) \
  -compose DstIn -composite "PNG32:$TMP/rounded.png"
magick -size 1024x1024 xc:none \
  \( "$TMP/rounded.png" -background black -shadow 35x14+0+12 \) -geometry +72+84 -composite \
  "$TMP/rounded.png" -geometry +100+100 -composite "PNG32:$TMP/mac.png"

SET="$TMP/AppIcon.iconset"
mkdir "$SET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$TMP/mac.png" --out "$SET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s * 2)) $((s * 2)) "$TMP/mac.png" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o AppIcon.icns
echo "wrote $IOS/AppIcon.png and support/icon/AppIcon.icns"
