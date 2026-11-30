#!/bin/bash
# Always-on Momentum on Alex's Mac, in the background. Run once after setup-macos.sh:   bash always-on-mac.command
#
# It runs as a background service of macOS: it starts when the Mac starts (no one has to log in or open anything),
# restarts if it stops, and keeps the Mac from going to sleep on its own while it runs. It uses a browser of its own,
# without a window, for Momentum: your own Chrome is never touched, and no tab is ever brought to the front.
# Sign in to Momentum once on http://127.0.0.1:8765 (menu Autopilot) (button "Sign in to Momentum"), with your code.
# The usual dashboard stays at http://127.0.0.1:8765 and works the same, through that background browser.
set -euo pipefail
cd "$(dirname "$0")"
if [ ! -x .venv/bin/python ]; then
  echo "Run bash setup-macos.sh first."
  exit 1
fi
ME="$(id -un)"
HERE="$(pwd)"
BROWSERS="$HOME/Library/Caches/ms-playwright"
# The service runs its own copy of the tool, installed here, never the unzipped folder: macOS does not let a background
# service read Downloads, Desktop or Documents (where a zip usually ends up). Each install gets a new folder, so the
# running one is never touched until the new one is ready; older ones are removed once the new one runs.
APPDIR="$HOME/.momentum-autopilot"
NEWENV="$APPDIR/env-$(date +%Y%m%d%H%M%S)"
mkdir -p "$APPDIR"
.venv/bin/python -m venv "$NEWENV"
"$NEWENV/bin/python" -m pip install --upgrade pip
"$NEWENV/bin/python" -m pip install --no-cache-dir "$HERE"
# The background browser (Chromium), in this user's own folder.
PLAYWRIGHT_BROWSERS_PATH="$BROWSERS" "$NEWENV/bin/python" -m playwright install chromium
mkdir -p "$HOME/Library/Logs"

# An earlier version started at login with a window: replace it.
OLD="$HOME/Library/LaunchAgents/com.momentum.autopilot.plist"
if [ -f "$OLD" ]; then launchctl unload "$OLD" 2>/dev/null || true; rm -f "$OLD"; fi
bash stop-macos.sh || true

# Only for the automated macOS check (a fake Momentum): extra browser settings passed through to the service.
EXTRA_ENV=""
if [ -n "${MOMENTUM_BROWSER_ARGS:-}" ]; then
  EXTRA_ENV="
    <key>MOMENTUM_BROWSER_ARGS</key><string>${MOMENTUM_BROWSER_ARGS}</string>"
fi
PLIST="/Library/LaunchDaemons/com.momentum.autopilot.plist"
TMP="$(mktemp)"
cat > "$TMP" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.momentum.autopilot</string>
  <key>UserName</key><string>$ME</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/caffeinate</string><string>-is</string>
    <string>$NEWENV/bin/python</string><string>-m</string><string>momentum.server</string><string>--always-on</string><string>--headless</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>HOME</key><string>$HOME</string>
    <key>PLAYWRIGHT_BROWSERS_PATH</key><string>$BROWSERS</string>$EXTRA_ENV
  </dict>
  <key>WorkingDirectory</key><string>$APPDIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>15</integer>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/momentum-autopilot.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/momentum-autopilot.log</string>
</dict></plist>
EOF
echo "macOS asks for your Mac password once, to start the tool with the Mac itself:"
sudo launchctl unload "$PLIST" 2>/dev/null || true
sudo cp "$TMP" "$PLIST"
sudo chown root:wheel "$PLIST"
sudo chmod 644 "$PLIST"
rm -f "$TMP"
sudo launchctl load -w "$PLIST"
# The service now runs this build: earlier installs go.
for OLDENV in "$APPDIR"/env-*; do
  [ "$OLDENV" = "$NEWENV" ] || rm -rf "$OLDENV"
done

echo
if [ -n "${MOMENTUM_UPDATING:-}" ]; then
  echo "The background service now runs this build (installed in $NEWENV). Your Momentum sign-in is kept."
  exit 0
fi
echo "Done. Momentum Autopilot runs in the background and starts again by itself whenever the Mac starts."
echo "1. Open http://127.0.0.1:8765 (menu Autopilot), click \"Sign in to Momentum\" and sign in there once, with your code"
echo "   (tick \"remember this device\" if Momentum offers it)."
echo "2. The dashboard is at http://127.0.0.1:8765 as before. Your own Chrome is not used and nothing comes to the front."
echo "Keep the Mac plugged in; a closed MacBook lid still puts it to sleep."
echo "To stop it for good: sudo launchctl unload -w $PLIST"
