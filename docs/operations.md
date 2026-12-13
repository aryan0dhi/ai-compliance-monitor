# Operations: signals, alerts, backups and recovery

The operations note from the Phase 5 milestone (Phase 2 §6.3). It covers what to watch on a
running deployment, which alerts exist, how data is (and isn't yet) backed up, how to recover,
and how to roll out a new release. Deployment mechanics are in
[deployment-gcp.md](deployment-gcp.md).

## 1. Signals to watch

| Signal | Where | Healthy | Act when |
|---|---|---|---|
| Database reachable | `GET /healthz` → `database` | `ok` (HTTP 200) | `503` |
| Last ledger verification | `GET /healthz` → `last_verification`, `last_verification_age_seconds`; `GET /v1/ledger/verifications` | `valid: true`, age under a day | `valid: false`, or age over a day (worker not checking) |
| Release and test resets | `GET /healthz` → `version` (`APP_VERSION`, else the build commit), `reset_count` | expected release | unexpected resets during a test run |
| Ledger head outside the database | `GET /healthz` → `last_verification.head_check`; anchor file in the `ledger_anchor` volume | `MATCH` | `MISMATCH` (alert raised), or `NO_ANCHOR` for more than a day |
| Worker alive | `GET /healthz` → `worker` | `ok` | `stale` or `missing`: `sudo docker compose restart worker` |
| Late reviewer notifications (REQ-04) | worker log `REQ-04: … passed their maximum delay` | absent | present: is a webhook registered and reachable? |
| Ledger integrity (REQ-06) | `ledger_alert` webhook, worker log at `CRITICAL`, `ledger_check` table | latest row `valid = true` | any failure: see §4 |
| On-demand ledger check | `python -m app.cli verify-ledger` (exit 1 if broken) or `GET /v1/ledger/verify` | `valid: true` | `valid: false` |
| Personal-data erasure (REQ-16) | `PERSONAL_DATA_ERASED` ledger entries; `record_key.destroyed_at` | appears after each event's retention | an event past `erasure_due_at` still has a key |
| Worker step failures | worker log `… failed` (gap sweep, reminders, erasure, ledger check, dispatch) | absent | repeated: read the traceback |

Logs are structured JSON: `sudo docker compose logs -f api worker` on the VM.

### Metrics (`GET /metrics`)

Prometheus text format, read from the database on every scrape, so the API and worker report one
picture and nothing resets on restart. Viewer, reviewer or admin key required (bearer token in
the scrape job); system keys get `403`. Times use the service clock.

| Metric | Audience | Meaning | Act when |
|---|---|---|---|
| `acm_events{type,state}` | customer | events by type and state | `FLAGGED` growing: reviewers not notified |
| `acm_open_monitoring_gaps` | customer | systems currently silent (REQ-02) | > 0 for long: a monitored system is down |
| `acm_incidents_awaiting_submission` | customer | serious incidents without a submitted report | rising |
| `acm_incident_deadlines_overdue` | customer | Article 73 deadlines passed, no submitted report | > 0: escalate now |
| `acm_next_incident_deadline_seconds` | customer | time to the nearest open deadline | < 1 day |
| `acm_flag_notification_latency_seconds{stat}` | customer | detection to first webhook delivery, last 24 h | `max` near 900 (REQ-04 limit) |
| `acm_webhook_deliveries{status}` | internal | deliveries by status | `FAILED` > 0 |
| `acm_outbox_oldest_pending_seconds` | internal | age of the oldest undelivered notification | > 300 |
| `acm_notifications_overdue` | internal | past `deliver_by` with no accepted delivery | > 0 |
| `acm_ledger_entries`, `acm_ledger_last_check_valid`, `acm_ledger_last_check_age_seconds` | internal | ledger size and last verification | `valid` 0, or age > 1 day |
| `acm_worker_up`, `acm_build_info{version}` | internal | worker heartbeat fresh; running release | `acm_worker_up` 0 |

## 2. Alerts

All alerts go to webhooks registered with `POST /v1/webhooks` (admin keys only), signed with
HMAC-SHA256, retried with backoff (D-15):

| Notification type | When | Requirement |
|---|---|---|
| `flag_notification` | a breach or a monitoring gap is flagged | REQ-04, REQ-02 |
| `reminder` | 50 %, 80 %, 100 % of an Article 73 deadline window | REQ-11 |
| `ledger_alert` (`severity: critical`) | the first failing scheduled ledger check of an incident | REQ-06, Model 5 Ex-5 |

Register an operations webhook that subscribes to `ledger_alert`; without one the alert is only
logged. There is no hosted dashboard: Phase 2 §6.4 allowed dropping it in favour of alerts. `GET /metrics`
(§1) is what a dashboard such as Grafana would scrape.

## 3. Backups

**Scheduled (Phase 6).** `remote-up.sh` installs `deploy/gcp/backup.sh` as
`/usr/local/bin/compliance-backup`, run daily at 03:17 UTC by `/etc/cron.d/compliance-backup`
(log: `/var/log/compliance-backup.log`). Each run writes a `pg_dump -Fc` and a copy of the ledger
anchor to `/var/backups/compliance` (mode 700) and keeps 7 days. With `BACKUP_BUCKET=gs://...` in
`.env` it also copies both to Cloud Storage, which is what protects against losing the VM: the
local copies are on the same disk. The VM's service account needs write access to the bucket.

Run one by hand: `sudo /usr/local/bin/compliance-backup`.

Alternative or addition: a daily snapshot schedule on the VM's disk, kept 7 days:
```bash
gcloud compute resource-policies create snapshot-schedule compliance-daily \
    --region us-central1 --daily-schedule --start-time 03:00 --max-retention-days 7
gcloud compute disks add-resource-policies compliance-monitor \
    --zone us-central1-a --resource-policies compliance-daily
```

**Back up `RECORD_KEY_MASTER_KEY` separately** (from `/opt/compliance-monitor/deploy/gcp/.env`),
in a secret store, not next to the database backups. Without it every sealed rationale, evidence
text, report and note is unreadable, in the live database and in every backup.

**Backups and erasure (REQ-16).** A backup taken before an event's erasure still holds that
event's wrapped key, so restoring it would make the personal data readable again. Keep backup
retention short (7 days above) and never restore a backup older than the newest
`PERSONAL_DATA_ERASED` entry without re-running erasure. The worker does re-erase on its next
pass, because it erases every event whose erasure is due and whose key still exists.

## 4. Recovery

**Ledger check failed (`ledger_alert`).**
1. Don't change anything in the database; take a snapshot or dump first.
2. `python -m app.cli verify-ledger` and `GET /v1/ledger/verify` give `first_mismatch`.
3. Export the ledger (`GET /v1/ledger/export`) and re-verify it offline with
   `scripts/verify_ledger_export.py` to confirm the database copy is what changed.
4. Compare the head with the last passing `ledger_check` row and with the external anchor
   (`docker compose exec worker cat /var/lib/compliance/anchor/ledger-head.json`, and the copies
   in `/var/backups/compliance` or the bucket). A missing tail means entries were removed from
   the end; a different hash at the anchored `seq` means the chain was rewritten (D-14, D-27).
5. Restore from the last snapshot whose ledger verifies, then re-run erasure (§3).

**Restoring a backup.**
1. Stop the stack: `sudo docker compose stop api worker`.
2. Restore the disk snapshot (new disk from the snapshot, attached in place of the old one), or
   `pg_restore --clean` the dump into the `db` container.
3. Make sure `.env` has the **same** `RECORD_KEY_MASTER_KEY` as when the backup was taken.
4. Start the stack. The API runs `alembic upgrade head` on start.
5. Restore the ledger anchor file from the same backup run (the live one may be newer than the
   restored chain and would report `MISMATCH`), or delete it to start a fresh anchor.
6. Check `/healthz`, run `python -m app.cli verify-ledger`, and confirm `GET /v1/meta`.

## 5. Rolling out a release

`deploy/gcp/deploy.sh` uploads the committed `HEAD`, rebuilds the image and restarts the stack;
migrations run when the API starts. Before a release that contains migrations:

1. Take a disk snapshot (rollback point).
2. Deploy from a clean checkout of the commit to release.
3. Verify:
   - `GET /healthz` is `200` with `worker: ok`;
   - `GET /v1/meta` lists the expected phases;
   - `GET /openapi.json` lists the expected routes;
   - `python -m app.cli verify-ledger` passes;
   - the contract suite (or the hosted tester at `/tester`) passes against the deployment.
4. **Rollback:** redeploy the previous commit. If a migration can't be downgraded (for example
   `0012` refuses once a key has been destroyed), restore the snapshot from step 1 instead.

Releases that add `RECORD_KEY_MASTER_KEY` (migration `0012`): `remote-up.sh` creates it in `.env`
before the API starts. Copy it to the secret store right after the first such deploy, and reset
the test environment (`POST /v1/test/reset`) so no ledger entry from before `0012` holds personal
text in clear.
