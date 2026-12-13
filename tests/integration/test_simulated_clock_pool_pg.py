"""The simulated clock must not need a second connection from the request pool.

Found by the Phase 6 load experiment: with test routes on, a request holding a pooled connection
called clock.now(), whose once-a-second offset refresh took another connection from the same
pool while holding the clock's lock. With every connection held by such requests, nothing could
proceed until the 30 s pool timeout (500s at 32 concurrent users against a pool of 5 + 5).
"""

import time

import pytest
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.exc import TimeoutError as PoolTimeout

from app.core import config
from app.core.config import Settings
from app.db.session import create_app_sessionmaker
from app.modules.testing import clock as clock_module
from app.modules.testing.clock import SimulatedClock, clock_sessionmaker

pytestmark = pytest.mark.integration


def _one_connection_pool(pg_engine):
    # Stands in for the request pool with every connection taken.
    return create_engine(pg_engine.url, pool_size=1, max_overflow=0, pool_timeout=0.5)


def test_refresh_on_the_request_pool_stalls_when_the_pool_is_exhausted(pg_engine, pg_sessionmaker):
    request_pool = _one_connection_pool(pg_engine)
    try:
        clock = SimulatedClock(create_app_sessionmaker(request_pool))
        with request_pool.connect():  # the request's own connection
            with pytest.raises(PoolTimeout):
                clock.now()
    finally:
        request_pool.dispose()


def test_the_clock_reads_its_offset_on_its_own_connection(pg_engine, pg_sessionmaker, monkeypatch):
    url = pg_engine.url.render_as_string(hide_password=False)
    monkeypatch.setattr(config, "get_settings", lambda: Settings(database_url=SecretStr(url)))
    request_pool = _one_connection_pool(pg_engine)
    factory = clock_sessionmaker()
    engine = factory.kw["bind"]
    try:
        assert engine.pool.size() == 1
        clock = SimulatedClock(factory)
        with request_pool.connect():
            started = time.monotonic()
            clock.now()
            assert time.monotonic() - started < 5
    finally:
        engine.dispose()
        request_pool.dispose()


def test_get_simulated_clock_uses_the_dedicated_engine(monkeypatch):
    sentinel = object()
    monkeypatch.setattr(clock_module, "_simulated", None)
    monkeypatch.setattr(clock_module, "clock_sessionmaker", lambda: sentinel)
    assert clock_module.get_simulated_clock()._session_factory is sentinel
