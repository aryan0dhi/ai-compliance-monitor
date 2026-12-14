"""Lines of app/ that the API process runs while it starts (course testing interface, D-19).

The per-session code coverage of GET /test/report (app/modules/testing/code_coverage.py) starts
at POST /test/setup, after the process has already imported app/ and built the FastAPI app. The
lines that ran then (imports, def and class statements, decorators, route registration) are
about half of app/'s statements, and without this module they always count as not covered.

When TEST_COVERAGE_AT_STARTUP=1 (set only for the API service of a test deployment),
app/__init__.py calls begin() before anything else in app/ is imported, and app/main.py calls
finish() once the app is built, before the server accepts a request. The recorded lines are then
added to every session's coverage, and the report's basis says so.

Standard library only: everything imported here before begin() is not measured.
"""

import os
from pathlib import Path
from typing import Any

ENV_FLAG = "TEST_COVERAGE_AT_STARTUP"
APP_DIR = Path(__file__).resolve().parent

_cov: Any = None
_lines: dict[str, frozenset[int]] | None = None


def enabled() -> bool:
    """On only when asked for, and never in production (where the course routes don't exist)."""
    return (
        os.environ.get(ENV_FLAG) == "1"
        and os.environ.get("APP_ENV", "").strip().lower() != "production"
    )


def begin() -> None:
    """Start recording, unless disabled, already done, or another coverage run is active."""
    global _cov
    if _cov is not None or _lines is not None or not enabled():
        return
    try:
        import coverage
    except ImportError:  # the image was built without INSTALL_COVERAGE
        return
    if coverage.Coverage.current() is not None:  # an outer run (pytest-cov, coverage run)
        return
    cov = coverage.Coverage(data_file=None, config_file=False, source=[str(APP_DIR)])
    cov.set_option("run:core", "sysmon")
    try:
        cov.start()
    except Exception:  # measurement is best effort; the service must still start
        return
    _cov = cov


def finish() -> None:
    """Stop recording and keep the lines that ran. Safe to call when nothing was started."""
    global _cov, _lines
    if _cov is None:
        return
    cov, _cov = _cov, None
    cov.stop()
    data = cov.get_data()
    _lines = {
        str(Path(name).resolve()): frozenset(data.lines(name) or ())
        for name in data.measured_files()
    }


def lines() -> dict[str, frozenset[int]]:
    """Recorded lines by absolute file path; empty when startup wasn't recorded."""
    return _lines or {}
