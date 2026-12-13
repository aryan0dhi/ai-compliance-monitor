#!/usr/bin/env bash
# Runs ON the VM, daily from cron (remote-up.sh installs /etc/cron.d/compliance-backup).
#
# Dumps the database (pg_dump custom format) and copies the external ledger anchor into
# $BACKUP_DIR, keeps the last $KEEP_DAYS days, and, if BACKUP_BUCKET is set in deploy/gcp/.env,
# copies both to that Cloud Storage bucket (gs://...), which takes them off this machine.
#
# Retention and crypto-shredding (REQ-16): a dump taken before an event's record key was
# destroyed still contains that key (wrapped by the master key in .env). So erased personal data
# stays recoverable from backups for at most KEEP_DAYS (and the bucket's own lifecycle rule).
# Keep both short, and never back up .env (the master key) next to the dumps.
#
# Restore: docker compose exec -T db pg_restore -U compliance -d compliance --clean < FILE.dump
set -euo pipefail

APP=/opt/compliance-monitor
BACKUP_DIR="${BACKUP_DIR:-/var/backups/compliance}"
KEEP_DAYS="${KEEP_DAYS:-7}"
ENV_FILE="$APP/deploy/gcp/.env"
BACKUP_BUCKET="$(sed -n 's/^BACKUP_BUCKET=//p' "$ENV_FILE" 2>/dev/null || true)"

stamp="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"
cd "$APP/deploy/gcp"

dump="$BACKUP_DIR/compliance-$stamp.dump"
docker compose exec -T db pg_dump -U compliance -d compliance -Fc > "$dump.partial"
mv "$dump.partial" "$dump"

anchor="$BACKUP_DIR/ledger-head-$stamp.json"
if docker compose exec -T worker test -f /var/lib/compliance/anchor/ledger-head.json; then
    docker compose exec -T worker cat /var/lib/compliance/anchor/ledger-head.json > "$anchor"
fi

find "$BACKUP_DIR" -name 'compliance-*.dump' -mtime +"$KEEP_DAYS" -delete
find "$BACKUP_DIR" -name 'ledger-head-*.json' -mtime +"$KEEP_DAYS" -delete

if [ -n "$BACKUP_BUCKET" ]; then
    gcloud storage cp "$dump" "$BACKUP_BUCKET/"
    [ -f "$anchor" ] && gcloud storage cp "$anchor" "$BACKUP_BUCKET/"
fi
echo "backup $stamp: $(du -h "$dump" | cut -f1)${BACKUP_BUCKET:+, copied to $BACKUP_BUCKET}"
