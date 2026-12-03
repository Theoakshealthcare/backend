"""ARQ worker: the scheduled jobs. Run with ``arq app.worker.WorkerSettings``.

The job bodies are plain functions taking a Session (app/services/booking_expiry.py and
app/services/dispatch.py); this module only schedules them and owns the session lifecycle. They
are synchronous, so they run in a thread to keep the worker's event loop free.
"""

import asyncio
import json
import logging
from typing import Any, Callable

from arq import Retry, cron, func
from arq.connections import RedisSettings
from sqlalchemy.orm import Session

from app.channels.whatsapp.notifications import run_events
from app.channels.whatsapp.processor import process_inbound
from app.channels.whatsapp.queue import body_key
from app.core.config import settings
from app.db.session import SessionLocal
from app.services.booking_expiry import expire_unpaid_bookings
from app.services.care_package_payment import expire_unpaid_orders
from app.services.care_package_staffing import staff_paid_orders
from app.services.care_package_renewal import renew_due_orders
from app.services.care_package_rollover import rollover_due_orders
from app.services.care_package_visits import lapse_due as lapse_package_visits
from app.services.care_package_unfilled import sweep as sweep_unfilled_package_slots
from app.services.care_package_visits import sweep_missing_rows as create_missing_visit_rows
from app.services import care_alert_delivery
from app.services import fallguard_drafts
from app.services.care_alert_missed_tasks import sweep as care_alert_sweep
from app.services.dispatch import dispatch_tick
from app.services.dropout import tick as dropout_tick
from app.services.earnings import release_due as release_due_earnings
from app.services.kyc_events import KycRetry, process_event as process_kyc_event
from app.services.kyc_hooks import KycHooks
from app.services.kyc_reconcile import reconcile as kyc_reconcile
from app.services.location_nudge import nudge_stale_locations
from app.services.payouts import create_scheduled_batch, dispatch_due as dispatch_payouts, reconcile as reconcile_payouts
from app.services.refunds import dispatch_due as dispatch_refunds, reconcile as reconcile_refunds
from app.services.visit_days import sweep_missed as sweep_missed_visit_days
from app.services.voice_notes.audio_store import get_audio_store
from app.services.voice_notes.processing import process_note, sweep as sweep_voice_notes
from app.services.voice_notes.provider import get_transcription_provider

logger = logging.getLogger(__name__)


def _run_with_session(job: Callable[[Session], Any]) -> Any:
    db = SessionLocal()
    try:
        return job(db)
    finally:
        db.close()


async def expire_unpaid_bookings_job(ctx: dict) -> int:
    cancelled = await asyncio.to_thread(_run_with_session, expire_unpaid_bookings)
    if cancelled:
        logger.info("expire_unpaid_bookings: cancelled %d booking(s)", cancelled)
    return cancelled


async def expire_unpaid_orders_job(ctx: dict) -> int:
    """Expire care package orders whose payment window closed without payment (app/services/care_package_payment.py)."""
    expired = await asyncio.to_thread(_run_with_session, expire_unpaid_orders)
    if expired:
        logger.info("expire_unpaid_orders: expired %d order(s)", expired)
    return expired


async def visit_day_sweep_job(ctx: dict) -> int:
    """Mark a recurring booking's visit days that nobody started as missed (app/services/visit_days.py)."""
    marked = await asyncio.to_thread(_run_with_session, sweep_missed_visit_days)
    if marked:
        logger.info("visit_day_sweep: marked %d visit day(s) missed", marked)
    return marked


async def staff_paid_orders_job(ctx: dict) -> int:
    """Staff any paid care package order whose first month has no slots yet (settlement's staffing failed or never ran)."""
    staffed = await asyncio.to_thread(_run_with_session, staff_paid_orders)
    if staffed:
        logger.info("staff_paid_orders: staffed %d order(s)", staffed)
    rows = await asyncio.to_thread(_run_with_session, create_missing_visit_rows)  # slice 5: visit rows settlement did not make
    if rows:
        logger.info("create_missing_visit_rows: created the visit rows of %d order(s)", rows)
    return staffed


async def rollover_package_orders_job(ctx: dict) -> int:
    """Staff month k+1 of multi-month care package orders about a week before month k ends (app/services/care_package_rollover.py)."""
    rolled = await asyncio.to_thread(_run_with_session, rollover_due_orders)
    if rolled:
        logger.info("rollover_package_orders: staffed a new month for %d order(s)", rolled)
    return rolled


async def renew_package_orders_job(ctx: dict) -> int:
    """Make, price and offer the renewal of care package orders about a week before their term ends (app/services/care_package_renewal.py)."""
    made = await asyncio.to_thread(_run_with_session, renew_due_orders)
    if made:
        logger.info("renew_package_orders: made %d renewal order(s)", made)
    return made


async def lapse_package_visits_job(ctx: dict) -> int:
    """A specialist or add-on visit nobody took whose month is over lapses, with an admin e-mail (app/services/care_package_visits.py)."""
    lapsed = await asyncio.to_thread(_run_with_session, lapse_package_visits)
    if lapsed:
        logger.info("lapse_package_visits: lapsed %d visit(s)", lapsed)
    return lapsed


async def unfilled_package_slots_job(ctx: dict) -> int:
    """A month-1 care package slot nobody fills: admin alert and patient notice, the term end moved by the unstaffed days with make-up care,
    and the patient's refund option after 14 days (app/services/care_package_unfilled.py)."""
    processed = await asyncio.to_thread(_run_with_session, sweep_unfilled_package_slots)
    if processed:
        logger.info("unfilled_package_slots: processed %d order(s)", processed)
    return processed


async def dispatch_tick_job(ctx: dict) -> int:
    advanced = await asyncio.to_thread(_run_with_session, dispatch_tick)
    if advanced:
        logger.info("dispatch_tick: advanced %d booking(s)", advanced)
    return advanced


async def dropout_tick_job(ctx: dict) -> int:
    """The time-driven steps after a caregiver drops out: offer the family the choice when nobody has accepted close to
    the visit, and hand over to a person at the start time."""
    changed = await asyncio.to_thread(_run_with_session, dropout_tick)
    if changed:
        logger.info("dropout_tick: moved %d booking(s)", changed)
    return changed


async def earnings_release_job(ctx: dict) -> int:
    """Move caregiver earnings whose hold period has passed to the withdrawable balance (held and voided ones stay)."""
    released = await asyncio.to_thread(_run_with_session, release_due_earnings)
    if released:
        logger.info("earnings_release: released %d earning(s)", released)
    return released


async def payout_batch_job(ctx: dict) -> int:
    """On a payout day (per the booking policy) make the batch of caregiver payouts and reserve the money. An admin must
    approve the batch before anything is sent."""
    batch = await asyncio.to_thread(_run_with_session, create_scheduled_batch)
    if batch is not None:
        logger.info("payout_batch: made batch %s", batch.period_key)
    return 0 if batch is None else 1


async def payout_dispatch_job(ctx: dict) -> int:
    """Send approved payouts to Paystack (one transfer each, with the payout's own reference)."""
    sent = await asyncio.to_thread(_run_with_session, dispatch_payouts)
    if sent:
        logger.info("payout_dispatch: sent %d transfer(s)", sent)
    return sent


async def payout_reconcile_job(ctx: dict) -> int:
    """Ask Paystack about transfers that have had no webhook for a while and settle them."""
    settled = await asyncio.to_thread(_run_with_session, reconcile_payouts)
    if settled:
        logger.info("payout_reconcile: settled %d payout(s)", settled)
    return settled


async def refund_dispatch_job(ctx: dict) -> int:
    """Send approved refunds to Paystack (one refund each). A refund is claimed and committed before the call, so a retry of
    this job never sends one twice."""
    sent = await asyncio.to_thread(_run_with_session, dispatch_refunds)
    if sent:
        logger.info("refund_dispatch: sent %d refund(s)", sent)
    return sent


async def refund_reconcile_job(ctx: dict) -> int:
    """Ask Paystack about refunds that have had no webhook for a while and settle them (or flag them for review)."""
    settled = await asyncio.to_thread(_run_with_session, reconcile_refunds)
    if settled:
        logger.info("refund_reconcile: acted on %d refund(s)", settled)
    return settled


async def care_alert_sweep_job(ctx: dict) -> int:
    """Judge visits that just ended: a care-plan task that was due and never ticked raises a care alert (once per visit), which is
    then delivered to the family contact and the admin queue. Delivery is best effort and never fails the job."""
    created = await asyncio.to_thread(_run_with_session, care_alert_sweep)
    if created:
        logger.info("care_alert_sweep: raised %d alert(s)", len(created))
        await asyncio.to_thread(care_alert_delivery.deliver_all, created)
    return len(created)


async def fallguard_draft_purge_job(ctx: dict) -> int:
    """Delete FallGuard drafts that passed their 30-day expiry (the encrypted answers go; nothing is kept as 'abandoned')."""
    return await asyncio.to_thread(_run_with_session, fallguard_drafts.purge_expired)


async def whatsapp_events_job(ctx: dict) -> dict:
    """Booking messages that are due (payment received, link expiring, booking cancelled unpaid) and the sweep of
    drafts nobody finished. Runs every 15 seconds; claims make overlapping runs safe."""
    counts = await asyncio.to_thread(_run_with_session, run_events)
    if any(counts.values()):
        logger.info("whatsapp_events: %s", counts)
    return counts


WHATSAPP_RETRY_BASE_SECONDS = 5


async def process_whatsapp_inbound_job(ctx: dict, job: dict) -> None:
    """One inbound WhatsApp message, queued by the webhook. The ARQ job carries only the Meta message id; the
    text sits in a short-lived Redis key (see app/channels/whatsapp/queue.py) that is deleted once the job is
    finished for good. A failure is retried with growing delay (5s, 20s, 45s...) until ARQ's ``max_tries``;
    after the last try the message row stays unprocessed (that is the dead letter: the database, not Redis)."""
    redis = ctx["redis"]
    key = body_key(job["meta_message_id"])
    raw = await redis.get(key)
    # A missing key is not "no text": the processor decides (expired, or a race with an older job) and never
    # treats the message as having been read.
    full = {**job, **(json.loads(raw) if raw else {"body_missing": True})}
    tries = ctx.get("job_try", 1)
    try:
        await asyncio.to_thread(_run_with_session, lambda db: process_inbound(db, full))
    except Exception:
        logger.exception("process_whatsapp_inbound_job failed (try %d of %d)", tries, WorkerSettings.max_tries)
        if tries < WorkerSettings.max_tries:
            await redis.expire(key, settings.WHATSAPP_BODY_TTL_SECONDS)
            raise Retry(defer=WHATSAPP_RETRY_BASE_SECONDS * tries * tries)
        await redis.delete(key)
        raise
    await redis.delete(key)


async def kyc_process_event(ctx: dict, job: dict) -> str:
    """One Dojah webhook event, queued by the endpoint (app/api/v1/endpoints/kyc_webhook.py): find the attempt, PULL the verification
    from Dojah and record what it says (app/services/kyc_events.py). It decides nothing about the caregiver (that is K4). A pull
    that fails in a retryable way is retried with a delay; after the last try the ledger row is closed as ``error`` and the
    reconcile cron finds the attempt from its own side. The job arguments are opaque ids only (no body, no personal data)."""
    tries = ctx.get("job_try", 1)
    final_try = tries >= WorkerSettings.max_tries
    try:
        result = await asyncio.to_thread(
            _run_with_session, lambda db: process_kyc_event(db, job, final_try=final_try, hooks=KycHooks.production()))
    except KycRetry as retry:
        logger.warning("kyc_process_event: pull failed, retrying (try %d of %d)", tries, WorkerSettings.max_tries)
        raise Retry(defer=retry.delay_seconds)
    logger.info("kyc_process_event: %s", result.outcome)
    return result.outcome


async def kyc_reconcile_job(ctx: dict) -> dict:
    """The backstop for lost webhooks (app/services/kyc_reconcile.py): finish attempts whose result was never processed, pull attempts whose webhook never
    came, and expire attempts nobody answered. Idempotent and lock-safe; it never raises Retry."""
    stats = await asyncio.to_thread(_run_with_session, lambda db: kyc_reconcile(db, hooks=KycHooks.production()))
    return stats.as_dict()


async def transcribe_voice_note_job(ctx: dict, note_id: str) -> str:
    """Turn one voice note's parked audio into a transcript and a summary (app/services/voice_notes/processing.py). The job argument is the
    note id and nothing else: no audio, no text. At most ``VOICE_NOTE_MAX_CONCURRENT`` run at once, so the shared worker keeps slots for
    payments and dispatch; a job over the cap waits and comes back (it does not use up one of the note's own attempts)."""
    from uuid import UUID

    store = get_audio_store()
    token = await asyncio.to_thread(store.acquire_slot, settings.VOICE_NOTE_MAX_CONCURRENT)
    if token is None:
        raise Retry(defer=10)
    try:
        outcome = await process_note(UUID(note_id), provider=get_transcription_provider(), store=store)
    finally:
        await asyncio.to_thread(store.release_slot, token)
    if outcome.kind == "retry":
        raise Retry(defer=outcome.defer)
    logger.info("transcribe_voice_note: %s", outcome.kind)  # the outcome only: never the note's text, audio or a provider message
    return outcome.kind


async def voice_note_sweep_job(ctx: dict) -> dict:
    """Plan section 8: stale and expired voice notes, stuck transcriptions, retention, orphaned audio. Idempotent."""
    counts = await asyncio.to_thread(_run_with_session, lambda db: sweep_voice_notes(db, get_audio_store()))
    if any(counts.values()):
        logger.info("voice_note_sweep: %s", counts)
    return counts


async def location_nudge_job(ctx: dict) -> int:
    """Push "Update your location" to available caregivers whose last fix is older than AVAILABLE_LOCATION_MAX_HOURS (at most once per
    day each, never at night; app/services/location_nudge.py). Best effort: a failed push is logged, never raised."""
    sent = await asyncio.to_thread(_run_with_session, nudge_stale_locations)
    if sent:
        logger.info("location_nudge: pushed %d caregiver(s)", sent)
    return sent


def json_serializer(obj: Any) -> bytes:
    return json.dumps(obj, default=str).encode()


def json_deserializer(data: bytes) -> Any:
    # JSON instead of ARQ's default pickle: a job payload read from Redis can never execute code.
    return json.loads(data)


class WorkerSettings:
    functions = [expire_unpaid_bookings_job, dispatch_tick_job, dropout_tick_job, earnings_release_job,
                 payout_batch_job, payout_dispatch_job, payout_reconcile_job, refund_dispatch_job, refund_reconcile_job,
                 whatsapp_events_job,
                 func(process_whatsapp_inbound_job, keep_result=0),
                 func(kyc_process_event, keep_result=0),
                 kyc_reconcile_job,
                 func(transcribe_voice_note_job, timeout=200, max_tries=60, keep_result=0),
                 voice_note_sweep_job, location_nudge_job, care_alert_sweep_job, visit_day_sweep_job, expire_unpaid_orders_job,
                 staff_paid_orders_job, lapse_package_visits_job, rollover_package_orders_job, renew_package_orders_job,
                 unfilled_package_slots_job, fallguard_draft_purge_job]
    # Every minute, on the minute. A cron run is unique per scheduled minute across workers, and
    # the jobs are idempotent and lock-safe on top of that.
    cron_jobs = [
        cron(expire_unpaid_bookings_job, second=0),
        cron(dispatch_tick_job, second=0),
        # Offset from the others: it skips a booking another job has locked, and a job that started in the same second
        # (dispatch_tick locks every dispatching booking) would hide the same booking from it every minute.
        cron(dropout_tick_job, second=20),
        cron(visit_day_sweep_job, minute={4, 14, 24, 34, 44, 54}, second=35),  # every 10 minutes, off the other jobs' slots; a day is only missed an hour after it ends
        cron(expire_unpaid_orders_job, minute=set(range(1, 60, 5)), second=45),  # every five minutes; an order's window is hours long
        cron(staff_paid_orders_job, minute=set(range(3, 60, 5)), second=55),  # every five minutes; settlement staffs an order at once, this is the retry
        cron(rollover_package_orders_job, minute={13, 43}, second=25),  # twice an hour; a month is staffed a week ahead, the lead is days
        cron(renew_package_orders_job, minute={23, 53}, second=35),  # twice an hour; a renewal is made a week ahead and unpaid ones are retried here
        cron(lapse_package_visits_job, minute={8, 38}, second=15),  # twice an hour; a month ends at a calendar boundary, no rush
        cron(unfilled_package_slots_job, minute={18, 48}, second=5),  # twice an hour; counts whole days, the notices are days apart
        cron(earnings_release_job, minute={0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55}, second=40),  # every 5 minutes
        cron(payout_batch_job, hour=6, minute=0, second=10),  # 06:00:10 UTC every day; it acts only on a payout day
        cron(payout_dispatch_job, second=50),
        cron(payout_reconcile_job, minute={7, 22, 37, 52}, second=30),
        cron(refund_dispatch_job, second=40),
        cron(refund_reconcile_job, minute={7, 22, 37, 52}, second=45),
        cron(whatsapp_events_job, second={0, 15, 30, 45}),  # the payment reminder and confirmations are time-sensitive
        cron(kyc_reconcile_job, minute={3, 13, 23, 33, 43, 53}, second=15),  # every 10 minutes (design 6)
        cron(voice_note_sweep_job, minute={1, 6, 11, 16, 21, 26, 31, 36, 41, 46, 51, 56}, second=25),  # every 5 minutes
        cron(care_alert_sweep_job, minute={2, 7, 12, 17, 22, 27, 32, 37, 42, 47, 52, 57}, second=10),  # every 5 minutes; a visit is judged once
        cron(fallguard_draft_purge_job, hour=2, minute=17, second=5),  # once a day (02:17 UTC)
        cron(location_nudge_job, minute={4, 19, 34, 49}, second=35),  # every 15 minutes; a failed push is retried on the next run
    ]
    redis_settings = RedisSettings.from_dsn(settings.REDIS_URL)
    job_serializer = staticmethod(json_serializer)
    job_deserializer = staticmethod(json_deserializer)
    keep_result = 0  # no results at all: a failed job's result record would hold its arguments (WA-NFR-6)
    log_results = False
    job_timeout = 55  # finish inside the minute so runs never pile up
    max_jobs = 4
    # arq writes its health key from the poll loop every health_check_interval seconds, with a TTL one second longer.
    # Its default is an hour: a key lost for any reason then stayed lost for up to an hour. Every 30 s means each
    # 60 s Docker probe (scripts/worker_healthcheck.py) sees a write from the last half minute.
    health_check_interval = 30
    max_tries = 5  # inbound WhatsApp messages retry on failure; the cron jobs are idempotent and never raise Retry
