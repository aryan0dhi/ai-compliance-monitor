"""Simulated clock for the test environment (POST /v1/test/clock/advance, Section 5.1).

Simulated time is real UTC time plus an offset that only grows. The offset lives in the database
(simulated_clock) because the API and the worker are separate processes and must agree on "now";
each process caches it for up to a second. Installed only when test routes are enabled, which is
never the case with APP_ENV=production.
"""

import threading
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, sessionmaker

from app.core.clock import set_clock
from app.modules.testing.models import SimulatedClockState

CACHE_TTL_S = 1.0


class SimulatedClock:
    def __init__(self, session_factory: sessionmaker[Session], *, cache_ttl_s: float = CACHE_TTL_S):
        self._session_factory = session_factory
        self._cache_ttl_s = cache_ttl_s
        self._lock = threading.Lock()
        self._offset = 0
        self._loaded_at: float | None = None

    def now(self) -> datetime:
        return datetime.now(UTC) + timedelta(seconds=self.offset_seconds())

    def offset_seconds(self) -> int:
        with self._lock:
            stale = self._loaded_at is None or (
                time.monotonic() - self._loaded_at >= self._cache_ttl_s
            )
            if stale:
                with self._session_factory() as session:
                    stored = session.scalar(
                        select(SimulatedClockState.offset_seconds).where(
                            SimulatedClockState.id == 1
                        )
                    )
                self._offset = stored or 0
                self._loaded_at = time.monotonic()
            return self._offset

    def advance(self, seconds: int) -> datetime:
        if seconds < 0:
            raise ValueError("the simulated clock only moves forward")
        row = insert(SimulatedClockState).values(id=1, offset_seconds=seconds)
        upsert = row.on_conflict_do_update(
            index_elements=["id"],
            set_={
                "offset_seconds": SimulatedClockState.offset_seconds + row.excluded.offset_seconds
            },
        ).returning(SimulatedClockState.offset_seconds)
        with self._session_factory.begin() as session:
            new_offset = session.execute(upsert).scalar_one()
        with self._lock:
            self._offset, self._loaded_at = new_offset, time.monotonic()
        return self.now()

    def invalidate(self) -> None:
        """Forget the cached offset (after /v1/test/reset changed it)."""
        with self._lock:
            self._loaded_at = None


_simulated: SimulatedClock | None = None


def get_simulated_clock() -> SimulatedClock:
    """FastAPI dependency: this process's simulated clock (replaced by a double in tests)."""
    global _simulated
    if _simulated is None:
        _simulated = SimulatedClock(clock_sessionmaker())
    return _simulated


def clock_sessionmaker() -> sessionmaker[Session]:
    """Sessions on a dedicated one-connection engine, used only to read the clock offset.

    A request calls now() while it already holds a connection from the main pool. If the offset
    refresh took a second connection from that pool, then once every pooled connection belonged
    to a request waiting on self._lock, the refresher could never get one: all of them stalled
    until the 30 s pool timeout and answered 500 (found by the Phase 6 load experiment, 32
    concurrent users against the deployed pool of 5 + 5). One connection is enough because
    refreshes are serialized by self._lock.
    """
    from app.core.config import get_settings
    from app.db.session import create_app_engine, create_app_sessionmaker

    engine = create_app_engine(get_settings().sqlalchemy_url, pool_size=1, max_overflow=0)
    return create_app_sessionmaker(engine)


def install_simulated_clock() -> SimulatedClock:
    """Make the simulated clock the one returned by app.core.clock.get_clock()."""
    clock = get_simulated_clock()
    set_clock(clock)
    return clock
