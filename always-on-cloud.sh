#!/bin/bash
# Always-on Momentum on a cloud server (Ubuntu 22.04 or 24.04, 2 GB RAM or more).
# Run as root from the unzipped folder:   sudo bash always-on-cloud.sh
# It installs the tool in /opt/momentum, runs it as the user "momentum" (a systemd service that starts at boot and
# restarts after a crash), and puts the password-protected dashboard (with Autopilot) behind HTTPS with Caddy.
# Optional: MOMENTUM_DOMAIN=autopilot.example.com (a DNS name pointing at this server) for HTTPS on port 443.
set -euo pipefail
cd "$(dirname "$0")"
if [ "$(id -u)" != 0 ]; then echo "Run with sudo: sudo bash always-on-cloud.sh"; exit 1; fi

DOMAIN="${MOMENTUM_DOMAIN:-}"
CRM="${MOMENTUM_CRM:-}"
ACCOUNT="${MOMENTUM_ACCOUNT:-}"
APP=/opt/momentum
DATA=/var/lib/momentum
case "$(pwd -P)/" in "$APP"/*) echo "Run this from the unzipped folder of the new build, not from $APP."; exit 1;; esac

apt-get update -y
apt-get install -y python3 python3-venv python3-pip curl gnupg debian-keyring debian-archive-keyring apt-transport-https
PY=python3
if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)'; then
  # Ubuntu 22.04 comes with Python 3.10; its own Python 3.11 package is used instead.
  apt-get install -y python3.11 python3.11-venv
  PY=python3.11
fi
"$PY" -c 'import sys; assert sys.version_info >= (3, 11), "Python 3.11 or newer is required"'

id momentum >/dev/null 2>&1 || useradd --system --home "$DATA" --create-home --shell /usr/sbin/nologin momentum
mkdir -p "$APP" "$DATA"
systemctl stop momentum-autopilot 2>/dev/null || true
rm -rf "$APP/src" && mkdir -p "$APP/src" && cp -r . "$APP/src/"
rm -rf "$APP/.venv" && "$PY" -m venv "$APP/.venv"
"$APP/.venv/bin/python" -m pip install --upgrade pip
"$APP/.venv/bin/python" -m pip install --force-reinstall --no-cache-dir "$APP/src"
# Chromium for the always-on browser, with the system libraries it needs.
PLAYWRIGHT_BROWSERS_PATH="$APP/browsers" "$APP/.venv/bin/python" -m playwright install --with-deps chromium
chown -R momentum:momentum "$DATA" "$APP/browsers"
chmod 700 "$DATA"

run_as() { sudo -u momentum env MOMENTUM_HOME="$DATA" PLAYWRIGHT_BROWSERS_PATH="$APP/browsers" "$APP/.venv/bin/python" "$@"; }

if ! run_as -m momentum.setup_cli --check >/dev/null 2>&1; then
  [ -n "$CRM" ] || read -r -p "Your Momentum address (for example https://yourstore.udccrm.com): " CRM
  [ -n "$ACCOUNT" ] || read -r -p "Your name exactly as Momentum shows it at the top right: " ACCOUNT
  run_as -m momentum.setup_cli --crm "$CRM" --account "$ACCOUNT" --force
fi
echo "Choose the password for your dashboard (you will use it from your phone or laptop)."
if [ -n "${MOMENTUM_DASHBOARD_PASSWORD:-}" ]; then
  sudo -u momentum env MOMENTUM_HOME="$DATA" MOMENTUM_DASHBOARD_PASSWORD="$MOMENTUM_DASHBOARD_PASSWORD" "$APP/.venv/bin/python" -m momentum.server --set-password
else
  run_as -m momentum.server --set-password
fi

# Only for the automated check (a fake Momentum): extra browser settings passed through to the service.
EXTRA_ENV=""
if [ -n "${MOMENTUM_BROWSER_ARGS:-}" ]; then
  EXTRA_ENV="
Environment=\"MOMENTUM_BROWSER_ARGS=${MOMENTUM_BROWSER_ARGS}\""
fi
# Without a domain the page is reachable only through an SSH tunnel (127.0.0.1), so its cookie cannot require HTTPS.
EXTRA=""
[ -n "$DOMAIN" ] || EXTRA=" --insecure-cookie"
# The reconnect link in "sign in again" alerts points at this address.
[ -z "$DOMAIN" ] || EXTRA=" --public-url https://$DOMAIN"
cat > /etc/systemd/system/momentum-autopilot.service <<EOF
[Unit]
Description=Momentum Autopilot (always-on follow-ups)
After=network-online.target
Wants=network-online.target

[Service]
User=momentum
Environment=MOMENTUM_HOME=$DATA
Environment=PLAYWRIGHT_BROWSERS_PATH=$APP/browsers$EXTRA_ENV
ExecStart=$APP/.venv/bin/python -m momentum.server --always-on --headless --remote-port 8766$EXTRA
Restart=always
RestartSec=10
KillSignal=SIGINT
TimeoutStopSec=60
NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now momentum-autopilot

if [ -n "$DOMAIN" ]; then
  if ! command -v caddy >/dev/null 2>&1; then
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
    curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
    apt-get update -y && apt-get install -y caddy
  fi
  cat > /etc/caddy/Caddyfile <<EOF
$DOMAIN {
    encode gzip
    reverse_proxy 127.0.0.1:8766
}
EOF
  systemctl reload caddy || systemctl restart caddy
  echo
  echo "Done. Open https://$DOMAIN on your phone or laptop (the dashboard; Autopilot is in its menu), sign in with your password,"
else
  echo
  echo "Done. No domain was given, so the dashboard is only on this server (port 8766)."
  echo "From your computer:  ssh -L 8766:127.0.0.1:8766 <you>@<this server>   then open http://127.0.0.1:8766,"
  echo "sign in with the Autopilot password (for HTTPS from anywhere, run this again with MOMENTUM_DOMAIN=your.domain),"
fi
echo "click Sign in to Momentum and sign in with your code (tick \"remember this device\" if Momentum offers it),"
echo "then choose the text, the email and the task type in Settings."
echo "Status:  systemctl status momentum-autopilot      Logs:  journalctl -u momentum-autopilot -f"
