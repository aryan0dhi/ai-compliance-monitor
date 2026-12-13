"""Closed-loop load generator for the compliance monitor (Phase 6, Q5.3 L5/L7, docs/load-test.md).

Each stage runs N virtual users for D seconds; each user sends its next request as soon as
the previous one returns. Prints one JSON line per stage: throughput, latency percentiles,
status counts. With --stop-p95-ms / --stop-error-rate it stops after the first stage that
crosses either limit (used for the capped run against the shared server).

Workloads:
  ingest  POST /v1/metrics, non-breaching accuracy sample (one INSERT, no ledger entry)
  read    GET /v1/events/{id} as viewer (audited read: one ledger append under the lock)
  breach  POST /v1/metrics, breaching sample (event + ledger entry + notification outbox)
  mixed   70% ingest, 20% read, 10% breach
  safe    80% ingest, 20% read; no breaches, so no events or webhooks (for a shared server)

Keys come from LOAD_SYSTEM_KEY (a loan-scorer system key) and LOAD_VIEWER_KEY. Example:
  python scripts/loadgen.py --base http://127.0.0.1:8000 --workload mixed --users 1,4,16,64
"""

import argparse
import asyncio
import itertools
import json
import os
import random
import statistics
import time
from datetime import UTC, datetime, timedelta

import httpx

SYSTEM = "550e8400-e29b-41d4-a716-446655440000"  # loan-scorer fixture
_seq = itertools.count()
# Samples are timestamped from an hour ago, one millisecond apart, so none is a duplicate.
BASE_TS = datetime.now(UTC) - timedelta(hours=1)


def next_ts() -> str:
    # Unique timestamp per sample so no request is a duplicate.
    return (BASE_TS + timedelta(milliseconds=next(_seq))).isoformat()


def pct(values: list[float], p: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    return s[min(len(s) - 1, int(round(p / 100 * (len(s) - 1))))]


async def one(client: httpx.AsyncClient, kind: str, keys: dict, event_id: str | None):
    if kind == "mixed":
        r = random.random()
        kind = "ingest" if r < 0.7 else ("read" if r < 0.9 else "breach")
    elif kind == "safe":
        kind = "ingest" if random.random() < 0.8 or event_id is None else "read"
    if kind == "read":
        return kind, await client.get(
            f"/v1/events/{event_id}", headers={"Authorization": f"Bearer {keys['viewer']}"}
        )
    value = 0.5 if kind == "breach" else 0.9
    body = {
        "system_id": SYSTEM,
        "metric_name": "accuracy",
        "metric_type": "performance",
        "value": value,
        "timestamp": next_ts(),
    }
    return kind, await client.post(
        "/v1/metrics", json=body, headers={"Authorization": f"Bearer {keys['system']}"}
    )


async def stage(base, workload, users, seconds, keys, event_id, timeout):
    lat: list[float] = []
    codes: dict[str, int] = {}
    by_kind: dict[str, list[float]] = {}
    deadline = time.monotonic() + seconds
    limits = httpx.Limits(max_connections=users, max_keepalive_connections=users)

    async with httpx.AsyncClient(base_url=base, timeout=timeout, limits=limits) as client:

        async def user():
            while time.monotonic() < deadline:
                t0 = time.perf_counter()
                try:
                    kind, resp = await one(client, workload, keys, event_id)
                    code = str(resp.status_code)
                except httpx.TimeoutException:
                    kind, code = workload, "timeout"
                except httpx.HTTPError as exc:
                    kind, code = workload, type(exc).__name__
                ms = (time.perf_counter() - t0) * 1000
                lat.append(ms)
                by_kind.setdefault(kind, []).append(ms)
                codes[code] = codes.get(code, 0) + 1

        t_start = time.monotonic()
        await asyncio.gather(*(user() for _ in range(users)))
        elapsed = time.monotonic() - t_start

    ok = sum(n for c, n in codes.items() if c in ("200", "201"))
    total = sum(codes.values())
    return {
        "workload": workload,
        "users": users,
        "seconds": round(elapsed, 1),
        "requests": total,
        "ok_rps": round(ok / elapsed, 1),
        "error_rate": round((total - ok) / total, 4) if total else None,
        "p50_ms": round(pct(lat, 50), 1),
        "p95_ms": round(pct(lat, 95), 1),
        "p99_ms": round(pct(lat, 99), 1),
        "max_ms": round(max(lat), 1) if lat else None,
        "mean_ms": round(statistics.fmean(lat), 1) if lat else None,
        "p95_by_kind_ms": {k: round(pct(v, 95), 1) for k, v in by_kind.items()},
        "codes": codes,
    }


async def find_event(base, keys) -> str | None:
    async with httpx.AsyncClient(base_url=base, timeout=30) as c:
        r = await c.get(
            "/v1/events",
            params={"limit": 1},
            headers={"Authorization": f"Bearer {keys['viewer']}"},
        )
        r.raise_for_status()
        items = r.json()["items"]
        return items[0]["event_id"] if items else None


async def make_event(base, keys) -> str:
    async with httpx.AsyncClient(base_url=base, timeout=30) as c:
        r = await c.post(
            "/v1/metrics",
            headers={"Authorization": f"Bearer {keys['system']}"},
            json={
                "system_id": SYSTEM,
                "metric_name": "accuracy",
                "metric_type": "performance",
                "value": 0.5,
                "timestamp": next_ts(),
            },
        )
        r.raise_for_status()
        return r.json()["flagged_event_id"]


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", required=True)
    ap.add_argument("--workload", default="mixed")
    ap.add_argument("--users", default="1,2,4,8,16,32,64")
    ap.add_argument("--seconds", type=float, default=20)
    ap.add_argument("--timeout", type=float, default=60)
    ap.add_argument("--stop-p95-ms", type=float)
    ap.add_argument("--stop-error-rate", type=float)
    a = ap.parse_args()
    keys = {"system": os.environ["LOAD_SYSTEM_KEY"], "viewer": os.environ["LOAD_VIEWER_KEY"]}
    event_id = None
    if a.workload == "safe":
        event_id = await find_event(a.base, keys)  # an existing event; never creates one
    elif a.workload in ("read", "mixed"):
        event_id = await make_event(a.base, keys)
    for n in (int(x) for x in a.users.split(",")):
        res = await stage(a.base, a.workload, n, a.seconds, keys, event_id, a.timeout)
        print(json.dumps(res), flush=True)
        if (a.stop_p95_ms and res["p95_ms"] > a.stop_p95_ms) or (
            a.stop_error_rate is not None and (res["error_rate"] or 0) > a.stop_error_rate
        ):
            print(json.dumps({"stopped_after_users": n}), flush=True)
            break


if __name__ == "__main__":
    asyncio.run(main())
