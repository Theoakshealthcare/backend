"""Docker healthcheck for the arq worker: exit 0 while the worker's health key is in Redis, 1 otherwise.

It does what `arq --check app.worker.WorkerSettings` does (GET the key arq refreshes from its poll loop) without
importing the app. `arq --check` imports app.worker, so every probe loaded every service, SQLAlchemy and the pydantic
settings, compiled from source because the image carries no bytecode. On the VPS that took close to the 10 s Docker
timeout, and a working worker was reported unhealthy (docs/sop/2026-12-03-worker-healthcheck.md).

Imports only redis. The key must match the one the worker writes: app/tests/test_worker_healthcheck.py checks it.
Run as a file, as Docker does: python /app/scripts/worker_healthcheck.py. Never prints REDIS_URL (it holds the password).
"""
import os
import sys

import redis

# arq's default queue name ("arq:queue") + its health_check_key_suffix. WorkerSettings sets neither.
HEALTH_KEY = "arq:queue:health-check"


def check(client) -> int:
    try:
        value = client.get(HEALTH_KEY)
    except redis.exceptions.RedisError as exc:
        print(f"unhealthy: Redis error: {type(exc).__name__}")
        return 1
    finally:
        client.close()
    if not value:
        print("unhealthy: no worker health key (the worker's poll loop has not written it recently)")
        return 1
    print(f"healthy: {value.decode(errors='replace')}")
    return 0


def main() -> int:
    url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    return check(redis.Redis.from_url(url, socket_connect_timeout=5, socket_timeout=5))


if __name__ == "__main__":
    sys.exit(main())
