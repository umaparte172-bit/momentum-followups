#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if ! command -v python3 >/dev/null 2>&1; then
  echo "Install Python 3.11 or newer from python.org, then run this script again."
  exit 1
fi
python3 -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11 or newer is required"'
# An older copy that is still running would keep serving the old build. The background service (always-on) is paused
# for the update and started again at the end, on the new build.
DAEMON=/Library/LaunchDaemons/com.momentum.autopilot.plist
RESUME_DAEMON=""
if [ -f "$DAEMON" ]; then
  echo "Pausing the background service for the update (macOS may ask for your Mac password):"
  sudo launchctl unload "$DAEMON" || true
  RESUME_DAEMON=1
  # If the update stops partway, the background service must not stay off: start it again on the build it ran before.
  trap 'echo "The update did not finish. Starting the background service again on the build it had before."; sudo launchctl load -w "$DAEMON" || true' EXIT
fi
bash stop-macos.sh
# Files left over from an earlier build must not end up in this one.
rm -rf build momentum_followups.egg-info
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install .
.venv/bin/python -m pip install --force-reinstall --no-deps --no-cache-dir .
# Only the optional automation browser needs this; the Chrome extension works without it.
.venv/bin/python -m playwright install chromium || echo "The optional automation browser could not be installed. Sign in to CRM (the Chrome extension) still works."

# Live configuration: ask once for the account name exactly as Momentum shows it (top right, before the colon).
CONFIG="${MOMENTUM_HOME:-$HOME/.momentum-followups}/config.json"
ACCOUNT="${MOMENTUM_ACCOUNT:-}"
CRM="${MOMENTUM_CRM:-}"
if .venv/bin/python -m momentum.setup_cli --check; then
  echo "Keeping your existing configuration: $CONFIG"
else
  if [ -t 0 ]; then
    [ -n "$CRM" ] || read -r -p "Your Momentum address, as in the browser bar (for example https://yourstore.udccrm.com): " CRM
    [ -n "$ACCOUNT" ] || read -r -p "Your name exactly as Momentum shows it at the top right (for example Alex Morgan Rivera): " ACCOUNT
  fi
  if [ -n "$ACCOUNT" ] && [ -n "$CRM" ]; then
    .venv/bin/python -m momentum.setup_cli --account "$ACCOUNT" --crm "$CRM" --force
  else
    echo "Not configured yet. Run later: .venv/bin/python -m momentum.setup_cli --crm https://yourstore.udccrm.com --account \"Your Name\" --force"
  fi
fi

# Copy the Chrome extension to a visible folder.
bash install-extension-macos.command || true
echo
.venv/bin/python -c 'import momentum; from momentum.bridge import expected_version; print("Installed build", momentum.VERSION, "with Momentum Bridge", expected_version())'
if [ -n "$RESUME_DAEMON" ]; then
  # The background service runs its own installed copy: install this build for it, or macOS would keep running the old
  # one. The Momentum sign-in is kept (it lives in ~/.momentum-followups, not in the tool's folder).
  # The safety net above stays until the new install runs: if this step fails, the build from before is started again.
  MOMENTUM_UPDATING=1 bash always-on-mac.command
  trap - EXIT
  echo "The background service is running again, on this build. Dashboard: http://127.0.0.1:8765"
else
  echo "Next: in chrome://extensions click the reload arrow on Momentum Bridge (first install: Developer mode, Load unpacked,"
  echo "folder ~/MomentumBridge-extension), reload your Momentum tab, then run: bash start-macos.command"
fi
