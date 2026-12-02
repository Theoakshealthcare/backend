"""Care package visits (slice 5): the schedule of specialist and add-on visits, and the child booking each one becomes.

Design: ``docs/plans/2026-11-30-care-packages.md`` 3.4, 4, 7 step 8, 8, 11, 14 (the defaults 18 and 19 are applied here: an admin sets the
date, a visit nobody accepted lapses at month end with an admin e-mail). Money rule (section 8): each row carries the
``provider_pay_kobo`` snapshotted in the order's ``pay_terms``; its child booking has ``service_fee_kobo`` = that share and
``earnings_terms.visit_share_percent = 100``, so the EXISTING earnings code credits exactly the share when the child completes. There is
no crediting code here.

* **Rows are created at payment**, for every month of the term, from ``pay_terms`` (plan visit units and add-on visits), get-or-create
  under ``(order, month, kind, source, ordinal)``: idempotent, safe under replay. A failure never undoes a payment (a savepoint in
  settlement, and ``sweep_missing_rows`` retries).
* **The date comes from an admin** (``set_date``). That creates ONE child booking of the visit's service type and dispatches it by the
  normal waves: ``find_candidates`` already matches by skill, distance and availability. Nothing in matching changed.
* **The visit follows the child**, never the other way round (``care_package_visit.sync_from_booking`` on every flush). A caregiver who
  drops out reopens the SAME child for a replacement (``reopen_for_replacement``), never a cancel plus a refund.
* **Lock order**: booking, then visit (the same as every other path, whose flush reaches the visit after it holds the booking), so
  ``skip`` and ``lapse_due`` take the child's row first.
"""

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence
from zoneinfo import ZoneInfo

from fastapi import Request
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.admin import AdminUser
from app.db.models.booking import (
    Booking, BookingDispatchWave, BookingNotification, BookingStatus, PaymentStatus,
)
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_visit import (
    FINAL, NEEDS_ACTION, VISIT_DISPATCHING, VISIT_DONE, VISIT_LAPSED, VISIT_PENDING_SCHEDULE, VISIT_SCHEDULED, VISIT_SKIPPED,
    VISIT_UNFILLED, CarePackageVisit,
)
from app.db.models.caregiver import Caregiver
from app.db.models.dropout import CaregiverDropout
from app.services import booking_policy, dispatch, service_catalog
from app.services.care_packages import VISIT_LABELS
from app.services import care_package_orders as orders
from app.services.audit import AuditService
from app.services.booking import BookingService

logger = logging.getLogger(__name__)

DEFAULT_VISIT_MINUTES = 60  # design section 16: one catalogue-default visit of the kind (the catalogue row may ask for more)
LAPSE_GRACE = timedelta(hours=6)  # a visit on the last evening still has time to finish before the sweep calls the month over
MIN_LEAD = timedelta(minutes=30)  # a visit must be dated at least this far ahead, or the first offer is already late


class VisitError(Exception):
    """A visit action that cannot be done; ``status_code`` and ``code`` are what the API answers."""

    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code, self.code, self.message = status_code, code, message


# --- calendar -----------------------------------------------------------------------------------------------------------------------
def month_window(order: CarePackageOrder, month_index: int) -> tuple:
    """The first and last calendar day (Lagos) of month ``month_index`` of the order's term: month 1 starts on ``starts_on``, month k on
    the same day-of-month k-1 months later, and the last day is the day before the next month starts (``ends_on`` for the last). The LAST
    month always ends on ``ends_on``, which may be later than a calendar month when the term was extended for a slot nobody filled
    (``care_package_unfilled``): the extra days belong to the last month."""
    start = orders.add_months(order.starts_on, month_index - 1)
    if month_index >= order.term_months:
        return start, order.ends_on
    end = min(orders.add_months(order.starts_on, month_index) - timedelta(days=1), order.ends_on)
    return start, end


def month_ends_at(order: CarePackageOrder, month_index: int) -> datetime:
    """The moment month ``month_index`` is over for the sweep (naive UTC): the end of its last Lagos day plus ``LAPSE_GRACE``."""
    _, end = month_window(order, month_index)
    local_midnight = datetime.combine(end + timedelta(days=1), datetime.min.time(), tzinfo=ZoneInfo(settings.HOME_TIMEZONE))
    return local_midnight.astimezone(timezone.utc).replace(tzinfo=None) + LAPSE_GRACE


def _naive_utc(value: datetime) -> datetime:
    return value if value.tzinfo is None else value.astimezone(timezone.utc).replace(tzinfo=None)


# --- creating the rows ---------------------------------------------------------------------------------------------------------------
def visit_minutes(db: Session, kind: str) -> int:
    """How long a package visit of this kind is: 60 minutes, or the catalogue row's shortest booking if that is longer."""
    row = service_catalog.get_row(db, kind)
    return max(DEFAULT_VISIT_MINUTES, int(row.min_minutes)) if row is not None else DEFAULT_VISIT_MINUTES


def _units_of(order: CarePackageOrder) -> List[Dict[str, Any]]:
    """What one month owes, from the order's ``pay_terms`` snapshot: the plan's visit units, then the add-on visits."""
    terms = order.pay_terms or {}
    units = [{"kind": u["kind"], "source": "plan", "ordinal": int(u["ordinal"]), "pay": int(u["provider_pay_kobo"])}
             for u in terms.get("monthly", {}).get("units", []) if u.get("unit") == "visit"]
    seen: Dict[str, int] = {}
    for a in terms.get("addon_visits", []):  # two add-ons of one kind are two visits: each gets its own ordinal
        seen[a["visit_kind"]] = seen.get(a["visit_kind"], 0) + 1
        units.append({"kind": a["visit_kind"], "source": "addon", "ordinal": seen[a["visit_kind"]], "pay": int(a["provider_pay_kobo"])})
    return units


def create_rows(db: Session, order: CarePackageOrder) -> int:
    """Create the visit rows of every month that do not exist yet. Returns how many were created now (0 on a repeat). Flushes;
    never commits. Built from what was SOLD (``pay_terms``), never from the live catalogue, so a later price or weight edit changes
    nothing about this order."""
    units = _units_of(order)
    if not units:
        return 0
    existing = {(v.month_index, v.kind, v.source, v.ordinal) for v in db.query(CarePackageVisit).filter(CarePackageVisit.order_id == order.id)}
    minutes = {kind: visit_minutes(db, kind) for kind in {u["kind"] for u in units}}
    made = 0
    for month in range(1, order.term_months + 1):
        for u in units:
            if (month, u["kind"], u["source"], u["ordinal"]) in existing:
                continue
            db.add(CarePackageVisit(order_id=order.id, month_index=month, kind=u["kind"], source=u["source"], ordinal=u["ordinal"],
                                    provider_pay_kobo=u["pay"], duration_minutes=minutes[u["kind"]]))
            made += 1
    db.flush()
    return made


def stage_rows(db: Session, order: CarePackageOrder) -> int:
    """Settlement's call, inside its transaction and a SAVEPOINT: a failure is logged and leaves the order paid and active, for
    ``sweep_missing_rows`` to retry. It never reaches the payment."""
    try:
        with db.begin_nested():
            return create_rows(db, order)
    except Exception:
        logger.exception("Care package order %s is paid but its visit rows could not be created yet; the sweep will retry",
                         order.order_code)
        return 0


def sweep_missing_rows(db: Session) -> int:
    """Cron: create the visit rows of active, paid orders whose plan or add-ons include visits but that have none (settlement's
    staging failed or the process died after the payment). Each order is locked (SKIP LOCKED) and re-checked; a second run is a no-op."""
    today = orders.home_today(datetime.utcnow())
    found = db.query(CarePackageOrder).filter(
        CarePackageOrder.status == orders.STATUS_ACTIVE, CarePackageOrder.payment_status == orders.PAYMENT_PAID,
        CarePackageOrder.ends_on >= today,
        ~db.query(CarePackageVisit.id).filter(CarePackageVisit.order_id == CarePackageOrder.id).exists()).all()
    candidates = [o.id for o in found if _units_of(o)]  # a carer-only order owes no visit: never locked, never retried
    db.rollback()
    done = 0
    for order_id in candidates:
        try:
            order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).with_for_update(skip_locked=True)
                     .populate_existing().first())
            if order is None:
                db.rollback()
                continue
            made = create_rows(db, order)
            db.commit()
            done += 1 if made else 0
        except Exception:
            db.rollback()
            logger.exception("sweep_missing_rows failed for order %s", order_id)
    return done


# --- locking ---------------------------------------------------------------------------------------------------------------------------
def _lock(db: Session, visit_id: uuid.UUID) -> CarePackageVisit:
    """The visit row, locked, AFTER its current child booking (the order every other path takes: booking, then visit)."""
    visit = db.query(CarePackageVisit).filter(CarePackageVisit.id == visit_id).first()
    if visit is None:
        db.rollback()
        raise VisitError(404, "visit_not_found", "Visit not found")
    read_booking_id = visit.booking_id  # a local copy: the locked re-read below refreshes this same object
    if read_booking_id is not None:
        db.query(Booking).filter(Booking.id == read_booking_id).with_for_update().populate_existing().first()
    locked = (db.query(CarePackageVisit).filter(CarePackageVisit.id == visit_id).with_for_update().populate_existing().first())
    if locked.booking_id != read_booking_id:  # the child changed between the two reads (released and re-dated): start over
        db.rollback()
        return _lock(db, visit_id)
    return locked


def _order_of(db: Session, visit: CarePackageVisit) -> CarePackageOrder:
    return db.get(CarePackageOrder, visit.order_id)


# --- the admin sets the date ---------------------------------------------------------------------------------------------------------
def set_date(db: Session, visit_id: uuid.UUID, scheduled_for: datetime, admin: AdminUser, request: Optional[Request] = None,
             now: Optional[datetime] = None) -> CarePackageVisit:
    """Date a ``pending_schedule`` visit: create its child booking and mark it dispatching. Commits, then sends the first wave (a
    failed wave is retried by ``dispatch_tick``: the child is already ``dispatching``). Raises ``VisitError``."""
    now = now or datetime.utcnow()
    when = _naive_utc(scheduled_for)
    visit = _lock(db, visit_id)
    try:
        if visit.status != VISIT_PENDING_SCHEDULE:
            raise VisitError(409, "visit_not_schedulable", _why_not_schedulable(visit))
        order = _order_of(db, visit)
        # a cancelled package still serves the months that had started (slice 8): its visits of those months may be dated
        running = order.status == orders.STATUS_ACTIVE or (
            order.status == orders.STATUS_CANCELLED and order.cancel_months_used is not None and visit.month_index <= order.cancel_months_used)
        if not running or order.payment_status != orders.PAYMENT_PAID:
            raise VisitError(409, "order_not_active", "This package order is not active, so its visits cannot be scheduled.")
        if order.patient_latitude is None or order.patient_longitude is None or not order.patient_address:
            raise VisitError(409, "order_has_no_address", "This order has no care address any more, so no visit can be offered.")
        if when < now + MIN_LEAD:
            raise VisitError(422, "date_in_past", "Choose a date and time at least 30 minutes from now.")
        start, end = month_window(order, visit.month_index)
        local_day = when.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.HOME_TIMEZONE)).date()
        if not start <= local_day <= end:
            raise VisitError(422, "date_outside_month", f"This is the visit of month {visit.month_index}: choose a day from "
                                                        f"{start.isoformat()} to {end.isoformat()}.")
        before = _snapshot(visit)
        child = _create_child(db, visit, order, when, now)
        AuditService(db).record(admin_user_id=admin.id, action="package_visit.schedule", entity_type="care_package_visit",
                                entity_id=visit.id, before=before, after={**_snapshot(visit), "booking_id": str(child.id)},
                                reason=None, request=request)
        db.commit()
    except Exception:
        db.rollback()
        raise
    from app.services import care_package_staffing  # local: it imports the dispatch module
    care_package_staffing.start_dispatch_of(db, [child.id])
    db.refresh(visit)
    return visit


def _why_not_schedulable(visit: CarePackageVisit) -> str:
    return {
        VISIT_DISPATCHING: "This visit already has a date and is being offered to providers.",
        VISIT_UNFILLED: "This visit already has a date; no provider accepted it yet. Assign one from the booking, or skip the visit.",
        VISIT_SCHEDULED: "This visit is already scheduled with a provider.",
        VISIT_DONE: "This visit is already done.",
        VISIT_SKIPPED: "This visit was skipped.",
        VISIT_LAPSED: "This visit lapsed at the end of its month.",
    }.get(visit.status, "This visit cannot be scheduled.")


def _snapshot(visit: CarePackageVisit) -> Dict[str, Any]:
    return {"status": visit.status, "scheduled_for": visit.scheduled_for.isoformat() if visit.scheduled_for else None,
            "booking_id": str(visit.booking_id) if visit.booking_id else None,
            "caregiver_id": str(visit.caregiver_id) if visit.caregiver_id else None, "skipped_reason": visit.skipped_reason}


def _create_child(db: Session, visit: CarePackageVisit, order: CarePackageOrder, when: datetime, now: datetime) -> Booking:
    """The one child booking of a visit: an ordinary paid, dispatching booking of the visit's service type whose amounts are the provider's
    share (``service_fee_kobo`` = the share, ``visit_share_percent`` 100, no platform fee), like a slot's child."""
    terms = {**booking_policy.earnings_snapshot(booking_policy.current(db)), "visit_share_percent": 100}
    name = VISIT_LABELS[visit.kind]
    child = Booking(
        booking_code=BookingService(db).generate_booking_code(), patient_id=order.patient_id, service_type=visit.kind,
        assistance_type=f"Care package visit: {name}", duration_minutes=visit.duration_minutes,
        scheduled_date=when, scheduled_end_date=when + timedelta(minutes=visit.duration_minutes),
        patient_address=order.patient_address, patient_latitude=order.patient_latitude, patient_longitude=order.patient_longitude,
        patient_city=order.patient_city, patient_state=order.patient_state, booking_for=order.booking_for, channel="app",
        earnings_terms=terms, total_amount_kobo=visit.provider_pay_kobo, service_fee_kobo=visit.provider_pay_kobo,
        platform_fee_kobo=0, status=BookingStatus.PENDING, payment_status=PaymentStatus.PAID, payment_expires_at=None,
        dispatch_state=dispatch.DISPATCHING, dispatch_started_at=now, package_visit_id=visit.id)
    db.add(child)
    db.flush()
    visit.booking_id, visit.scheduled_for = child.id, when
    visit.status = VISIT_DISPATCHING
    db.flush()
    return child


# --- skip and lapse ------------------------------------------------------------------------------------------------------------------
def _cancel_child(db: Session, child: Booking, reason: str, now: datetime) -> Optional[uuid.UUID]:
    """Cancel a child with no charge to anyone and no refund (the order owns the money), close its open offers, and tell a caregiver who
    had accepted it. Returns that caregiver's id for a push after the commit."""
    held = child.caregiver_id
    child.status = BookingStatus.CANCELLED
    child.cancel_reason = reason
    for offer in db.query(BookingNotification).filter(
            BookingNotification.booking_id == child.id, BookingNotification.notification_type == "new_booking",
            BookingNotification.response.is_(None)):
        offer.response, offer.response_at = "booking_cancelled", now  # the caregiver app lists unanswered offers as new requests
    if held is not None:
        db.add(BookingNotification(booking_id=child.id, caregiver_id=held, title="Visit cancelled",
                                   message="A care package visit you accepted was cancelled", notification_type="booking_update",
                                   response="info"))
    return held


def _push_cancelled(db: Session, held: Optional[uuid.UUID], booking_id: uuid.UUID) -> None:
    if held is None:
        return
    try:
        from app.services import push as push_service
        user_id = db.query(Caregiver.user_id).filter(Caregiver.id == held).scalar()
        if user_id is not None:
            push_service.get_push_service().send_to_users(db, [user_id], title="Visit cancelled",
                                                          body="A care package visit you accepted was cancelled",
                                                          data={"type": "job_cancelled", "booking_id": str(booking_id)})
    except Exception:
        db.rollback()
        logger.warning("push: package visit cancel notice for booking %s failed", booking_id, exc_info=True)


def skip(db: Session, visit_id: uuid.UUID, reason: str, admin: AdminUser, request: Optional[Request] = None,
         now: Optional[datetime] = None) -> CarePackageVisit:
    """The patient declined or could not take this visit: an admin records why (design 4). The child booking, if any, is cancelled with
    no charge to anyone and no refund; nothing moves money (the order owns it). Final. Commits."""
    now = now or datetime.utcnow()
    visit = _lock(db, visit_id)
    held = None
    try:
        if visit.status in FINAL:
            raise VisitError(409, "visit_already_closed", {VISIT_DONE: "This visit is already done.",
                                                           VISIT_SKIPPED: "This visit was already skipped.",
                                                           VISIT_LAPSED: "This visit lapsed at the end of its month."}[visit.status])
        child = db.get(Booking, visit.booking_id) if visit.booking_id else None
        if child is not None and child.status in (BookingStatus.IN_PROGRESS, BookingStatus.COMPLETED):
            raise VisitError(409, "visit_in_progress", "This visit has started, so it cannot be skipped.")
        before = _snapshot(visit)
        visit.status, visit.skipped_reason, visit.recorded_by_admin_id = VISIT_SKIPPED, reason, admin.id
        if child is not None and child.status != BookingStatus.CANCELLED:
            held = _cancel_child(db, child, "package_visit_skipped", now)
        AuditService(db).record(admin_user_id=admin.id, action="package_visit.skip", entity_type="care_package_visit",
                                entity_id=visit.id, before=before, after=_snapshot(visit), reason=reason, request=request)
        db.commit()
    except Exception:
        db.rollback()
        raise
    _push_cancelled(db, held, visit.booking_id) if visit.booking_id else None
    db.refresh(visit)
    return visit


def lapse_due(db: Session, now: Optional[datetime] = None) -> int:
    """Cron: a visit nobody took (no date yet, still being offered, or unfilled) whose month is over becomes ``lapsed``: its child, if
    any, is cancelled with no charge and no refund, and the admins who assign bookings are told by e-mail (design default 19). Nothing
    is credited or refunded automatically; Finance or an admin decides. A visit a provider HELD (accepted) is left alone: it was
    taken, and an unfinished one is the admin's to chase. Idempotent: a lapsed visit is final. Returns how many lapsed now."""
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    rows = (db.query(CarePackageVisit.id, CarePackageVisit.month_index, CarePackageOrder).join(CarePackageOrder, CarePackageOrder.id == CarePackageVisit.order_id)
            .filter(CarePackageVisit.status.in_(NEEDS_ACTION),
                    CarePackageOrder.status.in_((orders.STATUS_ACTIVE, orders.STATUS_CANCELLED)),  # a cancelled order still has its used months
                    CarePackageOrder.payment_status == orders.PAYMENT_PAID, CarePackageOrder.starts_on <= today).all())
    due = [visit_id for visit_id, month, order in rows if month_ends_at(order, month) <= now]
    db.rollback()
    lapsed = 0
    for visit_id in due:
        held, booking_id, order_id, code = None, None, None, None
        try:
            visit = db.query(CarePackageVisit).filter(CarePackageVisit.id == visit_id).first()
            if visit is None or visit.status in FINAL:
                db.rollback()
                continue
            if visit.booking_id is not None:  # booking first, then the visit (the order of every other path)
                locked_child = (db.query(Booking).filter(Booking.id == visit.booking_id).with_for_update(skip_locked=True)
                                .populate_existing().first())
                if locked_child is None:  # someone holds the booking right now (an accept, an assign): leave it for the next run
                    db.rollback()
                    continue
            visit = (db.query(CarePackageVisit).filter(CarePackageVisit.id == visit_id).with_for_update(skip_locked=True)
                     .populate_existing().first())
            if visit is None or visit.status not in NEEDS_ACTION:
                db.rollback()
                continue
            child = db.get(Booking, visit.booking_id) if visit.booking_id else None
            if child is not None and (child.caregiver_id is not None or child.status in (BookingStatus.IN_PROGRESS, BookingStatus.COMPLETED)):
                db.rollback()
                continue
            visit.status, visit.lapsed_at = VISIT_LAPSED, now
            booking_id = visit.booking_id
            if child is not None and child.status != BookingStatus.CANCELLED:
                held = _cancel_child(db, child, "package_visit_lapsed", now)
            order = _order_of(db, visit)
            order_id, code = order.id, order.order_code
            db.commit()
            lapsed += 1
        except Exception:
            db.rollback()
            logger.exception("lapse_due failed for visit %s", visit_id)
            continue
        logger.warning("Care package visit %s of order %s lapsed: nobody took it by the end of its month", visit_id, code)
        _push_cancelled(db, held, booking_id) if booking_id else None
        from app.services import admin_notify
        admin_notify.notify_package_visit_lapsed(order_id, code)
    return lapsed


# --- drop-out of the provider ---------------------------------------------------------------------------------------------------------
def reopen_for_replacement(db: Session, booking: Booking, caregiver_id: uuid.UUID, now: datetime, offers: List[Dict[str, Any]]) -> None:
    """The provider drops out of a visit that has not started: record it (so they are never re-offered it) and offer the SAME child to
    others by the normal waves. Never a cancel and a refund: the order owns the money. ``dropout_state`` stays NULL (the WhatsApp family
    choice is not used); an unfilled child ends in the admin unmatched queue like any booking, and the visit shows ``dispatching`` again.
    The caller holds the booking lock and owns the transaction."""
    minutes = int((booking.scheduled_date - now).total_seconds() // 60)
    db.add(CaregiverDropout(caregiver_id=caregiver_id, booking_id=booking.id, dropped_at=now, minutes_before_start=minutes,
                            was_en_route=booking.status == BookingStatus.EN_ROUTE))
    db.flush()
    booking.status = BookingStatus.PENDING
    booking.caregiver_id = None
    booking.cancel_reason = None
    booking.visit_code_enc = None
    booking.visit_code_failed_attempts = 0
    booking.visit_code_locked_until = None
    booking.on_my_way_at = None
    booking.on_my_way_distance_m = None
    booking.arrived_at = None
    booking.no_show_flagged_at = None
    booking.no_show_flagged_by = None
    booking.dispatch_state = dispatch.DISPATCHING
    booking.dispatch_started_at = now
    latest = db.query(func.max(BookingDispatchWave.wave_no)).filter(BookingDispatchWave.booking_id == booking.id).scalar() or 0
    dispatch.send_wave(db, booking, latest + 1, now, offers, renotify=True)
    logger.info("package visit %s: provider dropped out, the visit is offered again", booking.booking_code)


# --- what a caregiver is told ---------------------------------------------------------------------------------------------------------
def offer_label(db: Session, booking: Booking) -> Optional[str]:
    """How a visit's offer reads to a caregiver ("Care package: Physiotherapist visit for PKG-AB12CD34, Mon 08 Dec"), or None for a booking
    that is not a visit's child. Names the package so the specialist knows what it belongs to."""
    if booking.package_visit_id is None:
        return None
    visit = db.get(CarePackageVisit, booking.package_visit_id)
    if visit is None:
        return None
    order = _order_of(db, visit)
    name = VISIT_LABELS[visit.kind]
    when = booking.scheduled_date.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.HOME_TIMEZONE))
    return f"Care package: {name} visit for {order.order_code}, {when:%a %d %b}"


def labels(db: Session, bookings: Sequence[Booking]) -> Dict[uuid.UUID, Dict[str, Any]]:
    """For the bookings that are visit children, which order and visit they are (one query for the page); absent for the rest. The same
    keys as ``care_package_staffing.package_labels`` plus ``visit_id`` and ``visit_status``; ``slot_id`` is null."""
    by_visit = {b.package_visit_id: b.id for b in bookings if b.package_visit_id is not None}
    if not by_visit:
        return {}
    rows = (db.query(CarePackageVisit, CarePackageOrder.order_code, CarePackageOrder.term_months)
            .join(CarePackageOrder, CarePackageOrder.id == CarePackageVisit.order_id)
            .filter(CarePackageVisit.id.in_(by_visit)).all())
    return {by_visit[v.id]: {"order_id": v.order_id, "order_code": code, "slot_id": None, "visit_id": v.id, "month_index": v.month_index,
                             "months_total": months, "provider_kind": v.kind, "ordinal": v.ordinal, "slot_status": None,
                             "visit_status": v.status,
                             "label": f"{code}: {v.kind.capitalize()} visit, month {v.month_index} of {months}"}
            for v, code, months in rows}


# --- reads ---------------------------------------------------------------------------------------------------------------------------
def visits_of(db: Session, order_id: uuid.UUID) -> List[CarePackageVisit]:
    return (db.query(CarePackageVisit).filter(CarePackageVisit.order_id == order_id)
            .order_by(CarePackageVisit.month_index, CarePackageVisit.kind, CarePackageVisit.source, CarePackageVisit.ordinal).all())


def patient_visits(db: Session, order: CarePackageOrder) -> Dict[str, Any]:
    """What the patient sees of the visits of one of their orders: month, kind, status, date and the provider's name; never the pay."""
    visits = visits_of(db, order.id) if order.payment_status == orders.PAYMENT_PAID else []
    names = {c.id: c.full_name for c in db.query(Caregiver.id, Caregiver.full_name).filter(
        Caregiver.id.in_([v.caregiver_id for v in visits if v.caregiver_id]))} if visits else {}
    return {"order_id": str(order.id), "order_code": order.order_code, "visits": [
        {"id": str(v.id), "month_index": v.month_index, "kind": v.kind, "kind_label": VISIT_LABELS[v.kind], "source": v.source,
         "status": v.status, "scheduled_for": v.scheduled_for, "provider_name": names.get(v.caregiver_id),
         "booking_id": str(v.booking_id) if v.booking_id and v.status in (VISIT_DISPATCHING, VISIT_SCHEDULED, VISIT_UNFILLED, VISIT_DONE)
         else None} for v in visits]}
