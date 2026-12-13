"""GET /metrics: operational and customer-facing metrics in Prometheus text format (Phase 6 Q2.2).

Every value is read from PostgreSQL when scraped, not counted in process memory, so the API and
the worker (separate processes) report one consistent picture and nothing resets on restart.
Times are measured on the service clock, so on the test deployment they follow the shared
simulated clock like everything else.

Customer-facing (what a compliance team watches): events by type and state, open monitoring
gaps, incidents awaiting a report, Article 73 deadlines that have passed without a submitted
report, and how long flag notifications took to reach a webhook.

Internal (what an operator watches): outbox backlog and failed deliveries, notifications past
their REQ-04 deadline, worker heartbeat, ledger size and the last verification result.

Readers only (viewer, reviewer, admin): the counts describe monitored systems' incidents, so they
are not public. A Prometheus scrape job sends a viewer key as a bearer token.
"""

from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.clock import Clock, get_clock
from app.db.session import get_sessionmaker
from app.modules.auth.interface import Principal, get_principal
from app.modules.auth.principal import READER_ROLES

router = APIRouter(tags=["operations"])

CONTENT_TYPE = "text/plain; version=0.0.4; charset=utf-8"
LATENCY_WINDOW = timedelta(hours=24)


@dataclass
class Metric:
    name: str
    help: str
    kind: str = "gauge"
    samples: list[tuple[dict[str, str], float]] = field(default_factory=list)

    def add(self, value: float, **labels: str) -> "Metric":
        self.samples.append((labels, value))
        return self


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def render(metrics: Iterable[Metric]) -> str:
    """Prometheus exposition format 0.0.4."""
    lines: list[str] = []
    for m in metrics:
        lines.append(f"# HELP {m.name} {m.help}")
        lines.append(f"# TYPE {m.name} {m.kind}")
        for labels, value in m.samples:
            label_text = ",".join(f'{k}="{_escape(v)}"' for k, v in sorted(labels.items()))
            suffix = f"{{{label_text}}}" if label_text else ""
            lines.append(f"{m.name}{suffix} {value:g}")
    return "\n".join(lines) + "\n"


def _scalar(session: Session, sql: str, **params: object) -> float:
    value = session.execute(text(sql), params).scalar()
    return float(value) if value is not None else 0.0


def collect(session: Session, now: datetime) -> list[Metric]:
    """Read every metric in one session. `now` is the service clock."""
    events = Metric("acm_events", "Events by type and state.")
    for etype, state, n in session.execute(
        text("SELECT type, state, count(*) FROM event GROUP BY type, state ORDER BY 1, 2")
    ):
        events.add(n, type=etype, state=state)

    open_gaps = Metric("acm_open_monitoring_gaps", "Systems currently in a monitoring gap.").add(
        _scalar(
            session,
            "SELECT count(*) FROM event WHERE type = 'monitoring_gap' "
            "AND state IN ('GAP_OPEN', 'REVIEWER_NOTIFIED')",
        )
    )
    systems = Metric("acm_monitored_systems", "Registered monitored systems.").add(
        _scalar(session, "SELECT count(*) FROM monitored_system")
    )

    # Current disposition per event: the one with the highest seq.
    # The queries below are concatenated only from these fixed constants; the one runtime value,
    # :now, is a bound parameter. That is why the three B608 findings carry a nosec marker.
    current = (
        "WITH cur AS (SELECT DISTINCT ON (event_id) event_id, tier, deadline_utc "
        "FROM disposition ORDER BY event_id, seq DESC) "
    )
    not_submitted = (
        "NOT EXISTS (SELECT 1 FROM report r WHERE r.event_id = cur.event_id "
        "AND r.submitted_at IS NOT NULL)"
    )
    awaiting = Metric(
        "acm_incidents_awaiting_submission",
        "Serious incidents (DISPOSITIONED) with no submitted Article 73 report.",
    ).add(
        _scalar(
            session,
            current + "SELECT count(*) FROM cur JOIN event e ON e.id = cur.event_id "  # nosec B608
            f"WHERE e.state = 'DISPOSITIONED' AND {not_submitted}",
        )
    )
    overdue_deadlines = Metric(
        "acm_incident_deadlines_overdue",
        "Serious incidents past their Article 73 deadline without a submitted report.",
    ).add(
        _scalar(
            session,
            current + "SELECT count(*) FROM cur JOIN event e ON e.id = cur.event_id "  # nosec B608
            f"WHERE e.state = 'DISPOSITIONED' AND cur.deadline_utc < :now AND {not_submitted}",
            now=now,
        )
    )
    next_deadline = Metric(
        "acm_next_incident_deadline_seconds",
        "Seconds until the nearest Article 73 deadline still open (0 if none).",
    ).add(
        _scalar(
            session,
            current + "SELECT EXTRACT(EPOCH FROM min(cur.deadline_utc) - :now) "  # nosec B608
            "FROM cur JOIN event e ON e.id = cur.event_id "
            f"WHERE e.state = 'DISPOSITIONED' AND cur.deadline_utc >= :now AND {not_submitted}",
            now=now,
        )
    )

    deliveries = Metric("acm_webhook_deliveries", "Webhook deliveries by status.")
    for status_, n in session.execute(
        text("SELECT status, count(*) FROM notification_delivery GROUP BY status ORDER BY 1")
    ):
        deliveries.add(n, status=status_)
    backlog_age = Metric(
        "acm_outbox_oldest_pending_seconds",
        "Age of the oldest notification with a pending delivery (0 if none).",
    ).add(
        max(
            0.0,
            _scalar(
                session,
                "SELECT EXTRACT(EPOCH FROM :now - min(n.created_at)) FROM notification n "
                "JOIN notification_delivery d ON d.notification_id = n.id "
                "WHERE d.status = 'PENDING'",
                now=now,
            ),
        )
    )
    overdue_notifications = Metric(
        "acm_notifications_overdue",
        "Notifications past deliver_by (REQ-04, 15 min) that no webhook has accepted.",
    ).add(
        _scalar(
            session,
            "SELECT count(*) FROM notification n WHERE n.deliver_by < :now AND NOT EXISTS ("
            "SELECT 1 FROM notification_delivery d WHERE d.notification_id = n.id "
            "AND d.status = 'DELIVERED')",
            now=now,
        )
    )
    latency = Metric(
        "acm_flag_notification_latency_seconds",
        "Detection-to-first-delivery time of flag notifications created in the last 24 h.",
    )
    row = session.execute(
        text(
            "SELECT avg(lat), max(lat), count(*) FROM ("
            "SELECT EXTRACT(EPOCH FROM min(d.delivered_at) - n.created_at) AS lat "
            "FROM notification n JOIN notification_delivery d ON d.notification_id = n.id "
            "WHERE n.notification_type = 'flag_notification' AND d.delivered_at IS NOT NULL "
            "AND n.created_at >= :since GROUP BY n.id) t"
        ),
        {"since": now - LATENCY_WINDOW},
    ).one()
    latency.add(float(row[0] or 0), stat="avg").add(float(row[1] or 0), stat="max")
    latency.add(float(row[2] or 0), stat="count")

    ledger_entries = Metric("acm_ledger_entries", "Entries in the audit ledger.").add(
        _scalar(session, "SELECT coalesce(max(seq), 0) FROM ledger_entry")
    )
    last_check = session.execute(
        text("SELECT valid, checked_at FROM ledger_check ORDER BY checked_at DESC LIMIT 1")
    ).first()
    check_valid = Metric(
        "acm_ledger_last_check_valid", "1 if the last ledger verification passed, 0 if it failed."
    )
    check_age = Metric(
        "acm_ledger_last_check_age_seconds", "Service-clock age of the last ledger verification."
    )
    if last_check is not None:
        check_valid.add(1.0 if last_check[0] else 0.0)
        check_age.add(max(0.0, (now - last_check[1]).total_seconds()))

    return [
        events,
        open_gaps,
        systems,
        awaiting,
        overdue_deadlines,
        next_deadline,
        deliveries,
        backlog_age,
        overdue_notifications,
        latency,
        ledger_entries,
        check_valid,
        check_age,
    ]


def _worker_metric() -> Metric:
    from app.api.health import worker_status

    metric = Metric("acm_worker_up", "1 if the worker's heartbeat is fresh (see /healthz).")
    try:
        metric.add(1.0 if worker_status() == "ok" else 0.0)
    except Exception:  # pragma: no cover - database trouble is reported by /healthz
        metric.add(0.0)
    return metric


def _build_metric() -> Metric:
    from app.api.health import service_version

    return Metric("acm_build_info", "The running release.").add(
        1.0, version=service_version() or "unknown"
    )


@router.get("/metrics", response_class=PlainTextResponse)
def metrics(
    principal: Principal = Depends(get_principal),
    clock: Clock = Depends(get_clock),
) -> PlainTextResponse:
    if principal.role not in READER_ROLES:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "only viewer, reviewer or admin keys")
    with get_sessionmaker()() as session:
        body = render([_build_metric(), _worker_metric(), *collect(session, clock.now())])
    return PlainTextResponse(body, media_type=CONTENT_TYPE)
