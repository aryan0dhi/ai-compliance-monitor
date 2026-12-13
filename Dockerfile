# One image for the API (and, later, the background worker) - Phase 2, Q7.3.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Apply Debian security updates the base image doesn't have yet, so fixed OS CVEs don't fail the
# Trivy scan while we wait for a new python:3.12-slim (e.g. zlib1g CVE-2026-85091, 2026-11-17).
RUN apt-get update \
    && apt-get upgrade --yes --no-install-recommends \
    && rm -rf /var/lib/apt/lists/*

# Set to "true" for local development / CI images (adds pytest, httpx, ruff).
ARG INSTALL_DEV=false
# Set to "true" for a cross-team test deployment, so GET /test/report can measure code coverage
# (dev images already include it).
ARG INSTALL_COVERAGE=false

COPY pyproject.toml requirements.txt requirements-dev.txt requirements-coverage.txt ./
COPY app ./app
# The base image's pip has known advisories (pip-audit, 2026-10-16); it isn't used at runtime,
# but upgrade it anyway.
RUN pip install --upgrade "pip>=26.2"
# Dependencies come only from the hashed lockfiles, so an image runs exactly the versions CI
# tested and audited (a plain `pip install .` resolved newer, untested ones). The project itself
# is then installed with --no-deps.
# Production images drop pip once dependencies are in: nothing uses it at runtime, and its
# vendored-package SBOM (pip/_vendor/bom.cdx.json: urllib3, msgpack, setuptools) fails the
# Trivy scan. Dev images keep it for pip-audit and ad-hoc installs.
RUN if [ "$INSTALL_DEV" = "true" ]; then \
        pip install --require-hashes -r requirements-dev.txt; \
    elif [ "$INSTALL_COVERAGE" = "true" ]; then \
        pip install --require-hashes -r requirements.txt -r requirements-coverage.txt; \
    else \
        pip install --require-hashes -r requirements.txt; \
    fi \
    && pip install --no-deps . \
    && pip check \
    && if [ "$INSTALL_DEV" != "true" ]; then pip uninstall --yes pip; fi

COPY alembic.ini ./
COPY alembic ./alembic
COPY scripts ./scripts
# Standard fixtures (B-20): reseeded by /v1/test/reset and read by the contract suite.
COPY docs/pod-interface ./docs/pod-interface
COPY tests ./tests
# Tester service (uvicorn tester.main:app); only usable in dev images, which have pytest.
COPY tester ./tester

# The commit this image was built from, shown as "build" on GET /v1/meta (#45). CI and
# deploy/gcp pass it; a plain `docker build` says "unknown". Last, so it doesn't bust the cache.
ARG GIT_SHA=unknown
ENV GIT_SHA=$GIT_SHA

RUN useradd --create-home --uid 1000 appuser && chmod +x scripts/*.sh \
    && mkdir -p /var/lib/compliance/anchor && chown appuser /var/lib/compliance/anchor
USER appuser

EXPOSE 8000
CMD ["./scripts/start-api.sh"]
