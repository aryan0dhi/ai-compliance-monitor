# Deployment: Google Cloud (cross-team test environment)

The service runs on one Compute Engine VM in project **AIREG** (`aireg-512020`): the same
container image as development, started with [deploy/gcp/compose.yaml](../deploy/gcp/compose.yaml).

```
internet ──443/80──► caddy (HTTPS, Let's Encrypt) ──► api (uvicorn) ──► db (PostgreSQL 16)
                                                       worker ─────────┘   (not published)
```

| Item | Value |
|---|---|
| VM | `compliance-monitor`, `e2-small`, `us-central1-a`, Debian 12, 20 GB standard disk |
| Address | static IP `compliance-monitor-ip`; hostname `<ip-with-dashes>.sslip.io` (free wildcard DNS) |
| Firewall | `compliance-monitor-web` allows tcp 80 and 443 to the VM; SSH via `gcloud compute ssh` |
| Environment | `APP_ENV=test`, `ENABLE_TEST_ROUTES=true` (for cross-team testing), random DB password and `RECORD_KEY_MASTER_KEY` (REQ-16, created by `remote-up.sh` if missing) in `/opt/compliance-monitor/deploy/gcp/.env` on the VM. Back the master key up outside the VM: without it, sealed personal data can't be read |
| Cost (estimate) | about $12/month for e2-small, plus about $1/month for the disk and about $4/month for the in-use IPv4 address; stop or delete the VM when not testing |

The decision to use GCP replaces the AWS Lightsail plan in Phase 2 Q7.3. The container layout is
unchanged.

## Deploy or update

Needs the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) with `gcloud auth login`
done once, and Compute Engine billing enabled on the project. From the repository root:

```bash
deploy/gcp/deploy.sh                    # Git Bash on Windows: GCLOUD=gcloud.cmd deploy/gcp/deploy.sh
```

It creates the IP, firewall rule and VM if they don't exist, uploads the **committed HEAD**,
rebuilds the image and restarts the stack. Migrations run when the API starts. Data in the
PostgreSQL volume and the `ledger_anchor` volume (the verified ledger head kept outside the
database, D-32) survive redeploys. `remote-up.sh` also installs the daily backup cron
(`deploy/gcp/backup.sh`). The script prints the URL, for example
`https://34-123-45-67.sslip.io`.

To see which commit is running, without logging in to the VM: `curl https://<SITE_ADDRESS>/v1/meta`.
Its `build` field is the full SHA of the HEAD that `deploy.sh` uploaded (`unknown` for an image
built without the `GIT_SHA` build arg). Tester reports record it as `target_build`.

## Issue keys for a team

```bash
gcloud compute ssh compliance-monitor --zone us-central1-a --command "bash ~/issue-keys.sh team-b"
```

This prints admin, viewer, reviewer and two system keys (loan-scorer, resume-ranker) once. Send
them privately. To revoke one, run on the VM:
`cd /opt/compliance-monitor/deploy/gcp && sudo docker compose exec api python -m app.cli revoke-key --key-id <id>`.

## Tester service

The stack also runs the course tester at `https://<SITE_ADDRESS>/tester` (which redirects to its
interactive docs page, `/tester/docs`)
([cross-team-testing.md §2a](cross-team-testing.md#2a-tester-service-testsetup-testrun-testreport)).
Give it keys for the target's `/v1` API: issue a set with `issue-keys.sh tester`, then add
`CONTRACT_SYSTEM_KEY` (loan-scorer), `CONTRACT_VIEWER_KEY`, `CONTRACT_ADMIN_KEY`,
`CONTRACT_REVIEWER_KEY` (without it the Phase 5 checks skip) and `CONTRACT_RESUME_RANKER_KEY` to
`/opt/compliance-monitor/deploy/gcp/.env` on the VM and run `sudo docker compose up -d tester`.
To test our own system from it, use `target_url` `http://api:8000` (inside the VM) or the public
URL; for those two the webhook checks (AC-02, AC-04) run too.

To test a podmate's system, put their keys in `/etc/compliance-monitor/tester-targets.json` on
the VM (`TESTER_TARGETS_FILE`, §2a), keyed by the URL their `target_url` will be; a trailing slash
or letter case doesn't matter. `remote-up.sh` creates it as `{}` (owner uid 1000, mode 600) and
deploys keep it. It holds other teams' secrets: never copy it into the repository. Edit it with
`sudo`, then run `sudo docker compose restart tester`; the API and database are untouched.

## Operate

On the VM (`gcloud compute ssh compliance-monitor --zone us-central1-a`), in
`/opt/compliance-monitor/deploy/gcp`:

```bash
sudo docker compose ps                     # status
sudo docker compose logs -f api worker     # JSON logs
sudo docker compose exec api python -m app.cli verify-ledger
sudo docker compose restart worker
```

`https://<host>/healthz` reports the database and the worker heartbeat.

## Stop or remove

```bash
gcloud compute instances stop compliance-monitor --zone us-central1-a      # pauses VM billing
gcloud compute instances delete compliance-monitor --zone us-central1-a    # deletes VM and data
gcloud compute addresses delete compliance-monitor-ip --region us-central1
gcloud compute firewall-rules delete compliance-monitor-web
```

## Security notes

- Only Caddy is reachable from outside. PostgreSQL and the API port aren't published.
- This is a **test** environment: `/v1/test/reset` and the simulated clock are enabled (admin
  key required). For a production deployment set `APP_ENV=production`, which disables them and
  requires https webhooks.
- `/docs` (OpenAPI UI) is public, as in development. The API itself requires keys.
- Daily backups run from cron (`/etc/cron.d/compliance-backup`, 7-day retention; copied off the
  VM only when `BACKUP_BUCKET` is set). Caddy limits request bodies to 1 MB.
- Not yet done: rate limiting. Signals, alerts, backups, recovery and the release checklist are
  in [operations.md](operations.md).
