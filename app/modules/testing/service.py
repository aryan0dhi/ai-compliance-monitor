"""POST /v1/test/reset: clean state between cross-team test runs (Section 5.1)."""

import logging
from uuid import uuid4

from psycopg.errors import DeadlockDetected, SerializationFailure
from sqlalchemy import delete, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError

from app.core.config import get_settings
from app.db.uow import UnitOfWork
from app.modules.auth.models import AppUser
from app.modules.ledger.anchor import anchor_store_from_settings
from app.modules.systems.models import MonitoredSystem
from app.modules.systems.service import harm_field_values
from app.modules.testing.fixtures import FIXTURE_VALID_FROM, baseline_systems
from app.modules.testing.models import ResetCounter, SimulatedClockState
from app.modules.thresholds.models import ThresholdVersion

logger = logging.getLogger(__name__)

# Every table holding events, metrics, notifications or their audit trail. Accounts and API keys
# are kept, so testers' keys survive a reset; monitored systems are reseeded from the fixtures.
RESET_TABLES = (
    "notification_delivery",
    "notification",
    "webhook",
    "ledger_entry",
    "ledger_check",
    "report_submission",
    "report",
    "disposition",
    "harm_field",
    "record_key",
    "event",
    "threshold_version",
    "metric_sample",
)


class ResetNotAllowed(RuntimeError):
    pass


class ResetDeadlocked(RuntimeError):
    """The reset lost a deadlock race on every attempt (contract delta A6): answered as 500."""


# Contract delta A6 (D-29): a reset that deadlocks with concurrent work (the worker, another
# tester) is retried, and fails with 500 after this many attempts.
RESET_ATTEMPTS = 3


def _is_deadlock(exc: OperationalError) -> bool:
    return isinstance(exc.orig, DeadlockDetected | SerializationFailure)


def reset_test_environment(uow: UnitOfWork, *, attempts: int = RESET_ATTEMPTS) -> None:
    """Clear all events, metrics, webhooks and ledger entries, reseed the baseline fixtures and
    set the simulated clock back to real time. One transaction: all or nothing.

    Systems outside the fixtures are deleted, except those a system account still points to:
    those stay, without thresholds (D-16).

    Only possible in the test environment: this deliberately breaks the append-only ledger, so
    the external ledger anchor (if configured) is cleared too; otherwise the next check would
    report the emptied chain as tampering.

    A deadlock is retried up to `attempts` times in total, each in a fresh transaction (A6).
    """
    if not get_settings().test_routes_enabled:
        raise ResetNotAllowed("test routes are disabled")
    for attempt in range(1, attempts + 1):
        try:
            _reset_once(uow)
            break
        except OperationalError as exc:
            if not _is_deadlock(exc):
                raise
            logger.warning("test reset deadlocked (attempt %d of %d)", attempt, attempts)
            if attempt == attempts:
                raise ResetDeadlocked(f"reset deadlocked {attempts} times") from exc
    store = anchor_store_from_settings()
    if store is not None:
        store.clear()


def _reset_once(uow: UnitOfWork) -> None:
    with uow:
        session = uow.session
        if session is None:
            raise RuntimeError("reset needs a database session")
        session.execute(text(f"TRUNCATE {', '.join(RESET_TABLES)}"))
        session.execute(update(MonitoredSystem).values(last_seen_at=None))
        fixtures = baseline_systems()
        for fixture in fixtures:
            values = {
                "name": fixture.name,
                "sampling_interval_s": fixture.sampling_interval_s,
                "gap_missed_intervals": fixture.gap_missed_intervals,
                "harm_fields": harm_field_values(fixture.harm_fields),
            }
            session.execute(
                insert(MonitoredSystem)
                .values(id=fixture.id, **values)
                .on_conflict_do_update(index_elements=["id"], set_=values)
            )
            for t in fixture.thresholds:
                session.add(
                    ThresholdVersion(
                        id=uuid4(),
                        system_id=fixture.id,
                        metric_name=t.metric_name,
                        metric_type=t.metric_type.value,
                        direction=t.direction.value,
                        limit_value=t.limit_value,
                        valid_from=FIXTURE_VALID_FROM,
                    )
                )
        session.execute(
            delete(MonitoredSystem).where(
                MonitoredSystem.id.not_in([f.id for f in fixtures]),
                MonitoredSystem.id.not_in(
                    select(AppUser.system_id).where(AppUser.system_id.isnot(None))
                ),
            )
        )
        session.execute(delete(SimulatedClockState))
        # Contract delta A1/A6: /healthz reports how many resets ran; the count survives them.
        counter = insert(ResetCounter).values(id=1, resets=1)
        session.execute(
            counter.on_conflict_do_update(
                index_elements=["id"], set_={"resets": ResetCounter.resets + 1}
            )
        )
        session.flush()
