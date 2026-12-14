#!/usr/bin/env bash
# Runs ON the VM (deploy.sh copies it there): unpack the release and (re)start the stack.
# Keeps deploy/gcp/.env (database password, site address, record-key master key) across releases.
set -euo pipefail
: "${SITE_ADDRESS:?}"

APP=/opt/compliance-monitor
ENV_FILE="$APP/deploy/gcp/.env"
saved="$(mktemp)"
if sudo test -f "$ENV_FILE"; then
    sudo cp "$ENV_FILE" "$saved"
fi
sudo rm -rf "$APP"
sudo mkdir -p "$APP"
sudo tar -xzf ~/release.tgz -C "$APP"

if [ -s "$saved" ]; then
    sudo mv "$saved" "$ENV_FILE"
else
    rm -f "$saved"
    # First deployment: test environment for cross-team testing (test routes and the shared
    # simulated clock on; APP_ENV=production would switch both off).
    sudo tee "$ENV_FILE" >/dev/null <<EOF
# Created once by deploy/gcp/remote-up.sh. Never commit.
APP_ENV=test
ENABLE_TEST_ROUTES=true
LOG_LEVEL=INFO
WEBHOOK_ALLOW_PRIVATE_NETWORKS=false
POSTGRES_PASSWORD=$(openssl rand -hex 24)
SITE_ADDRESS=${SITE_ADDRESS}
EOF
fi
# REQ-16: the master key that wraps each event's record key. Created once, before the API first
# runs migration 0012 (which seals existing personal data with it), and kept across releases
# like the database password. Losing it makes all sealed personal data unreadable.
if ! sudo grep -q '^RECORD_KEY_MASTER_KEY=' "$ENV_FILE"; then
    echo "RECORD_KEY_MASTER_KEY=$(openssl rand -base64 32)" | sudo tee -a "$ENV_FILE" >/dev/null
fi
sudo chmod 600 "$ENV_FILE"

# Other teams' keys for the tester, one entry per target URL (cross-team-testing.md §2a). Kept
# outside $APP so releases don't delete it, and created before compose starts: a missing bind
# source would be created as a directory. Readable only by root and the tester (uid 1000).
TARGETS_FILE=/etc/compliance-monitor/tester-targets.json
sudo mkdir -p "$(dirname "$TARGETS_FILE")"
if ! sudo test -f "$TARGETS_FILE"; then
    echo '{}' | sudo tee "$TARGETS_FILE" >/dev/null
fi
sudo chown 1000:1000 "$TARGETS_FILE"
sudo chmod 600 "$TARGETS_FILE"

cd "$APP/deploy/gcp"
# GIT_SHA (from deploy.sh) is baked into the images and shown on GET /v1/meta (#45).
sudo env GIT_SHA="${GIT_SHA:-unknown}" docker compose up -d --build --remove-orphans

for attempt in $(seq 1 60); do
    if sudo docker compose exec -T api python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz')" 2>/dev/null; then
        break
    fi
    [ "$attempt" -eq 60 ] && { echo "API did not become healthy" >&2; sudo docker compose logs --tail 50 api >&2; exit 1; }
    sleep 5
done
sudo docker compose ps --format "table {{.Service}}\t{{.Status}}"

# Daily database backup and external-anchor copy at 03:17 UTC (deploy/gcp/backup.sh, Phase 6).
sudo install -m 755 "$APP/deploy/gcp/backup.sh" /usr/local/bin/compliance-backup
echo "17 3 * * * root /usr/local/bin/compliance-backup >> /var/log/compliance-backup.log 2>&1" \
    | sudo tee /etc/cron.d/compliance-backup >/dev/null
