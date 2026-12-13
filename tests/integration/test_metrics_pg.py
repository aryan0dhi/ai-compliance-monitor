"""GET /metrics on PostgreSQL: every query runs against the real schema and counts what the
production ledger and outbox wrote (Phase 6 Q2.2)."""

from datetime import timedelta
from decimal import Decimal

from app.api.metrics import collect, render
from app.modules.ledger.writer import SqlLedgerWriter
from app.modules.metrics.models import MetricType
from app.modules.metrics.service import MetricSubmission, ingest_metric
from app.modules.notifications.outbox import OutboxNotifier
from tests.conftest import T0
from tests.fakes import FixedClock, system_principal


def values(metrics):
    return {(m.name, tuple(sorted(labels.items()))): v for m in metrics for labels, v in m.samples}


def test_a_breach_shows_up_and_its_notification_goes_overdue(make_uow, seed, pg_sessionmaker):
    system_id, _, _ = seed()
    clock = FixedClock(T0 + timedelta(minutes=1))
    ingest_metric(
        MetricSubmission(
            system_id=system_id,
            metric_name="drift_score",
            metric_type=MetricType.DRIFT,
            value=Decimal("0.35"),
            sampled_at=T0,
        ),
        principal=system_principal(system_id),
        uow=make_uow(),
        ledger=SqlLedgerWriter(lambda: clock),
        notifier=OutboxNotifier(lambda: clock, lambda: timedelta(minutes=15)),
        clock=clock,
    )

    with pg_sessionmaker() as s:
        soon = values(collect(s, clock.now()))
        late = values(collect(s, clock.now() + timedelta(minutes=16)))

    assert soon[("acm_events", (("state", "FLAGGED"), ("type", "threshold_breach")))] == 1
    assert soon[("acm_monitored_systems", ())] >= 1
    assert soon[("acm_ledger_entries", ())] == 1  # the FLAGGED entry
    assert soon[("acm_notifications_overdue", ())] == 0
    # No webhook is registered, so nothing can deliver it: after 15 minutes it is overdue.
    assert late[("acm_notifications_overdue", ())] == 1
    assert soon[("acm_incidents_awaiting_submission", ())] == 0
    assert soon[("acm_flag_notification_latency_seconds", (("stat", "count"),))] == 0


def test_render_on_an_empty_database_is_valid_exposition_text(pg_sessionmaker):
    with pg_sessionmaker() as s:
        text = render(collect(s, T0))
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    for line in lines:
        name_and_labels, value = line.rsplit(" ", 1)
        float(value)
        assert name_and_labels.startswith("acm_")
    assert "# TYPE acm_notifications_overdue gauge" in text
