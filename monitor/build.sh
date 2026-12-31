#!/bin/bash
set -euo pipefail
umask 077
cd "$(dirname "$0")"
target="${1:-$PWD/.build/DS 监控.app}"
[[ "$target" = /*.app && ! -e "$target" && ! -L "$target" ]] || { echo "Use a new absolute .app path" >&2; exit 1; }
swift build -c release --jobs 2
bin="$(swift build -c release --show-bin-path)"
tmp="$(mktemp -d "$PWD/.build/bundle.XXXXXXXX")"
trap 'rm -rf "$tmp"' EXIT
app="$tmp/DS 监控.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources" "$tmp/DSMonitor.iconset"
swift Icon.swift "$tmp/DSMonitor.iconset"
iconutil -c icns "$tmp/DSMonitor.iconset" -o "$app/Contents/Resources/DSMonitor.icns"
install -m 700 "$bin/DSMonitor" "$app/Contents/MacOS/DSMonitor"
cp Info.plist "$app/Contents/"
helper="$app/Contents/Helpers/DSUpdater.app"
mkdir -p "$helper/Contents/MacOS" "$helper/Contents/Resources"
install -m 700 "$bin/DSUpdater" "$helper/Contents/MacOS/DSUpdater"
cp "$app/Contents/Resources/DSMonitor.icns" "$helper/Contents/Resources/"
info="$helper/Contents/Info.plist"
cp Info.plist "$info"
plutil -replace CFBundleIdentifier -string local.codex.deepseek.updater "$info"
plutil -replace CFBundleExecutable -string DSUpdater "$info"
plutil -replace CFBundleName -string "DS 升级中心" "$info"
plutil -replace CFBundleDisplayName -string "DS 升级中心" "$info"
plutil -replace LSUIElement -bool NO "$info"
if [[ "${DS_DISTRIBUTION:-}" == 1 ]]; then
  : "${DS_SIGN_IDENTITY:?Developer ID Application required}"
  (cd .. && uv run --frozen --python 3.12 python -IB scripts/package_runtime.py "$app/Contents/Resources/Kit" --sign "$DS_SIGN_IDENTITY")
  plutil -replace CFBundleName -string "DS Control Center" "$info"
  plutil -replace CFBundleDisplayName -string "DS Control Center" "$info"
  for binary in "$helper/Contents/MacOS/DSUpdater" "$app/Contents/MacOS/DSMonitor"; do
    strip -S "$binary"
  done
  for bundle in "$helper" "$app"; do
    codesign --force --options runtime --timestamp --sign "$DS_SIGN_IDENTITY" "$bundle"
  done
  if LC_ALL=C grep -ralF "$HOME/" "$app"; then
    echo "Local path in release" >&2
    exit 1
  fi
else
  plutil -insert DSUpgradeSource -string "$(cd .. && pwd -P)" "$info"
  codesign --force --sign - --timestamp=none "$helper"
  codesign --force --sign - --timestamp=none "$app"
fi
plutil -lint "$app/Contents/Info.plist" "$info"
codesign --verify --deep --strict --verbose=2 "$app"
mv "$app" "$target"
printf '%s\n' "$target"
