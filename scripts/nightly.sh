#!/bin/bash
# Nightly QA run. Called by launchd (scripts/com.qaagency.nightly.plist) or by hand.
# Usage: scripts/nightly.sh [client] [extra run.py args...]
set -euo pipefail
cd "$(dirname "$0")/.."
CLIENT="${1:-huspy}"; shift || true
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:$HOME/.npm-global/bin:$PATH"
[ -f .venv/bin/activate ] && source .venv/bin/activate
git pull --ff-only -q || echo "git pull skipped"
# Boot the Android emulator if android is enabled and nothing is running
if grep -A1 "^  android:" "clients/$CLIENT/apps.yaml" | grep -q "enabled: true"; then
  if ! adb devices | grep -q "emulator-"; then
    "${ANDROID_HOME:-$HOME/Library/Android/sdk}/emulator/emulator" -avd "${QA_AVD:-pixel_8_api_35}" -no-snapshot-save -no-audio >/dev/null 2>&1 &
    adb wait-for-device; sleep 30
  fi
fi
caffeinate -i python orchestrator/run.py --client "$CLIENT" --coverage smoke "$@"
