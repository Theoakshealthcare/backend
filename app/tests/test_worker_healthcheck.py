"""The worker container's healthcheck (scripts/worker_healthcheck.py) and the arq settings it depends on.

`arq --check app.worker.WorkerSettings` imported the whole app (every service, SQLAlchemy, pydantic settings) from
source on every probe, because the image carries no bytecode. On the shared VPS that took about as long as the 10 s
Docker timeout, so a working worker was reported unhealthy and staging deploys rolled back. The probe now only reads
the health key arq writes, and arq writes it often enough for a 60 s probe to see a fresh one.
"""
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "worker_healthcheck.py"


def _load_script():
    import importlib.util

    spec = importlib.util.spec_from_file_location("worker_healthcheck", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_probe_reads_the_key_the_worker_writes():
    import asyncio

    from arq.worker import create_worker

    from app.worker import WorkerSettings

    async def key():
        return create_worker(WorkerSettings).health_check_key

    assert _load_script().HEALTH_KEY == asyncio.run(key())


def test_arq_refreshes_the_health_key_well_inside_the_probe_interval():
    """arq's default is one write an hour (TTL one hour + 1 s): a lost key then stayed lost for up to an hour."""
    from app.worker import WorkerSettings

    compose = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())
    probe_interval_s = int(compose["services"]["worker"]["healthcheck"]["interval"].rstrip("s"))
    assert WorkerSettings.health_check_interval * 2 <= probe_interval_s


def test_compose_probes_the_worker_with_the_light_script_not_arq_check():
    check = yaml.safe_load((ROOT / "docker-compose.prod.yml").read_text())["services"]["worker"]["healthcheck"]
    assert check["test"] == ["CMD", "python", "/app/scripts/worker_healthcheck.py"]


class _FakeRedis:
    def __init__(self, value=None, error=None):
        self.value, self.error, self.closed = value, error, False

    def get(self, key):
        if self.error:
            raise self.error
        return self.value

    def close(self):
        self.closed = True


@pytest.mark.parametrize("value, expected", [(b"Dec-03 16:21:30 j_complete=3 j_failed=0", 0), (None, 1)])
def test_the_probe_exit_code_follows_the_health_key(value, expected):
    client = _FakeRedis(value=value)
    assert _load_script().check(client) == expected
    assert client.closed


def test_an_unreachable_redis_is_unhealthy_not_a_crash():
    import redis

    client = _FakeRedis(error=redis.exceptions.ConnectionError("refused"))
    assert _load_script().check(client) == 1


def test_the_probe_does_not_import_the_app(tmp_path):
    """The whole point: importing app.* is what made every probe slow. Run it as Docker does, against a closed port."""
    result = subprocess.run(
        [sys.executable, "-X", "importtime", str(SCRIPT)],
        env={"REDIS_URL": "redis://127.0.0.1:1/0", "PATH": "/usr/bin:/bin"},
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 1
    imported = {line.rsplit("|", 1)[-1].strip() for line in result.stderr.splitlines() if line.startswith("import time:")}
    assert "redis" in imported
    assert not {m for m in imported if m == "app" or m.startswith("app.") or m == "arq" or m.startswith("arq.")}
