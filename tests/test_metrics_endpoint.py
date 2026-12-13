"""GET /metrics: Prometheus text, readers only (Phase 6 Q2.2). The SQL runs in
tests/integration/test_metrics_pg.py; here the queries are stubbed."""

import pytest
from fastapi.testclient import TestClient

from app.api import metrics as metrics_module
from app.api.metrics import Metric, render
from app.main import create_app
from app.modules.auth.interface import Role, get_principal
from tests.fakes import system_principal, user_principal


def test_render_formats_labels_and_values():
    text = render(
        [
            Metric("acm_events", "Events.").add(3, type="threshold_breach", state="FLAGGED"),
            Metric("acm_up", "Up.").add(1),
            Metric("acm_quote", "Escaping.").add(1, label='a"b\\c'),
        ]
    )
    assert "# HELP acm_events Events.\n# TYPE acm_events gauge\n" in text
    assert 'acm_events{state="FLAGGED",type="threshold_breach"} 3\n' in text
    assert "acm_up 1\n" in text
    assert 'acm_quote{label="a\\"b\\\\c"} 1\n' in text


@pytest.fixture
def client(monkeypatch):
    app = create_app()
    monkeypatch.setattr(
        metrics_module, "collect", lambda session, now: [Metric("acm_x", "X.").add(7)]
    )
    monkeypatch.setattr(
        metrics_module, "_worker_metric", lambda: Metric("acm_worker_up", "W.").add(1)
    )

    class _Session:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(metrics_module, "get_sessionmaker", lambda: lambda: _Session())
    return app


@pytest.mark.parametrize("role", [Role.VIEWER, Role.REVIEWER, Role.ADMIN])
def test_readers_get_prometheus_text(client, role):
    client.dependency_overrides[get_principal] = lambda: user_principal(role)
    resp = TestClient(client).get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain; version=0.0.4")
    assert "acm_x 7\n" in resp.text and "acm_build_info" in resp.text


def test_system_keys_are_403(client):
    from uuid import uuid4

    client.dependency_overrides[get_principal] = lambda: system_principal(uuid4())
    assert TestClient(client).get("/metrics").status_code == 403


def test_no_key_is_401():
    assert TestClient(create_app()).get("/metrics").status_code == 401
