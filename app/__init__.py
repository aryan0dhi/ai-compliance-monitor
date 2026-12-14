# Must run before anything else in app/ is imported (see app/_startup_coverage.py).
from app._startup_coverage import begin as _begin_startup_coverage

_begin_startup_coverage()
