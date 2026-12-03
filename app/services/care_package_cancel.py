"""Care package cancel and refund (slice 8): the patient (or an admin on their behalf) cancels an order; what is unused is refunded by a
person's decision, never automatically.

Design: ``docs/plans/2026-11-30-care-packages.md`` 4, 11, 14 question 5. Owner decisions of 2026-12-01 (final):

* **Effective at the END of the current month.** A month that has STARTED (its first Lagos day is today or past) is used: it keeps running
  and is never refunded. Every later month is void: its slots' child bookings and its visits that have not started are cancelled, the
  carers are released (and told), and no later month is ever created (the rollover and the renewal skip a cancelled order). A child that
  has started or finished is never touched. Before the term starts nothing is used, so everything is refunded.
* **The refund, integer kobo.** ``unused_value = unused_months x monthly_list_price`` (package plus add-ons, the price BEFORE the term
  discount), and the upfront discount is clawed back from the unused months: ``refund = unused_value - min(discount, unused_value)``.
  Equivalent to ``paid - used_months x monthly_list_price`` floored at 0 (design section 11). With no month used the discount is not clawed
  back: the whole payment is refunded. Never more than is left to refund (what the order paid less every refund already committed or paid
  by Paystack): ``refunds.open_order_refund`` takes the minimum.
* **A cancel only creates a refund REQUEST** (``pending_approval``): Finance approves it through the existing refund flow (limits,
  separation of duties, Paystack send and confirm all unchanged). An admin who cancels for the patient raises it as staff, so a different
  admin approves.
* **An unpaid order** is just closed (an unpaid renewal is expired). Paystack is asked first whether it was already paid.
* **Idempotent and race-safe.** The order row lock serialises two cancels (the second returns the first's result); the refund slot is one
  open refund per order. Lock order: the future child bookings, then the order (the accept path takes booking then order).
* **A slot nobody filled** (``care_package_unfilled``): a position the patient already cancelled for that reason was refunded for the whole
  term, so every quote here uses the monthly list price WITHOUT the cancelled positions (``monthly_list``): nothing is refunded twice.
  When every position of the order was never filled and the option is open, ``cancel(..., unfilled=True)`` cancels the whole order and
  refunds ``paid - months_used x monthly_list_without_every_position`` (the specialist visits and add-ons of the used months are kept, the
  carers who never came are not), less what was already refunded.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from fastapi import Request
from sqlalchemy import func
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.core.money import naira_text
from app.core.config import settings
from app.db.models.admin import AdminUser
from app.db.models.booking import Booking, BookingStatus
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_slot import SLOT_VOID, CarePackageSlot
from app.db.models.care_package_visit import FINAL as VISIT_FINAL
from app.db.models.care_package_visit import VISIT_SKIPPED, CarePackageVisit
from app.db.models.notification import Notification
from app.db.models.patient import Patient
from app.db.models.refund import REFUND_ORIGIN_STAFF, REFUND_ORIGIN_SYSTEM, Refund, counted_refund_clause
from app.db.models.user import User
from app.services import care_package_orders as orders
from app.services import care_package_payment as payment
from app.services import care_package_visits as visits
from app.services import refunds
from app.services.audit import AuditService

logger = logging.getLogger(__name__)

STARTED = (BookingStatus.IN_PROGRESS, BookingStatus.COMPLETED)
VOIDED_VISIT_REASON = "The care package was cancelled"


# --- the pure money rule -------------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Quote:
    """What cancelling would do, all integer kobo. ``months_used`` months keep running and are not refunded."""
    months_used: int
    months_unused: int
    monthly_list_kobo: int
    paid_kobo: int
    unused_value_kobo: int
    discount_clawed_back_kobo: int
    refund_kobo: int  # before the cap by what is left to refund


def quote(term_months: int, months_used: int, monthly_list_kobo: int, discount_kobo: int, paid_kobo: int) -> Quote:
    """The refund formula. ``months_used`` 0 refunds everything paid (nothing was used, so the upfront discount stands). Otherwise the unused
    months are worth ``unused x monthly_list`` and the discount is taken back out of them, never below zero."""
    if not 0 <= months_used <= term_months:
        raise ValueError("months_used must be between 0 and the term")
    for name, value in (("monthly_list_kobo", monthly_list_kobo), ("discount_kobo", discount_kobo), ("paid_kobo", paid_kobo)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a whole number of kobo")
    unused = term_months - months_used
    unused_value = unused * monthly_list_kobo
    if months_used == 0:
        return Quote(0, unused, monthly_list_kobo, paid_kobo, unused_value, 0, paid_kobo)
    clawed = min(discount_kobo, unused_value)
    return Quote(months_used, unused, monthly_list_kobo, paid_kobo, unused_value, clawed, unused_value - clawed)


def months_used(order: CarePackageOrder, today: date) -> int:
    """How many months of the term have STARTED (their first Lagos day is today or earlier)."""
    return sum(1 for k in range(1, order.term_months + 1) if visits.month_window(order, k)[0] <= today)


def monthly_list(db: Session, order: CarePackageOrder) -> int:
    """The monthly list price (package plus add-ons, before the discount) less every position already cancelled because nobody filled it."""
    from app.services import care_package_unfilled as unfilled  # local: that module imports this one lazily too
    return order.monthly_package_kobo + order.monthly_addons_kobo - unfilled.cancelled_value(db, order)


def _quote_of(db: Session, order: CarePackageOrder, used: int) -> Quote:
    return quote(order.term_months, used, monthly_list(db, order), order.discount_kobo, int(order.paid_kobo or 0))


def suggested_refund(db: Session, order: CarePackageOrder, q: Quote) -> int:
    """What a package cancel suggests. With no place cancelled for being unfilled it is the slice 8 quote. With some, it is the TOTAL the
    patient is owed (the places' re-priced refunds plus this quote) less what has actually been refunded, so a place refund Finance rejected
    or lowered is suggested again (Finance decides again), and one paid in full is never paid twice."""
    from app.services import care_package_unfilled as unfilled
    cancelled = unfilled.cancelled_value(db, order)
    if not cancelled:
        return q.refund_kobo
    places = unfilled.total_without(order, 0) - unfilled.total_without(order, cancelled)
    return max(0, places + q.refund_kobo - _already_refunded(db, order.id))


def unfilled_refund(paid_kobo: int, months_used: int, monthly_list_without_positions: int, already_refunded_kobo: int) -> int:
    """The whole-order cancel when nobody ever filled any position: what was paid, less the used months at the list price WITHOUT every
    position (their visits and add-ons were available), less what was already refunded; never below zero."""
    return max(0, paid_kobo - months_used * monthly_list_without_positions - already_refunded_kobo)


def _unfilled_quote(db: Session, order: CarePackageOrder, used: int) -> Dict[str, int]:
    from app.services import care_package_unfilled as unfilled
    positions = {(s.provider_kind, s.ordinal) for s in db.query(CarePackageSlot).filter(
        CarePackageSlot.order_id == order.id, CarePackageSlot.month_index == 1)}
    remaining = order.monthly_package_kobo + order.monthly_addons_kobo - sum(unfilled.position_value(order, k, o) for k, o in positions)
    already = _already_refunded(db, order.id)
    return {"monthly_list_kobo": remaining, "already_refunded_kobo": already,
            "refund_kobo": unfilled_refund(int(order.paid_kobo or 0), used, remaining, already)}


def unfilled_preview(db: Session, order: CarePackageOrder, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The whole-order option of the unfilled-places screen: can every position be cancelled now, and what would be refunded (a suggestion)."""
    from app.services import care_package_unfilled as unfilled
    from app.services import refunds
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    if order.cancelled_at is not None:
        return {"can_cancel": False, "blocked_code": "order_cancelled"}
    if order.status != orders.STATUS_ACTIVE or order.payment_status != orders.PAYMENT_PAID:
        return {"can_cancel": False, "blocked_code": "order_not_running"}
    blocked = unfilled.whole_order_open(db, order, today)
    if blocked is None and refunds._open_refund(db, order.id) is not None:
        blocked = "refund_in_progress"
    if blocked is not None:
        return {"can_cancel": False, "blocked_code": blocked}
    used = months_used(order, today)
    q = _unfilled_quote(db, order, used)
    effective = visits.month_window(order, used)[1] if _live_visits_until(db, order, used) else today
    return {"can_cancel": True, "blocked_code": None, "months_used": used, "effective_on": effective,
            "monthly_list_kobo": q["monthly_list_kobo"], "already_refunded_kobo": q["already_refunded_kobo"],
            "refund_kobo": min(q["refund_kobo"], max(0, int(order.paid_kobo or 0) - q["already_refunded_kobo"]))}


def _already_refunded(db: Session, order_id: uuid.UUID) -> int:
    return int(db.query(func.coalesce(func.sum(Refund.amount_kobo), 0)).filter(Refund.subject_id == order_id, counted_refund_clause()).scalar() or 0)


# --- what can be cancelled -----------------------------------------------------------------------------------------------------------
def _blocked(order: CarePackageOrder, today: date) -> Optional[orders.OrderError]:
    if order.status == orders.STATUS_PENDING_PAYMENT and order.payment_status == orders.PAYMENT_PENDING:
        return None
    if order.status == orders.STATUS_ACTIVE and order.payment_status == orders.PAYMENT_PAID:
        if months_used(order, today) >= order.term_months:
            return orders.OrderError(409, "nothing_to_cancel", "This package is in its last month, so there is nothing left to cancel.")
        return None
    return orders.OrderError(409, "order_not_cancellable", "This order cannot be cancelled.", status=order.status)


def preview(db: Session, order: CarePackageOrder, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What cancelling this order would do, for the screen that asks the patient to confirm. Read-only; the money is a SUGGESTION: a person
    at Oakly approves the refund (and may lower it)."""
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    if order.cancelled_at is not None:
        return {"can_cancel": False, "blocked_code": "already_cancelled", "blocked_message": "This order is already cancelled."}
    blocked = _blocked(order, today)
    if blocked is not None:
        return {"can_cancel": False, "blocked_code": blocked.code, "blocked_message": blocked.message}
    if order.status == orders.STATUS_PENDING_PAYMENT:
        return {"can_cancel": True, "kind": "unpaid", "effective_on": today, "refund_kobo": 0, "needs_approval": False,
                "message": "This order is not paid, so cancelling it only closes it. Nothing is charged."}
    used = months_used(order, today)
    q = _quote_of(db, order, used)
    left = max(0, int(order.paid_kobo or 0) - _already_refunded(db, order.id))
    effective = visits.month_window(order, used)[1] if used else today
    return {"can_cancel": True, "kind": "paid", "effective_on": effective, "months_used": q.months_used, "months_unused": q.months_unused,
            "monthly_list_kobo": q.monthly_list_kobo, "paid_kobo": q.paid_kobo, "unused_value_kobo": q.unused_value_kobo,
            "discount_clawed_back_kobo": q.discount_clawed_back_kobo, "refund_kobo": min(suggested_refund(db, order, q), left),
            "already_refunded_kobo": int(order.paid_kobo or 0) - left, "needs_approval": True,
            "voids": _voidable_counts(db, order, used),
            "message": ("Nothing has started yet, so the whole package is cancelled and the whole payment is refunded once Oakly approves it."
                        if used == 0 else
                        "Your care continues until the end of the month that has started. The months after it are cancelled.")}


def _voidable_counts(db: Session, order: CarePackageOrder, used: int) -> Dict[str, int]:
    slots = db.query(CarePackageSlot).filter(CarePackageSlot.order_id == order.id, CarePackageSlot.month_index > used,
                                             CarePackageSlot.status != SLOT_VOID).count()
    vs = db.query(CarePackageVisit).filter(CarePackageVisit.order_id == order.id, CarePackageVisit.month_index > used,
                                           CarePackageVisit.status.notin_(tuple(VISIT_FINAL))).count()
    return {"slots": slots, "visits": vs}


# --- cancelling ----------------------------------------------------------------------------------------------------------------------
def _live_visits_until(db: Session, order: CarePackageOrder, used: int) -> bool:
    """True when a specialist or add-on visit of the used months can still happen (not done, skipped or lapsed)."""
    return db.query(CarePackageVisit.id).filter(CarePackageVisit.order_id == order.id, CarePackageVisit.month_index <= used,
                                                CarePackageVisit.status.notin_(tuple(VISIT_FINAL))).first() is not None


def _check_unfilled(db: Session, order: CarePackageOrder, today: date) -> None:
    """Refuse the unfilled whole-order cancel unless it is open: a running paid order, every position never filled, 14 days passed for
    each, and no refund already open (one open refund per order)."""
    from app.services import care_package_unfilled as unfilled_rule
    if order.status != orders.STATUS_ACTIVE or order.payment_status != orders.PAYMENT_PAID:
        raise orders.OrderError(409, "order_not_cancellable", "This order cannot be cancelled.", status=order.status)
    blocked = unfilled_rule.whole_order_open(db, order, today)
    messages = {"slot_filled": "A carer has taken a place in this package: cancel the package the usual way instead.",
                "option_not_open": "This option opens once the carer places have been unfilled for "
                                   f"{settings.CARE_PACKAGE_UNFILLED_REFUND_DAYS} days.",
                "no_position": "This package has no carer place to cancel."}
    if blocked is not None:
        raise orders.OrderError(409, blocked, messages[blocked])
    if refunds._open_refund(db, order.id) is not None:
        raise orders.OrderError(409, "refund_in_progress", "A refund for this package is being reviewed. Try again once it is decided.")


def _future_child_ids(db: Session, order_id: uuid.UUID, used: int) -> List[uuid.UUID]:
    ids = {b for (b,) in db.query(CarePackageSlot.booking_id).filter(
        CarePackageSlot.order_id == order_id, CarePackageSlot.month_index > used, CarePackageSlot.booking_id.isnot(None))}
    ids |= {b for (b,) in db.query(CarePackageVisit.booking_id).filter(
        CarePackageVisit.order_id == order_id, CarePackageVisit.month_index > used, CarePackageVisit.booking_id.isnot(None))}
    return sorted(ids)


def _void_future(db: Session, order: CarePackageOrder, used: int, now: datetime) -> List[tuple]:
    """Cancel every later month's slots and visits that have not started. Returns ``(caregiver_id, booking_id)`` of carers to tell after the
    commit. A child that has started or finished is left exactly as it is."""
    held: List[tuple] = []
    for slot in db.query(CarePackageSlot).filter(CarePackageSlot.order_id == order.id, CarePackageSlot.month_index > used).all():
        child = db.get(Booking, slot.booking_id) if slot.booking_id else None
        if child is not None and child.status in STARTED:
            continue
        if child is not None and child.status != BookingStatus.CANCELLED:
            who = visits._cancel_child(db, child, "package_cancelled", now)  # the slot follows its child to void
            if who is not None:
                held.append((who, child.id))
        elif slot.status != SLOT_VOID:
            slot.status = SLOT_VOID
    for visit in db.query(CarePackageVisit).filter(CarePackageVisit.order_id == order.id, CarePackageVisit.month_index > used).all():
        if visit.status in VISIT_FINAL:
            continue
        child = db.get(Booking, visit.booking_id) if visit.booking_id else None
        if child is not None and child.status in STARTED:
            continue
        visit.status, visit.skipped_reason = VISIT_SKIPPED, VOIDED_VISIT_REASON
        if child is not None and child.status != BookingStatus.CANCELLED:
            who = visits._cancel_child(db, child, "package_cancelled", now)
            if who is not None:
                held.append((who, child.id))
    return held


def _notice(db: Session, order: CarePackageOrder, title: str, body: str, key: str) -> None:
    """A feed notice for the patient, once per ``key`` (an in-transaction row; no push: the caller holds locks)."""
    user_id = (db.query(Patient.user_id).join(User, User.id == Patient.user_id)
               .filter(Patient.id == order.patient_id, User.is_active.is_(True)).scalar())
    if user_id is None:
        return
    db.execute(insert(Notification).values(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"package-cancel:{key}"), user_id=user_id, type="package_cancelled", title=title, body=body,
        data={"order_id": str(order.id), "target": "package_order"}, created_at=datetime.utcnow()).on_conflict_do_nothing(index_elements=["id"]))


def refund_summary(db: Session, order: CarePackageOrder) -> Optional[Dict[str, Any]]:
    """The order's latest refund as the patient reads it: its status, what was suggested, what Finance approved, what has been paid out."""
    refund = db.query(Refund).filter(Refund.subject_id == order.id).order_by(Refund.created_at.desc(), Refund.id).first()
    if refund is None:
        return None
    return {"status": refund.status, "suggested_kobo": refund.suggested_amount_kobo, "approved_kobo": refund.amount_kobo,
            "refunded_kobo": int(order.refund_kobo or 0), "requested_at": refund.created_at, "processed_at": refund.processed_at}


def cancellation_view(db: Session, order: CarePackageOrder) -> Optional[Dict[str, Any]]:
    """The ``cancellation`` object of an order's reads (null until it is cancelled)."""
    if order.cancelled_at is None:
        return None
    return {"cancelled_at": order.cancelled_at, "effective_on": order.cancel_effective_on, "months_used": order.cancel_months_used,
            "reason": order.cancel_reason, "cancelled_by": order.cancelled_by, "refund": refund_summary(db, order)}


def cancel(db: Session, order_id: uuid.UUID, *, by: str, reason: Optional[str], admin: Optional[AdminUser] = None,
           patient_id: Optional[uuid.UUID] = None, request: Optional[Request] = None, now: Optional[datetime] = None,
           unfilled: bool = False) -> Dict[str, Any]:
    """Cancel an order (``by`` is ``patient`` or ``admin``). Commits. Returns ``{"outcome": cancelled | already_cancelled, "order": row,
    "pushes": [...]}``; a second call returns the first's result and changes nothing. ``patient_id`` (the patient endpoint) makes another
    patient's order a 404. ``unfilled``: the whole order because nobody ever filled any of its positions (``care_package_unfilled``): every
    position is cancelled for the whole term and the refund is ``unfilled_refund``; refused unless that option is open."""
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    probe = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).populate_existing().first()
    if probe is None or (patient_id is not None and probe.patient_id != patient_id):
        db.rollback()
        raise orders.OrderError(404, "order_not_found", "We could not find that order.")
    was_unpaid = probe.status == orders.STATUS_PENDING_PAYMENT and probe.payment_status == orders.PAYMENT_PENDING
    used_guess = months_used(probe, today)
    db.rollback()
    # money may be at Paystack already (a late webhook): settle the order itself, and any unpaid renewal that is about to be closed with it,
    # BEFORE anything is closed; a payment that settles makes it a paid order (or a paid renewal, which blocks the cancel)
    to_check = ([order_id] if was_unpaid else []) + [r for (r,) in db.query(CarePackageOrder.id).filter(
        CarePackageOrder.renews_order_id == order_id, CarePackageOrder.status == orders.STATUS_PENDING_PAYMENT,
        CarePackageOrder.payment_status == orders.PAYMENT_PENDING)]
    db.rollback()
    for check_id in to_check:
        if payment.verify_and_settle(db, check_id) == payment.SettleOutcome.UNREACHABLE:
            raise orders.OrderError(503, "payment_check_unavailable",
                                    "We could not check your payment with our payment provider. Please try again in a moment.")
    try:
        # the future children first (booking, then order: the order of the accept path), in id order; the unfilled mode also cancels
        # every slot of every month, so it locks all of them
        child_ids = set(_future_child_ids(db, order_id, used_guess))
        if unfilled:
            child_ids |= {b for (b,) in db.query(CarePackageSlot.booking_id).filter(
                CarePackageSlot.order_id == order_id, CarePackageSlot.booking_id.isnot(None))}
        for child_id in sorted(child_ids):
            db.query(Booking.id).filter(Booking.id == child_id).with_for_update().first()
        order = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).with_for_update().populate_existing().first()
        if order.cancelled_at is not None:
            db.rollback()
            return {"outcome": "already_cancelled", "order_id": order_id, "pushes": []}
        if unfilled:
            _check_unfilled(db, order, today)
        else:
            blocked = _blocked(order, today)
            if blocked is not None:
                raise blocked
        before = {"status": order.status}
        if order.status == orders.STATUS_PENDING_PAYMENT:  # unpaid: close it (an unpaid renewal is expired)
            order.status = orders.STATUS_EXPIRED if order.renews_order_id is not None else orders.STATUS_CANCELLED
            order.payment_expires_at = min(order.payment_expires_at, now)
            used, held, summary = 0, [], {"kind": "unpaid"}
            order.cancel_effective_on = today
        else:
            used = months_used(order, today)
            live = (db.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == order.id,
                                                      CarePackageOrder.status.in_(orders.LIVE_RENEWAL_STATUSES))
                    .with_for_update().all())
            if any(r.payment_status == orders.PAYMENT_PAID for r in live):
                raise orders.OrderError(409, "renewal_paid", "This package has a paid renewal. Cancel the renewal first.",
                                        renewal_order_id=str(next(r.id for r in live if r.payment_status == orders.PAYMENT_PAID)))
            for r in live:  # an unpaid renewal of a package that is ending is closed with it
                r.status, r.payment_expires_at = orders.STATUS_EXPIRED, min(r.payment_expires_at, now)
            if unfilled:  # every position nobody ever filled is cancelled for the whole term, then the later months as usual
                from app.services import care_package_unfilled as unfilled_rule
                slots = db.query(CarePackageSlot).filter(CarePackageSlot.order_id == order.id).populate_existing().all()
                by_position: Dict[tuple, List[CarePackageSlot]] = {}
                for slot in slots:
                    by_position.setdefault((slot.provider_kind, slot.ordinal), []).append(slot)
                held = []
                for position_slots in by_position.values():
                    if not any(s.month_index == 1 and s.position_cancelled_at is not None for s in position_slots):
                        held += unfilled_rule.void_position(db, order, position_slots, now)
                db.flush()
                # no place is left to owe make-up days: the extension goes (never before today), so visits and add-ons stop at the end as sold
                unfilled_rule.apply_extension(db, order, slots, today)
            held = (held if unfilled else []) + _void_future(db, order, used, now)
            order.status = orders.STATUS_CANCELLED
            order.cancel_effective_on = visits.month_window(order, used)[1] if used else today
            if unfilled and not _live_visits_until(db, order, used):  # no carer ever came and no visit is left: nothing continues
                order.cancel_effective_on = today
            if unfilled:
                uq = _unfilled_quote(db, order, used)
                suggested, kind = uq["refund_kobo"], "no_caregiver_found"
                note = (f"Package {order.order_code} cancelled because no carer ever filled any place; {used} of {order.term_months} months "
                        f"started. Paid {naira_text(int(order.paid_kobo or 0))} - {used} x {naira_text(uq['monthly_list_kobo'])} (monthly list "
                        f"without the carer places) - already refunded {naira_text(uq['already_refunded_kobo'])}: suggested "
                        f"{naira_text(suggested)}.")
            else:
                q = _quote_of(db, order, used)
                suggested = suggested_refund(db, order, q)
                kind = "cancelled_by_booker" if by == "patient" else "admin_cancelled"
                note = (f"Package {order.order_code} cancelled; {q.months_used} of {order.term_months} months used. Unused "
                        f"{q.months_unused} x {naira_text(q.monthly_list_kobo)} = {naira_text(q.unused_value_kobo)}, discount clawed back "
                        f"{naira_text(q.discount_clawed_back_kobo)}, suggested {naira_text(q.refund_kobo)} (capped by what is left to "
                        f"refund).")
            refund = refunds.open_order_refund(
                db, order, reason_code=kind, origin=REFUND_ORIGIN_SYSTEM if by == "patient" else REFUND_ORIGIN_STAFF,
                suggested_kobo=suggested, requested_by_admin_id=admin.id if (admin is not None and by == "admin") else None, note=note)
            if refund is None and suggested > 0:  # an open refund already exists (say, one Paystack's dashboard refund opened): Finance adjusts that one
                logger.warning("Care package order %s cancelled with %s kobo refundable but no new refund request (one is already open)",
                               order.order_code, suggested)
            summary = {"kind": "paid", "months_used": used, "suggested_refund_kobo": refund.suggested_amount_kobo if refund else 0,
                       "refund_id": str(refund.id) if refund else None}
        order.cancelled_at, order.cancel_reason, order.cancelled_by = now, (reason or None), by
        order.cancelled_by_admin_id = admin.id if admin is not None else None
        order.cancel_months_used = used
        if order.payment_status == orders.PAYMENT_PAID and unfilled:
            _notice(db, order, "Your care package is cancelled",
                    "No carer could be found for it. " + (f"Its other visits continue until {order.cancel_effective_on:%d %b}. "
                                                          if order.cancel_effective_on > today else "")
                    + "We'll review your refund and tell you when it is sent.", f"{order.id}:cancelled")
        elif order.payment_status == orders.PAYMENT_PAID:
            _notice(db, order, "Your care package is cancelled",
                    f"Your care continues until {order.cancel_effective_on:%d %b}. We'll review your refund and tell you when it is sent.",
                    f"{order.id}:cancelled")
        if admin is not None:
            AuditService(db).record(admin_user_id=admin.id, action="package_order.cancel", entity_type="care_package_order",
                                    entity_id=order.id, before=before, after={"status": order.status, **summary,
                                                                                "effective_on": str(order.cancel_effective_on)},
                                    reason=reason, request=request)
        db.commit()
    except Exception:
        db.rollback()
        raise
    for caregiver_id, booking_id in held:
        visits._push_cancelled(db, caregiver_id, booking_id)
    logger.info("Care package order %s cancelled by %s; %d month(s) used", order_id, by, used)
    return {"outcome": "cancelled", "order_id": order_id, "pushes": held}
