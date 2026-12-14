"""Run by tests/test_test_sessions.py in a clean process with TEST_COVERAGE_AT_STARTUP=1.

Imports the app the way uvicorn does (app/__init__.py starts recording, app/main.py stops it),
then measures two sessions with the real CoverageMeter. Prints one JSON object.
"""

import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import app.main  # noqa: F401  (records startup lines, as uvicorn's import of app.main does)
from app import _startup_coverage
from app.modules.testing.code_coverage import CoverageMeter


def project_request() -> str:
    from app.modules.events.models import retain_until_for

    return retain_until_for(datetime(2026, 8, 31, tzinfo=UTC)).isoformat()


def main() -> None:
    startup = _startup_coverage.lines()
    main_py = str(Path(app.main.__file__).resolve())

    meter = CoverageMeter()
    without_startup = CoverageMeter(startup_lines={})

    meter.restart()
    first_start = asdict(meter.snapshot())
    project_request()
    first_after = asdict(meter.snapshot())
    meter.stop()

    without_startup.restart()
    project_request()
    plain_after = asdict(without_startup.snapshot())
    without_startup.stop()

    meter.restart()  # a second session: its own lines start from zero, startup lines stay
    second_start = asdict(meter.snapshot())
    project_request()
    second_after = asdict(meter.snapshot())
    meter.stop()

    print(
        json.dumps(
            {
                "files_recorded": len(startup),
                "main_py_lines": len(startup.get(main_py, ())),
                "still_recording": _startup_coverage._cov is not None,
                "first_start": first_start,
                "first_after": first_after,
                "plain_after": plain_after,
                "second_start": second_start,
                "second_after": second_after,
            }
        )
    )


if __name__ == "__main__":
    main()
