# SOP: the worker healthcheck no longer imports the app (2026-12-03)

| | |
|---|---|
| **What shipped** | The worker container's Docker healthcheck is now `python /app/scripts/worker_healthcheck.py`, a probe that only reads arq's health key from Redis. `arq --check app.worker.WorkerSettings` is gone. arq now refreshes that key every 30 s (`WorkerSettings.health_check_interval = 30`) instead of every hour. Branch `fix/worker-healthcheck` from `develop` `3cbe7c2`, one PR. No job, queue or schema change. |
| **Why** | Staging CD failed twice on 2026-12-03 on commits that did not touch the app: `06ee6c8` (test-only, run 47100939511, "application not healthy after 4m0s") and `3cbe7c2` (docs-only, run 47149384573, "container oakly-staging-worker-1 is unhealthy"). Both deploys rolled back and staging stayed up. Meanwhile the worker was running its cron jobs normally, finishing each in milliseconds. A health gate that fails on a healthy worker blocks real fixes from reaching staging. |
| **Root cause** | The probe was too slow, not the worker. `arq --check app.worker.WorkerSettings` imports `app.worker`, and with it every service, SQLAlchemy and the pydantic settings, just to `GET` one Redis key. The image has no bytecode: `PYTHONDONTWRITEBYTECODE=1`, Poetry does not compile, the official Python image ships no `.pyc` and `.dockerignore` drops ours. So every probe recompiles all of it from source. On the shared VPS that takes about as long as the 10 s Docker timeout, so probes time out or pass depending on load. |

## Evidence

| Observation | Source |
|---|---|
| The API's three gunicorn processes take **11 s** to import the app on the VPS ("Booting worker" 12:04:13 → "Started server process" 12:04:24) | worker/api log dump in run 47100939511 (06ee6c8 rollback) |
| The same cold, bytecode-free import takes 3.2 s on a dev Mac, so the VPS is about **3.4× slower** | local `python -c "import app.main"` with an empty `PYTHONPYCACHEPREFIX` and `PYTHONDONTWRITEBYTECODE=1` |
| A cold `arq --check` takes **2.8 s** locally (≈ **9.5 s** at the VPS ratio: right at the 10 s timeout). The new probe takes **0.5 s** (≈ 1.7 s on the VPS). A bare `python -c pass` takes 0.06 s | 3 runs each, same cold-import setup |
| From worker start to healthy: about 30 s in 4 deploys (450f3e0, 923eaa1, 682c6d3, d4aee7a), 61 s in one, and the full 240 s wait in dce17a5, c5e4a35 and 06ee6c8. The two "successes" at 240.0 s came within 0.05 s of compose's `--wait-timeout`, so the worker was most likely never healthy in those deploys either | the `Started` → `7/7` timestamps in each run's "Deploy to staging" log |
| `3cbe7c2` built the same digest as the running image (`af06286…`), so the worker was not recreated, and compose saw the already-running worker as unhealthy 1 s into its wait | run 47149384573 |
| The key itself works: the real worker against a throwaway Redis writes `arq:queue:health-check`, both `arq --check` and the new probe exit 0, and the new probe exits 1 within 3 s of the worker stopping | local run, scratch Redis container (removed) |

Candidates ruled out: **key name or queue mismatch** (both sides use arq's default `arq:queue:health-check`, and a test now pins it). **Missing env in the probe shell** (Docker exec probes inherit the container env, including `REDIS_URL`). **Eviction or a Redis restart losing the key** (Redis runs `noeviction` with AOF, and nothing in the app deletes `arq:*` keys). **A blocking job delaying `record_health`** (every DB job runs in `asyncio.to_thread`, and `job_timeout` is 55 s). The hourly refresh (TTL 3601 s, written ≥ 3600 s apart) leaves a gap of under a second at most. That did not cause these failures, but a lost key stayed lost for up to an hour, which is why the interval is now 30 s.

**Not observed directly:** the probe's own output on the server. `docker inspect` (below) records whether each failed probe said "Health check exceeded timeout (10s)" or "no health check sentinel value found". The fix covers both cases, and the next deploy's timings confirm it (below).

## How

| Decision | Why |
|---|---|
| Probe with a ~40-line script that imports only `redis` (`scripts/worker_healthcheck.py`) | It does exactly what `arq --check` does (GET the key, exit 0/1) without the app import that made it slow. It matches the API's probe, which is already a one-line `python -c` with `urllib`. It ships in the image already (`COPY ./scripts /app/scripts`). |
| Hard-code `arq:queue:health-check`, with a test that compares it to `create_worker(WorkerSettings).health_check_key` | Importing arq to build the key would pull in arq's worker module. The test catches drift if a queue name is ever set. |
| `health_check_interval = 30` | The key then always comes from the last half minute when a 60 s probe reads it, and a lost key is rewritten within 30 s, not an hour. The cost is one `PSETEX` every 30 s. |
| Keep `interval 60s / timeout 10s / retries 3 / start_period 90s` | With a 0.5-2 s probe the timeout has a wide margin, so there is nothing to tune. |
| Do not raise the timeout instead | That would hide the cost and keep a whole-app import running every minute in the worker container for nothing. |
| Not now: precompiling bytecode in the image (`python -m compileall`) | It would also speed the API boot (11 s), but it changes the image for every service and the Trivy-scanned layers. Listed as a follow-up. |

## What's involved

| File | Change |
|---|---|
| `scripts/worker_healthcheck.py` | New. `check(client)` GETs the key, returns 0/1, and treats a Redis error as unhealthy. It never prints `REDIS_URL`. `main()` reads `REDIS_URL` with 5 s socket timeouts. |
| `docker-compose.prod.yml` (worker `healthcheck.test`) | `["CMD", "python", "/app/scripts/worker_healthcheck.py"]`, comment updated |
| `app/worker.py` (`WorkerSettings`) | `health_check_interval = 30` |
| `app/tests/test_worker_healthcheck.py` | New, 7 tests: the key matches the worker's; the interval is at most half the compose probe interval; compose uses the script; exit 0/1 from the key; a Redis error gives 1, not a crash; and the probe, run as Docker runs it, imports no `app.*` or `arq.*` (`-X importtime`) |

## Verification

| Check | Result |
|---|---|
| New tests before the fix | 7 failed (red) |
| `app/tests/test_worker_healthcheck.py` + `app/tests/test_worker.py` after | **11 passed** |
| Live, real worker on a scratch Redis | probe exit 0 while running; key TTL 31 s and refreshed (25 s → 20 s after 35 s: rewritten in between); exit 1 three seconds after SIGTERM |
| Ruff, CI's selection (`E9,F63,F7,F82`); `python -m scripts.ci_smoke` | clean; smoke OK (287 operations, one head `0053`) |

## Operate / confirm on the next staging deploy / roll back

- **Confirm:** in the next "CD (staging)" run, under "Deploy to staging", step 6/7 should end within about 30-90 s of `Container oakly-staging-worker-1 Started` (it took 240 s on c5e4a35 and 06ee6c8). On the VPS, read-only, the owner can run:
  `docker inspect --format '{{json .State.Health}}' oakly-staging-worker-1`
  That should show `"Status":"healthy"`, and each log entry should print `healthy: <date> j_complete=…`, each finishing in about 1-2 s (`Start` → `End`).
- **Roll back:** revert the PR. Caveat: the deploy script's automatic rollback pins the previous image but uses the new compose file, so a rollback to an image built before this PR would mark the worker unhealthy, since that image has no `worker_healthcheck.py`. The worker keeps running its jobs, and staging stays up (the rollback probes only the API). The next deploy of a newer image fixes it. On a by-hand rollback to such an image, also revert the compose file.

## Follow-ups

- Precompile bytecode in the image (`RUN python -m compileall -q /app/app /app/.venv` before `USER app`) to cut the API's 11 s boot and every Python probe. Check it against the Trivy scan first.
- `docs/deploy/staging.md` §verification still names `arq --check`. It is the 2026-11-08 kit's history (superseded by section 18 of the checklist), so it is left as is.
