# Load experiment (Phase 6)

Measures how the API behaves as concurrency rises, for the resource limits in the Phase 6 report
(Q5.3: L5 database connections, L7 request concurrency and the ledger lock). The generator is
`scripts/loadgen.py`: closed loop, N virtual users, each sending its next request as soon as the
last one returns, 15 s per step.

## Setup (local, 2026-12-12)

- Code: `main` at 5cf0a97 plus the Dockerfile pin (26bec6b); "after" rows also include the clock
  fix (430b264). Python 3.13, PostgreSQL 16 (max_connections 100), test routes on, as on the
  deployed instance (simulated clock installed).
- One uvicorn process (as deployed) and the worker, both pinned to one CPU core with `taskset`;
  the load generator on the other core. PostgreSQL is not pinned and shares the cores.
- Pool sizes: the deployed default (`DB_POOL_SIZE=5`, `DB_MAX_OVERFLOW=5`, 10 connections) and a
  reduced pool of 2 (`DB_POOL_SIZE=2`, `DB_MAX_OVERFLOW=0`) to reach the limit sooner.
- Workload `mixed`: 70% non-breaching `POST /v1/metrics` (one INSERT), 20% audited
  `GET /v1/events/{id}` (one ledger append under the advisory lock), 10% breaching
  `POST /v1/metrics` (event, ledger entry, notification outbox). Fresh `/v1/test/reset` per run.
- Client timeout 45 s; "Errors" counts anything other than 200/201.

## Finding: pool starvation through the simulated clock (fixed in 430b264)

With test routes on, a request already holding a pooled connection calls `clock.now()`; once a
second the clock refreshed its offset on a *second* connection from the same pool while holding
its lock. When all pooled connections belonged to requests waiting on that lock, none could
continue until SQLAlchemy's 30 s pool timeout, and they answered 500.

Before the fix, pool of 2:

| Users | Requests | OK req/s | Errors | p50 ms | p95 ms | p99 ms | max ms | Status codes |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 2429 | 162.0 | 0.0% | 5.8 | 8.8 | 11.0 | 30.2 | 200: 467, 201: 1962 |
| 2 | 6 | 0.2 | 16.7% | 13.7 | 30027.3 | 30027.3 | 30027.3 | 200: 1, 201: 4, 500: 1 |
| 3 | 817 | 24.0 | 0.2% | 13.9 | 22.0 | 29.0 | 30026.1 | 200: 169, 201: 646, 500: 2 |
| 4 | 197 | 6.3 | 1.5% | 19.6 | 31.8 | 30018.6 | 30032.3 | 200: 41, 201: 153, 500: 3 |

Before the fix, deployed pool of 5 + 5:

| Users | Requests | OK req/s | Errors | p50 ms | p95 ms | p99 ms | max ms | Status codes |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 2670 | 178.1 | 0.0% | 5.3 | 8.2 | 10.0 | 18.1 | 200: 556, 201: 2114 |
| 4 | 3316 | 221.1 | 0.0% | 17.2 | 27.5 | 33.3 | 48.8 | 200: 677, 201: 2639 |
| 8 | 3256 | 216.6 | 0.0% | 34.3 | 60.1 | 78.7 | 132.2 | 200: 659, 201: 2597 |
| 10 | 2944 | 196.1 | 0.0% | 47.6 | 86.3 | 105.4 | 148.1 | 200: 598, 201: 2346 |
| 12 | 2874 | 191.2 | 0.0% | 59.3 | 102.6 | 128.5 | 178.2 | 200: 572, 201: 2302 |
| 16 | 2646 | 175.6 | 0.0% | 88.1 | 138.9 | 172.5 | 276.9 | 200: 556, 201: 2090 |
| 32 | 128 | 2.1 | 25.0% | 181.8 | 45008.0 | 45018.7 | 45021.0 | 200: 16, 201: 80, 500: 20, timeout: 12 |

The clock now reads its offset through its own one-connection engine
(`app/modules/testing/clock.py`, `tests/integration/test_simulated_clock_pool_pg.py`).

## After the fix

Pool of 2:

| Users | Requests | OK req/s | Errors | p50 ms | p95 ms | p99 ms | max ms | Status codes |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 2263 | 150.9 | 0.0% | 6.4 | 9.8 | 12.4 | 19.9 | 200: 446, 201: 1817 |
| 2 | 2708 | 180.6 | 0.0% | 10.6 | 15.9 | 18.3 | 27.6 | 200: 577, 201: 2131 |
| 4 | 2764 | 184.2 | 0.0% | 21.4 | 30.2 | 35.9 | 48.9 | 200: 562, 201: 2202 |
| 8 | 2908 | 193.6 | 0.0% | 40.8 | 58.1 | 68.5 | 90.7 | 200: 592, 201: 2316 |
| 16 | 2747 | 182.4 | 0.0% | 86.2 | 130.5 | 170.3 | 262.1 | 200: 527, 201: 2220 |
| 32 | 2911 | 192.1 | 0.0% | 160.7 | 267.1 | 317.0 | 421.7 | 200: 588, 201: 2323 |
| 64 | 2743 | 180.1 | 0.0% | 344.2 | 517.6 | 610.1 | 796.0 | 200: 508, 201: 2235 |

Deployed pool of 5 + 5:

| Users | Requests | OK req/s | Errors | p50 ms | p95 ms | p99 ms | max ms | Status codes |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 1 | 2341 | 156.1 | 0.0% | 6.2 | 10.0 | 13.0 | 19.9 | 200: 418, 201: 1923 |
| 4 | 3590 | 239.3 | 0.0% | 15.8 | 24.8 | 29.6 | 37.3 | 200: 724, 201: 2866 |
| 8 | 2486 | 165.6 | 0.0% | 46.0 | 74.8 | 94.3 | 200.0 | 200: 498, 201: 1988 |
| 16 | 2602 | 173.0 | 0.0% | 88.7 | 150.3 | 187.0 | 280.5 | 200: 499, 201: 2103 |
| 32 | 3411 | 226.2 | 0.0% | 135.1 | 215.5 | 290.3 | 664.4 | 200: 666, 201: 2745 |
| 64 | 2455 | 159.5 | 0.0% | 328.5 | 1043.5 | 1717.6 | 3255.2 | 200: 483, 201: 1972 |
| 128 | 1597 | 97.7 | 0.1% | 875.0 | 3593.0 | 5210.6 | 6040.5 | 200: 337, 201: 1259, ReadError: 1 |
| 256 | 1276 | 78.1 | 0.0% | 2249.6 | 6984.1 | 7693.5 | 8224.7 | 200: 255, 201: 1021 |

Single workloads, pool 5 + 5, 16 users, 10 s (ingest, audited read, breach):

| Users | Requests | OK req/s | Errors | p50 ms | p95 ms | p99 ms | max ms | Status codes |
|---:|---:|---:|---:|---:|---:|---:|---:|---|
| 16 | 2073 | 206.8 | 0.0% | 74.6 | 114.2 | 130.9 | 146.1 | 201: 2073 |
| 16 | 1973 | 196.3 | 0.0% | 80.5 | 100.7 | 115.4 | 141.9 | 200: 1973 |
| 16 | 1219 | 121.4 | 0.0% | 122.0 | 235.1 | 339.5 | 423.4 | 201: 1219 |

## Reading the results

- Capacity on one core is about 160 to 240 successful requests/s for the mix (breach-only about
  120/s). Past about 4 users, more users add latency, not throughput (Little's law: p50 grows
  roughly linearly with users).
- L5 (database connections): after the fix, even a pool of 2 serves 64 users without errors; a
  request waits for a connection instead. The 30 s pool timeout was not reached in any run after
  the fix; at about 200 requests/s it would take thousands of concurrent requests.
- L7 (concurrency, ledger lock): no errors up to 256 users; latency is the cost (p95 about 1 s at
  64 users, 7 s at 256). The single `ReadError` at 128 users was one connection dropped at the
  client.
- Throughput falls at 64 or more users with the 10-connection pool. The client and PostgreSQL
  share one core in this setup, so these rows mostly measure contention on the test machine,
  not the server.

## Limits of this experiment

Local machine, not the deployed e2-small (which has 2 burstable vCPUs and Caddy/TLS in front);
the generator is single-threaded Python. Latencies from the deployed instance are in the Phase 6
report (Q5.3), from a capped run against the shared server that stops at the first error or a
p95 above 1 s.
