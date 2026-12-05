#!/usr/bin/env bash
# Idempotent deploy of send-as-relay on Arthur. Run as root:
#   ssh hetzner "cd /opt/arthur-infrastructure && git pull origin main && bash deploy/send-as-relay/deploy.sh"
# Safe to rerun: the env file is never overwritten. Runbook: docs/send-as-relay.md.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
APP=/opt/send-as-relay
ENV_FILE=/etc/send-as-relay.env

python3 -c 'import sys; assert sys.version_info >= (3, 8), sys.version'
id sendas >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin sendas

# Tests first: a broken build never replaces the running copy.
(cd "$HERE" && PYTHONDONTWRITEBYTECODE=1 python3 -m unittest -q test_send_as_relay 2>&1 | tail -3)
install -d -m 755 "$APP"
install -m 644 "$HERE/send_as_relay.py" "$APP/send_as_relay.py"

if [ ! -f "$ENV_FILE" ]; then
  install -m 600 -o root -g root "$HERE/env.example" "$ENV_FILE"
  echo "Created $ENV_FILE. Fill in GMAIL_USER, GMAIL_APP_PASSWORD and SMTP_PASSWORD, then rerun."
fi

# Settings added after first install: append if missing, never touch existing values.
grep -q '^AUTO_MARKER=' "$ENV_FILE" || printf '\n# Reply from the address the original was sent to.\nAUTO_MARKER=as.reply@joeclark.photo\nAUTO_DEFAULT=as.studio@joeclark.photo\n' >> "$ENV_FILE"
grep -q '^HEARTBEAT_URL=' "$ENV_FILE" || printf '\n# healthchecks.io ping URL (empty: no heartbeat).\nHEARTBEAT_URL=\n' >> "$ENV_FILE"

install -m 644 "$HERE/send-as-relay.service" /etc/systemd/system/send-as-relay.service
systemctl daemon-reload
systemctl enable --quiet send-as-relay

if grep -q '^GMAIL_APP_PASSWORD=.' "$ENV_FILE" && grep -q '^SMTP_PASSWORD=.' "$ENV_FILE" \
   && grep -q '^GMAIL_USER=.' "$ENV_FILE"; then
  # Log in to both sides once as the service user before (re)starting.
  systemd-run --quiet --wait --pipe --collect -p User=sendas -p EnvironmentFile="$ENV_FILE" \
    -p StateDirectory=send-as-relay -p WorkingDirectory=/var/lib/send-as-relay \
    /usr/bin/python3 "$APP/send_as_relay.py" --check
  systemctl restart send-as-relay
  sleep 3
  systemctl is-active --quiet send-as-relay && echo "send-as-relay is up ($(grep '^DRY_RUN=' "$ENV_FILE"))."
  journalctl -u send-as-relay -n 5 --no-pager
else
  systemctl stop send-as-relay 2>/dev/null || true
  echo "Secrets not set in $ENV_FILE; service installed but not started."
fi
