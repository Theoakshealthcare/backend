"""E3: the ARQ worker settings import cleanly, and one job runs end to end through a real Redis."""

import asyncio
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import Booking, BookingStatus, PaymentStatus
from app.tests.factories import make_booking, make_patient


def test_worker_settings_import_and_register_the_cron_jobs():
    from app import worker

    names = {c.coroutine.__name__ for c in worker.WorkerSettings.cron_jobs}
    assert names == {"expire_unpaid_bookings_job", "dispatch_tick_job", "whatsapp_events_job", "dropout_tick_job",
                     "earnings_release_job", "payout_batch_job", "payout_dispatch_job", "payout_reconcile_job",
                     "refund_dispatch_job", "refund_reconcile_job", "kyc_reconcile_job", "voice_note_sweep_job", "location_nudge_job",
                     "care_alert_sweep_job", "visit_day_sweep_job", "expire_unpaid_orders_job", "staff_paid_orders_job",
                     "lapse_package_visits_job", "rollover_package_orders_job", "renew_package_orders_job",
                     "unfilled_package_slots_job", "fallguard_draft_purge_job"}
    assert worker.WorkerSettings.redis_settings.host
    for cron_job in worker.WorkerSettings.cron_jobs:
        if cron_job.coroutine.__name__ == "earnings_release_job":
            assert cron_job.minute == set(range(0, 60, 5))  # every five minutes; a hold is hours long
            assert cron_job.second not in (0, 15, 30, 45)
            continue
        if cron_job.coroutine.__name__ == "payout_batch_job":
            assert (cron_job.hour, cron_job.minute) == (6, 0)  # once a day; it acts only on a payout day
            continue
        if cron_job.coroutine.__name__ == "payout_reconcile_job":
            assert cron_job.minute == {7, 22, 37, 52}  # a quarter-hourly look at transfers with no webhook
            continue
        if cron_job.coroutine.__name__ == "refund_reconcile_job":
            assert cron_job.minute == {7, 22, 37, 52} and cron_job.second == 45  # a quarter-hourly look at refunds with no word
            continue
        if cron_job.coroutine.__name__ == "kyc_reconcile_job":
            assert cron_job.minute == {3, 13, 23, 33, 43, 53} and cron_job.second == 15  # every ten minutes, off the other jobs' slots
            continue
        if cron_job.coroutine.__name__ == "visit_day_sweep_job":
            assert cron_job.minute == {4, 14, 24, 34, 44, 54} and cron_job.second == 35  # every ten minutes, off kyc_reconcile's slot
            continue
        if cron_job.coroutine.__name__ == "expire_unpaid_orders_job":
            assert cron_job.minute == set(range(1, 60, 5)) and cron_job.second == 45  # every five minutes, off the other jobs' slots
            continue
        if cron_job.coroutine.__name__ == "staff_paid_orders_job":
            # every five minutes, off the other jobs' slots: settlement staffs an order at once, this only retries a failure
            assert cron_job.minute == set(range(3, 60, 5)) and cron_job.second == 55
            continue
        if cron_job.coroutine.__name__ == "rollover_package_orders_job":
            assert cron_job.minute == {13, 43} and cron_job.second == 25  # twice an hour, off the other jobs' slots
            continue
        if cron_job.coroutine.__name__ == "renew_package_orders_job":
            assert cron_job.minute == {23, 53} and cron_job.second == 35  # twice an hour, off the other jobs' slots
            continue
        if cron_job.coroutine.__name__ == "lapse_package_visits_job":
            assert cron_job.minute == {8, 38} and cron_job.second == 15  # twice an hour: a month ends at a calendar boundary
            continue
        if cron_job.coroutine.__name__ == "unfilled_package_slots_job":
            assert cron_job.minute == {18, 48} and cron_job.second == 5  # twice an hour, off the other jobs' slots
            continue
        if cron_job.coroutine.__name__ == "voice_note_sweep_job":
            assert cron_job.minute == set(range(1, 60, 5)) and cron_job.second == 25  # every five minutes, off the other jobs' slots
            continue
        if cron_job.coroutine.__name__ == "care_alert_sweep_job":
            assert cron_job.minute == set(range(2, 60, 5)) and cron_job.second == 10  # every five minutes; a visit is judged once
            continue
        if cron_job.coroutine.__name__ == "fallguard_draft_purge_job":
            assert (cron_job.hour, cron_job.minute, cron_job.second) == (2, 17, 5)  # once a day, off the busy minutes
            continue
        if cron_job.coroutine.__name__ == "location_nudge_job":
            assert cron_job.minute == {4, 19, 34, 49} and cron_job.second == 35  # quarter-hourly, off the other jobs' slots
            continue
        assert cron_job.minute is None
        if cron_job.coroutine.__name__ == "whatsapp_events_job":
            assert cron_job.second == {0, 15, 30, 45}  # booking messages are time-sensitive
        elif cron_job.coroutine.__name__ == "payout_dispatch_job":
            assert cron_job.second == 50  # every minute; sends approved payouts (no booking locks, so any second)
        elif cron_job.coroutine.__name__ == "refund_dispatch_job":
            assert cron_job.second == 40  # every minute; sends approved refunds, a different second from the payout send
        elif cron_job.coroutine.__name__ == "dropout_tick_job":
            assert cron_job.second not in (0, 15, 30, 45)  # never in the same second as a job that locks bookings
        else:
            assert cron_job.second == 0  # every minute


def test_redis_url_setting_has_a_local_default():
    assert settings.REDIS_URL.startswith("redis://")


@pytest.fixture(scope="module")
def redis_settings():
    # Module scope: the container starts before the per-test network guard is installed
    # (the Docker client itself talks HTTP over the Docker socket).
    from arq.connections import RedisSettings
    from testcontainers.community.redis import RedisContainer

    with RedisContainer("redis:7-alpine", password="test-redis-password") as redis:
        yield RedisSettings(host=redis.get_container_host_ip(), port=int(redis.get_exposed_port(6379)),
                            password="test-redis-password")


def test_a_job_runs_through_a_real_redis(db, redis_settings):
    from arq import create_pool
    from arq.worker import Worker

    from app import worker

    expired = make_booking(db, make_patient(db), payment_status=PaymentStatus.PENDING,
                           payment_expires_at=datetime.utcnow() - timedelta(minutes=1))

    async def run(redis_settings):
        pool = await create_pool(redis_settings, job_serializer=worker.json_serializer,
                                 job_deserializer=worker.json_deserializer)
        await pool.enqueue_job("expire_unpaid_bookings_job")
        w = Worker(functions=worker.WorkerSettings.functions, redis_settings=redis_settings,
                   burst=True, poll_delay=0.1,
                   job_serializer=worker.json_serializer, job_deserializer=worker.json_deserializer)
        try:
            await w.main()
        finally:
            await w.close()
            await pool.aclose()

    asyncio.run(run(redis_settings))

    db.expire_all()
    b = db.get(Booking, expired.id)
    assert b.status == BookingStatus.CANCELLED and b.cancel_reason == "unpaid_timeout"


def test_worker_uses_json_not_pickle():
    """A pickle payload planted in Redis must not be deserialised (pickle can execute code)."""
    import pickle

    import pytest as _pytest

    from app import worker

    assert worker.WorkerSettings.job_deserializer is worker.json_deserializer
    with _pytest.raises(ValueError):
        worker.WorkerSettings.job_deserializer(pickle.dumps({"f": "expire_unpaid_bookings_job"}))
    assert worker.json_deserializer(worker.json_serializer({"a": 1})) == {"a": 1}
