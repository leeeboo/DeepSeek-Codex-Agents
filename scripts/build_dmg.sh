#!/bin/bash
# Build-only by default. Notarization is a separate, explicitly requested operation.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
unset DEEPSEEK_API_KEY VIRTUAL_ENV UV_PROJECT_ENVIRONMENT
: "${DS_SIGN_IDENTITY:?Set the Developer ID Application certificate fingerprint}"
out="${1:?absolute output folder}"
[[ "$out" = /* && ! -L "$out" ]] || exit 64
mkdir -p "$out"
app="$out/DS 监控.app"
image="$out/DeepSeek-Codex-Agents-arm64.dmg"
if [[ "${2:-build}" == build ]]; then
  [[ ! -e "$app" && ! -e "$image" ]] || exit 65
  DS_DISTRIBUTION=1 ./monitor/build.sh "$app"
  codesign --verify --deep --strict "$app"
  /usr/bin/ditto -c -k --keepParent "$app" "$out/DSMonitor.zip"
elif [[ "$2" == image ]]; then
  [[ -d "$app" && ! -e "$image" ]] || exit 65
  codesign --verify --deep --strict "$app"
  xcrun stapler validate "$app"
  stage="$(mktemp -d "$out/.dmg.XXXXXXXX")"
  trap 'rm -rf "$stage"' EXIT
  ditto "$app" "$stage/DS 监控.app"
  ln -s /Applications "$stage/Applications"
  hdiutil create -volname "DS Monitor" -fs HFS+ -format UDZO -srcfolder "$stage" "$image"
  codesign --timestamp --sign "$DS_SIGN_IDENTITY" --identifier local.codex.deepseek.monitor.dmg "$image"
  codesign --verify --strict "$image"
else
  exit 64
fi
