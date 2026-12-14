"""Tester service of the course cross-team testing interface
(docs/testing-interface/tester-openapi.yaml, docs/cross-team-testing.md section 2a).

    POST /test/setup  {"target_url"}   new session; sets up the target's POST /test/setup
    POST /test/run    {"session_id"}   runs the contract suite (tests/contract) against it
    GET  /test/report ?session_id=     the stored report, unchanged

A separate app from the system (uvicorn tester.main:app). Sessions and reports are kept in
memory until the tester stops. The target's /v1 keys come from this process's CONTRACT_*
environment, or per target from the JSON file named by TESTER_TARGETS_FILE:
{"<target_url>": {"CONTRACT_SYSTEM_KEY": "...", ...}}. For the targets in TESTER_SELF_URLS (our
own deployment), the webhook checks run against a receiver at TESTER_SELF_RECEIVER_URL.
"""

import json
import logging
import os
import re
import threading
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from tester.runner import SuiteRun, run_suite
from tests.contract.scope import (
    ACCEPTANCE_CRITERIA,
    COMPONENTS,
    DESIGN_REQUIREMENTS,
    DESIGN_VERSION,
    MODEL_MAPPING,
)

logger = logging.getLogger("tester")

SETUP_TIMEOUT_S = float(os.environ.get("TESTER_SETUP_TIMEOUT_S", "120"))
REPORT_TIMEOUT_S = float(os.environ.get("TESTER_REPORT_TIMEOUT_S", "30"))
RUN_TIMEOUT_S = float(os.environ.get("TESTER_RUN_TIMEOUT_S", "1800"))
SOURCES = ("tester", "system", "communication", "unknown")
NOT_MEASURED_TESTER_FAILED = {
    "covered": None,
    "total": None,
    "basis": "not measured: the tester failed",
}


class State(StrEnum):
    READY = "ready"
    RUNNING = "running"
    DONE = "done"


@dataclass
class Session:
    session_id: str
    target_url: str
    state: State = State.READY
    report: dict[str, Any] | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)


class Sessions:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_id: dict[str, Session] = {}

    def add(self, session: Session) -> None:
        with self._lock:
            self._by_id[session.session_id] = session

    def get(self, session_id: str) -> Session | None:
        with self._lock:
            return self._by_id.get(session_id)


_sessions = Sessions()


def get_sessions() -> Sessions:
    return _sessions


def get_target_client() -> Iterator[httpx.Client]:
    with httpx.Client() as client:
        yield client


Runner = Callable[[str, dict[str, str]], SuiteRun]


def get_runner() -> Runner:
    return lambda target, overrides: run_suite(target, overrides=overrides, timeout_s=RUN_TIMEOUT_S)


def is_own_system(target_url: str) -> bool:
    """Whether the target is our own team's system (TESTER_SELF_URLS): only then does the suite
    report carry coverage.model (testing interface, Phase 5)."""
    self_urls = {
        u.strip().rstrip("/").lower()
        for u in os.environ.get("TESTER_SELF_URLS", "").split(",")
        if u.strip()
    }
    return target_url.rstrip("/").lower() in self_urls


def self_target_overrides(target_url: str) -> dict[str, str]:
    """Webhooks on for our own deployment, whose API can reach this container's receiver."""
    receiver = os.environ.get("TESTER_SELF_RECEIVER_URL")
    if not receiver or not is_own_system(target_url):
        return {}
    return {
        "CONTRACT_WEBHOOKS": "on",
        "CONTRACT_RECEIVER_BIND": f"0.0.0.0:{urlsplit(receiver).port or 80}",
        "CONTRACT_RECEIVER_URL": receiver,
    }


# Settings that describe one team's system. A targets-file entry replaces all of them: the
# tester's own values (our keys, system id, thresholds) must never reach another team's system.
PER_SYSTEM_SETTINGS = (
    "CONTRACT_SYSTEM_KEY",
    "CONTRACT_VIEWER_KEY",
    "CONTRACT_ADMIN_KEY",
    "CONTRACT_REVIEWER_KEY",
    "CONTRACT_RESUME_RANKER_KEY",
    "CONTRACT_SYSTEM_ID",
    "CONTRACT_DRIFT_METRIC",
    "CONTRACT_DRIFT_LIMIT",
    "CONTRACT_PERF_METRIC",
    "CONTRACT_PERF_LIMIT",
    "CONTRACT_SAMPLING_INTERVAL_S",
    "CONTRACT_FIXTURES",
)


def target_overrides(target_url: str) -> dict[str, str]:
    """The suite's settings for this target, on top of this process's environment. A target
    with an entry in TESTER_TARGETS_FILE gets exactly that entry's per-system settings; one
    without keeps the environment's (our own deployment, CI)."""
    out = self_target_overrides(target_url)
    path = os.environ.get("TESTER_TARGETS_FILE")
    if path:
        targets = json.loads(Path(path).read_text(encoding="utf-8"))
        # Same matching as TESTER_SELF_URLS: a trailing slash or letter case doesn't matter.
        wanted = target_url.rstrip("/").lower()
        for url, values in targets.items():
            if url.rstrip("/").lower() == wanted:
                out.update(dict.fromkeys(PER_SYSTEM_SETTINGS, ""))  # empty means unset
                out.update({k: str(v) for k, v in values.items()})
    return out


def error(status_code: int, message: str, source: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"message": message, "source": source})


async def _json_object(request: Request) -> dict[str, Any] | None:
    try:
        body = json.loads(await request.body())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


# Same pattern as tester-openapi.yaml: a plain http(s) base URL, no query, fragment or escapes.
TARGET_URL = re.compile(r"https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~/-]*)?")


def _target_url(value: Any) -> str | None:
    if not isinstance(value, str) or not TARGET_URL.fullmatch(value):
        return None
    return value.rstrip("/")


def _forwarded_error(resp: httpx.Response) -> JSONResponse:
    """A target error, passed on with its status, message and source when it is well formed."""
    try:
        body = resp.json()
    except ValueError:
        body = None
    if (
        isinstance(body, dict)
        and _non_empty_str(body.get("message"))
        and body.get("source") in SOURCES
        and resp.status_code in (400, 404, 409, 500)
    ):
        return error(resp.status_code, body["message"], body["source"])
    return error(
        status.HTTP_500_INTERNAL_SERVER_ERROR,
        f"the target's /test/setup answered {resp.status_code} without a valid error body",
        "system",
    )


def _code_coverage(client: httpx.Client, session: Session) -> dict[str, Any]:
    def unavailable(why: str) -> dict[str, Any]:
        return {"covered": None, "total": None, "basis": f"not measured: {why}"}

    try:
        resp = client.get(
            f"{session.target_url}/test/report",
            params={"session_id": session.session_id},
            timeout=REPORT_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        return unavailable(f"the target's /test/report was unreachable ({type(exc).__name__})")
    if resp.status_code != 200:
        return unavailable(f"the target's /test/report answered {resp.status_code}")
    try:
        code = resp.json()["coverage"]["code"]
        covered, total, basis = code["covered"], code["total"], code["basis"]
    except (ValueError, KeyError, TypeError):
        return unavailable("the target's /test/report had no coverage.code")
    numbers_ok = (covered is None and total is None) or (
        isinstance(covered, int)
        and isinstance(total, int)
        and not isinstance(covered, bool)
        and not isinstance(total, bool)
        and 0 <= covered <= total
    )
    if not numbers_ok or not _non_empty_str(basis):
        return unavailable("the target's coverage.code was malformed")
    return {"covered": covered, "total": total, "basis": basis}


def _target_build(client: httpx.Client, session: Session) -> str | None:
    """The target's GET /v1/meta "build" (#45, optional in the pod interface), so a report says
    which deployment it tested; None when the target doesn't say."""
    try:
        resp = client.get(f"{session.target_url}/v1/meta", timeout=REPORT_TIMEOUT_S)
        build = resp.json().get("build") if resp.status_code == 200 else None
    except (httpx.HTTPError, ValueError, AttributeError):
        return None
    return build if _non_empty_str(build) else None


# Outcomes that mean a test evaluated what it covers: coverage is about what was tested,
# results about whether the system behaved (testing interface, "Coverage fields").
EVALUATED = ("pass", "fail")


def _scope_coverage(run: SuiteRun, key: str, universe: list[str], what: str) -> dict[str, Any]:
    outcomes = {r["test_id"]: r["outcome"] for r in run.results}
    covered = {
        tag
        for test in run.planned
        if outcomes.get(test.test_id) in EVALUATED
        for tag in run.tags(test, key)
        if tag in universe
    }
    return {
        "covered": len(covered),
        "total": len(universe),
        "basis": f"{what}, each counted once if a test that passed or failed evaluated it "
        "(tests declare what they exercise with @covers; a Model 5 scenario counts only the "
        "steps the target's phases let it run). Errors and skips evaluate nothing.",
    }


def build_report(
    session: Session, run: SuiteRun, code: dict[str, Any], target_build: str | None = None
) -> dict[str, Any]:
    coverage: dict[str, Any] = {
        "code": code,
        "component": _scope_coverage(
            run,
            "endpoints",
            COMPONENTS,
            "Operations of the pod interface up to Phase 5 (docs/pod-interface/openapi.yaml)",
        ),
        "system": _scope_coverage(
            run,
            "acs",
            ACCEPTANCE_CRITERIA,
            "Acceptance criteria AC-01 to AC-18 of the pod specification (Phase 2 §6.2), all in "
            "scope for Phase 5",
        ),
    }
    if is_own_system(session.target_url):
        # Only when the tester tests its own team's system; cross-team reports omit it.
        coverage["model"] = _scope_coverage(
            run,
            "model",
            DESIGN_REQUIREMENTS,
            f"Design requirements for Phase 5 from the {DESIGN_VERSION}: Model 1 states, "
            f"Model 4 invariants and Model 5 examples; mapping to tests: {MODEL_MAPPING}",
        )
    return {
        "session_id": session.session_id,
        "target_url": session.target_url,
        "target_build": target_build,
        "finished_at": datetime.now(UTC).isoformat(),
        "aborted": run.aborted,
        "results": run.results,
        "coverage": coverage,
    }


app = FastAPI(
    title="AI Compliance Monitor - tester",
    version="1.0.0",
    description="Runs the pod contract suite against a target system (course testing interface).",
)


@app.post("/test/setup", status_code=status.HTTP_201_CREATED)
async def setup(
    request: Request,
    sessions: Sessions = Depends(get_sessions),
    client: httpx.Client = Depends(get_target_client),
) -> JSONResponse:
    body = await _json_object(request)
    if body is None:
        return error(status.HTTP_400_BAD_REQUEST, "body must be a JSON object", "tester")
    target_url = _target_url(body.get("target_url"))
    if target_url is None:
        return error(status.HTTP_400_BAD_REQUEST, "target_url must be an http(s) URL", "tester")
    session = Session(session_id=str(uuid.uuid4()), target_url=target_url)
    try:
        resp = await run_in_threadpool(
            client.post,
            f"{target_url}/test/setup",
            json={"session_id": session.session_id, "setup": {}},
            timeout=SETUP_TIMEOUT_S,
        )
    except httpx.HTTPError as exc:
        return error(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"could not reach the target's /test/setup ({type(exc).__name__})",
            "communication",
        )
    except Exception:
        logger.exception("tester setup failed")
        return error(status.HTTP_500_INTERNAL_SERVER_ERROR, "the tester failed", "tester")
    if resp.status_code != 201:
        return _forwarded_error(resp)
    try:
        echoed = resp.json().get("session_id")
    except (ValueError, AttributeError):
        echoed = None
    if echoed != session.session_id:
        return error(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            "the target's /test/setup did not return the session_id it was given",
            "system",
        )
    sessions.add(session)
    return JSONResponse(
        status_code=status.HTTP_201_CREATED, content={"session_id": session.session_id}
    )


@app.post("/test/run")
async def run(
    request: Request,
    sessions: Sessions = Depends(get_sessions),
    client: httpx.Client = Depends(get_target_client),
    runner: Runner = Depends(get_runner),
) -> JSONResponse:
    body = await _json_object(request)
    session_id = body.get("session_id") if body is not None else None
    if not isinstance(session_id, str) or not session_id:
        return error(status.HTTP_400_BAD_REQUEST, "session_id must be a non-empty string", "tester")
    session = sessions.get(session_id)
    if session is None:
        return error(status.HTTP_404_NOT_FOUND, "unknown session_id", "tester")
    with session.lock:
        if session.state is not State.READY:
            return error(status.HTTP_409_CONFLICT, "this session was already run", "tester")
        session.state = State.RUNNING
    try:
        overrides = target_overrides(session.target_url)
        suite = await run_in_threadpool(runner, session.target_url, overrides)
        target_build = await run_in_threadpool(_target_build, client, session)
        code = await run_in_threadpool(_code_coverage, client, session)
        report = build_report(session, suite, code, target_build)
    except Exception:
        logger.exception("tester run failed")
        suite = SuiteRun(planned=[], results=[], aborted="the tester failed")
        report = build_report(session, suite, NOT_MEASURED_TESTER_FAILED)
    session.report, session.state = report, State.DONE
    if report["aborted"]:
        return error(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            f"the run aborted: {report['aborted']}; GET /test/report has the results so far",
            "tester",
        )
    return JSONResponse(content=report)


@app.get("/test/report")
def report(
    session_id: str | None = None, sessions: Sessions = Depends(get_sessions)
) -> JSONResponse:
    if not session_id:
        return error(status.HTTP_400_BAD_REQUEST, "the session_id query is required", "tester")
    session = sessions.get(session_id)
    if session is None:
        return error(status.HTTP_404_NOT_FOUND, "unknown session_id", "tester")
    if session.report is None:
        return error(
            status.HTTP_409_CONFLICT, "the suite hasn't finished for this session", "tester"
        )
    return JSONResponse(content=session.report)
