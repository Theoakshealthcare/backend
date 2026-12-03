"""Care package slot nobody fills (design ``docs/plans/2026-11-30-care-packages.md`` section 11, question 6; owner accepted the default).

A month-1 provider slot (carer or nurse position) that nobody takes after the term starts:

* **Alert** (``CARE_PACKAGE_STAFFING_GRACE_DAYS``, 3): still never filled that many days after its first visit day, the admins who assign
  bookings are e-mailed and the patient is told. The slot is already in the admin staffing queue; the queue now shows how many days it
  went unstaffed and that the alert fired.
* **Extension (no money moves)**: the order's ``ends_on`` moves by the unstaffed days, and the position's LAST-month child carries them as
  make-up care. Counting is whole Lagos days (``lost_days``): from the slot's first visit day up to, not including, the Lagos day it was
  first filled (today while it is still unfilled: today may still be filled), never past month 1's last day as sold. The count is a pure
  function of the rows, recomputed on every run and stored as a maximum, so a re-run, two workers or a missed run never count a day twice
  or lose one. ``extension_days`` = the largest count among the positions that are still live (one end date for the order; each position
  gets its OWN days back as make-up, never another position's).
* **Option to cancel** (``CARE_PACKAGE_UNFILLED_REFUND_DAYS``, 14): a position nobody has EVER filled (in any month) may then be cancelled
  by the patient for the rest of the term, with a refund REQUEST that Finance approves through the existing refund flow (as a package
  cancel). Every position empty: the whole order may be cancelled the same way (``care_package_cancel.cancel(..., unfilled=True)``).

The money, integer kobo (worked examples in the SOP ``docs/sop/2026-12-02-care-package-unfilled-slot.md``):

* a position's monthly value ``v = floor(monthly_package_kobo x weight(kind) / sum of the weights of every unit of a month)``, from the
  order's ``pay_terms`` snapshot (the same split as provider pay, applied to the PRICE, not the pool). Add-ons are not part of it.
* cancelling positions re-prices the order: ``total(C) = S - min(discount, S)`` with ``S = subtotal - term x sum(v of C)``; the refund of a
  position is ``total(cancelled before) - total(cancelled before + this one)``. The upfront discount is kept while the order still
  qualifies (it is flat per order). Never more than is left to refund (``refunds.open_order_refund`` takes the minimum).
* the make-up care of a longer order is worked by the LAST month's carer, whose share did not pay for it: their child is topped up by
  ``floor(share x makeup_days / sold_term_days)`` from the platform's side (the patient pays nothing). A 1-month order's make-up is added to
  the very child that lost the days, so nobody is paid twice and nothing is topped up.

Locks: the cron takes the children and then the order with ``SKIP LOCKED`` (it never waits, so it cannot deadlock with an accept, which takes
booking then order, or with a cancel); the patient's cancel takes the children then the order like the package cancel and the accept path.
"""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from fractions import Fraction
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from zoneinfo import ZoneInfo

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
from app.db.models.notification import Notification
from app.db.models.patient import Patient
from app.db.models.refund import REFUND_ORIGIN_STAFF, REFUND_ORIGIN_SYSTEM, Refund, counted_refund_clause
from app.db.models.user import User
from app.services import care_package_orders as orders
from app.services.audit import AuditService

logger = logging.getLogger(__name__)

Position = Tuple[str, int]  # (provider kind, ordinal)
NOTICE_TYPE = "package_staffing"
TARGET_PACKAGE_ORDER = "package_order"
REFUND_REASON = "no_caregiver_found"
CLOSED = (BookingStatus.COMPLETED, BookingStatus.CANCELLED)


# --- pure rules ------------------------------------------------------------------------------------------------------------------------
def lost_days(first_day: date, first_filled_on: Optional[date], month_end: date, today: date) -> int:
    """Whole Lagos days a month-1 slot went by with nobody: ``[first_day, stop)`` where ``stop`` is the day it was first filled (that day
    counts as staffed) or, still unfilled, today (not over yet), and never past ``month_end`` (month 1's last day as sold)."""
    stop = first_filled_on if first_filled_on is not None else today
    stop = min(stop, month_end + timedelta(days=1))
    return max(0, (stop - first_day).days)


def position_value(order: CarePackageOrder, kind: str, ordinal: int) -> int:
    """What one provider position is worth per month: ``floor(monthly_package x weight / sum of weights)`` over the order's sold units."""
    units = (order.pay_terms or {}).get("monthly", {}).get("units", [])
    total = sum((Fraction(str(u["weight"])) for u in units), Fraction(0))
    unit = next((u for u in units if u.get("unit") == "slot" and u["kind"] == kind and int(u["ordinal"]) == ordinal), None)
    if unit is None or total <= 0:
        raise ValueError(f"order {order.order_code} has no {kind} {ordinal} unit in its pay terms")
    return int(Fraction(int(order.monthly_package_kobo)) * Fraction(str(unit["weight"])) / total)


def total_without(order: CarePackageOrder, cancelled_monthly_value: int) -> int:
    """The order re-priced without positions worth ``cancelled_monthly_value`` a month: the flat discount still applies, never below 0."""
    subtotal = int(order.subtotal_kobo) - int(order.term_months) * cancelled_monthly_value
    return subtotal - min(int(order.discount_kobo), max(subtotal, 0))


def position_refund(order: CarePackageOrder, cancelled_before: int, value: int) -> int:
    """The refund of one more position: the drop in the re-priced total."""
    return total_without(order, cancelled_before) - total_without(order, cancelled_before + value)


def makeup_pay(order: CarePackageOrder, share_kobo: int, makeup_days: int, sold_term_days: int) -> int:
    """The top-up of a last-month child for ``makeup_days`` of make-up care: ``floor(share x days / sold days)``. Zero for a 1-month order
    (its make-up is added to the very child that lost the days) and for no days."""
    if order.term_months <= 1 or makeup_days <= 0 or sold_term_days <= 0:
        return 0
    return share_kobo * makeup_days // sold_term_days


# --- reading the rows ------------------------------------------------------------------------------------------------------------------
def month1_end(order: CarePackageOrder) -> date:
    """Month 1's last day as SOLD (an extension never makes month 1 longer for the count)."""
    return orders.add_months(order.starts_on, 1) - timedelta(days=1)


def lagos_day(moment: Optional[datetime]) -> Optional[date]:
    """The ``HOME_TIMEZONE`` calendar day of a naive UTC timestamp (a stored moment, not "today")."""
    if moment is None:
        return None
    return moment.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.HOME_TIMEZONE)).date()


def _slots(db: Session, order_id: uuid.UUID) -> List[CarePackageSlot]:
    return (db.query(CarePackageSlot).filter(CarePackageSlot.order_id == order_id)
            .order_by(CarePackageSlot.month_index, CarePackageSlot.provider_kind, CarePackageSlot.ordinal).all())


def _by_position(slots: Iterable[CarePackageSlot]) -> Dict[Position, List[CarePackageSlot]]:
    out: Dict[Position, List[CarePackageSlot]] = {}
    for s in slots:
        out.setdefault((s.provider_kind, s.ordinal), []).append(s)
    return out


def cancelled_positions(db: Session, order_id: uuid.UUID) -> Set[Position]:
    return {(k, o) for k, o in db.query(CarePackageSlot.provider_kind, CarePackageSlot.ordinal).filter(
        CarePackageSlot.order_id == order_id, CarePackageSlot.month_index == 1, CarePackageSlot.position_cancelled_at.isnot(None))}


def cancelled_value(db: Session, order: CarePackageOrder) -> int:
    """The monthly value of every position already cancelled because nobody filled it."""
    return sum(position_value(order, k, o) for k, o in cancelled_positions(db, order.id))


def never_filled(position_slots: Sequence[CarePackageSlot]) -> bool:
    return all(s.first_filled_at is None for s in position_slots)


def first_day(db: Session, order: CarePackageOrder, slot: CarePackageSlot) -> date:
    """The slot's first visit day: its child's ``start_date`` (an order paid late starts the day after payment), else ``starts_on``."""
    if slot.booking_id is not None:
        recipe = db.query(Booking.recurrence).filter(Booking.id == slot.booking_id).scalar() or {}
        if recipe.get("start_date"):
            return date.fromisoformat(recipe["start_date"])
    return order.starts_on


def _live_month1(slots: Sequence[CarePackageSlot]) -> List[CarePackageSlot]:
    return [s for s in slots if s.month_index == 1 and s.position_cancelled_at is None]


def target_extension(slots: Sequence[CarePackageSlot]) -> int:
    """``extension_days`` the order should have: the largest stored count among live month-1 positions."""
    return max((s.unstaffed_days for s in _live_month1(slots)), default=0)


def makeup_plan(db: Session, order: CarePackageOrder) -> Dict[Position, int]:
    """Make-up calendar days owed to each live position's last-month child: its own lost days, never more than the order's extension."""
    if not order.extension_days:
        return {}
    return {(s.provider_kind, s.ordinal): min(s.unstaffed_days, order.extension_days)
            for s in _live_month1(_slots(db, order.id)) if s.unstaffed_days > 0}


# --- notices ---------------------------------------------------------------------------------------------------------------------------
@dataclass
class Outbox:
    """What to send after the commit: admin e-mails ``(event, order id, order code)`` and patient pushes ``(user id, title, body, order)``."""
    admin: List[Tuple[str, uuid.UUID, str]] = field(default_factory=list)
    pushes: List[Tuple[uuid.UUID, str, str, uuid.UUID]] = field(default_factory=list)


def _patient_user(db: Session, order: CarePackageOrder) -> Optional[uuid.UUID]:
    return (db.query(Patient.user_id).join(User, User.id == Patient.user_id)
            .filter(Patient.id == order.patient_id, User.is_active.is_(True)).scalar())


def _notice(db: Session, order: CarePackageOrder, outbox: Outbox, key: str, title: str, body: str, push: bool = True) -> None:
    """A feed notice for the patient, once per ``key`` (its id is derived from it), and a push after the commit."""
    user_id = _patient_user(db, order)
    if user_id is None:
        return
    db.execute(insert(Notification).values(
        id=uuid.uuid5(uuid.NAMESPACE_URL, f"package-unfilled:{key}"), user_id=user_id, type=NOTICE_TYPE, title=title, body=body,
        data={"order_id": str(order.id), "target": TARGET_PACKAGE_ORDER}, created_at=datetime.utcnow())
        .on_conflict_do_nothing(index_elements=["id"]))
    if push:
        outbox.pushes.append((user_id, title, body, order.id))


def send(db: Session, outbox: Outbox) -> None:
    """After the commit. Best effort: the feed rows and the claims are already committed."""
    from app.services import admin_notify
    from app.services import push as push_service
    for event, order_id, code in outbox.admin:
        admin_notify.notify_package_order(event, order_id, code)
    for user_id, title, body, order_id in outbox.pushes:
        try:
            push_service.get_push_service().send_to_users(
                db, [user_id], title=title, body=body, data={"type": NOTICE_TYPE, "order_id": str(order_id), "target": TARGET_PACKAGE_ORDER})
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.warning("push: unfilled-slot notice for order %s failed", order_id, exc_info=True)


def _kind_word(kind: str) -> str:
    return "nurse" if kind == "nurse" else "carer"


# --- the extension and the make-up -----------------------------------------------------------------------------------------------------
def _locked_renewals(db: Session, order: CarePackageOrder) -> List[CarePackageOrder]:
    """Every live renewal of the order, LOCKED before anyone decides from its payment status: a settlement holding a renewal's lock
    finishes first, so a renewal that is being paid right now is seen as paid (the parent's lock is held by the caller; settlement never
    takes it, so this cannot deadlock). Slice 8's cancel takes them the same way."""
    return (db.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == order.id,
                                              CarePackageOrder.status.in_(orders.LIVE_RENEWAL_STATUSES))
            .order_by(CarePackageOrder.id).with_for_update().populate_existing().all())


def apply_extension(db: Session, order: CarePackageOrder, slots: Sequence[CarePackageSlot], today: date) -> int:
    """Move ``ends_on`` to the sold end plus the target extension (it can shrink when a position is cancelled, but never to before today:
    a term that is running past its sold end keeps running at least until today). A PAID renewal freezes it (its first month starts the day
    after ``ends_on``); an unpaid one is moved with it, so the next term still starts the day after this one ends and its link still expires
    when this term ends. The caller holds the order lock. Returns the change in days."""
    sold_end = order.ends_on - timedelta(days=int(order.extension_days or 0))
    target = target_extension(slots)
    if sold_end + timedelta(days=target) < min(order.ends_on, today):
        target = (min(order.ends_on, today) - sold_end).days
    delta = target - int(order.extension_days or 0)
    if delta == 0:
        return 0
    renewals = _locked_renewals(db, order)
    if any(r.payment_status == orders.PAYMENT_PAID for r in renewals):
        logger.warning("Care package order %s: extension stays at %s day(s), not %s: its renewal is already paid",
                       order.order_code, order.extension_days, target)
        return 0
    order.ends_on = order.ends_on + timedelta(days=delta)
    order.extension_days = target
    for renewal in [r for r in renewals if r.status == orders.STATUS_PENDING_PAYMENT and r.payment_status == orders.PAYMENT_PENDING]:
        renewal.starts_on = order.ends_on + timedelta(days=1)
        renewal.ends_on = orders.add_months(renewal.starts_on, renewal.term_months) - timedelta(days=1)
        renewal.payment_expires_at = orders.renewal_expiry(order)
    logger.info("Care package order %s: term end moved by %+d day(s) to %s (%s day(s) in all)", order.order_code, delta, order.ends_on,
                order.extension_days)
    return delta


def apply_makeup(db: Session, order: CarePackageOrder, slots: Sequence[CarePackageSlot]) -> int:
    """Add each live position's owed make-up days to its EXISTING last-month child (one not yet created gets them from ``create_month``).
    The caller holds the child locks. Returns how many children changed. A child that has closed is left alone (logged)."""
    from app.services import care_package_staffing as staffing
    from app.services import visit_days
    plan = makeup_plan(db, order)
    changed = 0
    for slot in slots:
        if slot.month_index != order.term_months or slot.booking_id is None or (slot.provider_kind, slot.ordinal) not in plan:
            continue
        owed = plan[(slot.provider_kind, slot.ordinal)]
        if owed <= slot.makeup_days:
            continue
        child = db.get(Booking, slot.booking_id)
        if child is None or child.status in CLOSED:
            logger.warning("Care package order %s: %s %s's last month is closed; %s make-up day(s) not added",
                           order.order_code, slot.provider_kind, slot.ordinal, owed - slot.makeup_days)
            continue
        add = owed - slot.makeup_days
        visit_days.extend_series(db, child, add)
        sold_days = staffing._schedule_of(order, slot.provider_kind)[2]
        new_pay = makeup_pay(order, int(slot.provider_pay_kobo), owed, sold_days)
        top_up = new_pay - int(slot.makeup_pay_kobo or 0)
        child.service_fee_kobo = int(child.service_fee_kobo) + top_up
        child.total_amount_kobo = int(child.total_amount_kobo) + top_up
        slot.makeup_days, slot.makeup_pay_kobo = owed, new_pay
        slot.visit_days = int((child.recurrence or {}).get("visit_days", slot.visit_days))
        changed += 1
    return changed


# --- the cron --------------------------------------------------------------------------------------------------------------------------
def _refresh_counts(db: Session, order: CarePackageOrder, slots: Sequence[CarePackageSlot], today: date, now: datetime,
                    outbox: Outbox) -> None:
    """Recount each live month-1 slot's lost days (a stored maximum), and fire each notice once."""
    grace, refund_days = settings.CARE_PACKAGE_STAFFING_GRACE_DAYS, settings.CARE_PACKAGE_UNFILLED_REFUND_DAYS
    by_position = _by_position(slots)
    end = month1_end(order)
    for slot in _live_month1(slots):
        if slot.status == SLOT_VOID and slot.first_filled_at is None:
            continue  # its child was cancelled (say, by an admin): nobody can fill it, nothing more to count
        start = first_day(db, order, slot)
        slot.unstaffed_days = max(int(slot.unstaffed_days or 0), lost_days(start, lagos_day(slot.first_filled_at), end, today))
        if not never_filled(by_position[(slot.provider_kind, slot.ordinal)]):
            continue
        waited = (today - start).days
        word = _kind_word(slot.provider_kind)
        if waited >= grace and slot.unstaffed_alerted_at is None:
            slot.unstaffed_alerted_at = now
            outbox.admin.append(("package_slot_unfilled", order.id, order.order_code))
            _notice(db, order, outbox, f"{slot.id}:alert", "We are still finding your " + word,
                    f"Nobody has taken {word} place {slot.ordinal} of your care package yet. We are on it, and your package will run "
                    "longer by every day it waits, at no cost to you.")
        if waited >= refund_days and slot.refund_option_notified_at is None:
            slot.refund_option_notified_at = now
            outbox.admin.append(("package_slot_refund_option", order.id, order.order_code))
            _notice(db, order, outbox, f"{slot.id}:refund-option", f"You can cancel the unfilled {word} place",
                    f"{word.capitalize()} place {slot.ordinal} of your care package is still unfilled. You can keep waiting (your package "
                    "keeps running longer) or cancel that place and get its share of the price back.")


CANDIDATE_DAYS = 40  # month 1 is at most 31 days: after it nothing here can change (the count is capped at its last day)


def _candidates(db: Session, today: date) -> List[uuid.UUID]:
    """Running paid orders still in (or just past) month 1 that have a live month-1 slot. Every one is recounted: a slot filled late may
    never have been counted while it waited (filled before the first run of the day), so "unfilled now" alone would miss its days."""
    rows = (db.query(CarePackageOrder.id).join(CarePackageSlot, CarePackageSlot.order_id == CarePackageOrder.id)
            .filter(CarePackageOrder.status == orders.STATUS_ACTIVE, CarePackageOrder.payment_status == orders.PAYMENT_PAID,
                    CarePackageOrder.cancelled_at.is_(None), CarePackageOrder.ends_on >= today,
                    CarePackageOrder.starts_on >= today - timedelta(days=CANDIDATE_DAYS), CarePackageOrder.starts_on <= today,
                    CarePackageSlot.month_index == 1, CarePackageSlot.position_cancelled_at.is_(None))
            .distinct().all())
    return [r.id for r in rows]


def _child_ids(db: Session, order_id: uuid.UUID, position: Optional[Position] = None) -> Set[uuid.UUID]:
    query = db.query(CarePackageSlot.booking_id).filter(CarePackageSlot.order_id == order_id, CarePackageSlot.booking_id.isnot(None))
    if position is not None:
        query = query.filter(CarePackageSlot.provider_kind == position[0], CarePackageSlot.ordinal == position[1])
    return {b for (b,) in query}


def _lock_children_skip(db: Session, order_id: uuid.UUID) -> Optional[Set[uuid.UUID]]:
    """Lock every child of the order's slots without waiting. None when another transaction holds one (the order is retried next run);
    else the set locked (the caller re-reads it under the order lock: a child created in between means retry next run)."""
    ids = sorted(_child_ids(db, order_id))
    if not ids:
        return set()
    got = db.query(Booking.id).filter(Booking.id.in_(ids)).order_by(Booking.id).with_for_update(skip_locked=True).all()
    return set(ids) if len(got) == len(ids) else None


def process_order(db: Session, order: CarePackageOrder, now: datetime, outbox: Outbox) -> None:
    """One locked order: recount, notices, extension, make-up. Flushes; the caller commits."""
    today = orders.home_today(now)
    slots = _slots(db, order.id)
    _refresh_counts(db, order, slots, today, now, outbox)
    apply_extension(db, order, slots, today)
    apply_makeup(db, order, slots)


def sweep(db: Session, now: Optional[datetime] = None) -> int:
    """Cron: every running paid order with a month-1 slot that is unfilled (or was, and is owed make-up care). Returns how many orders
    were processed. Never waits for a lock; idempotent (the counts are recomputed, the notices claimed once)."""
    now = now or datetime.utcnow()
    candidates = _candidates(db, orders.home_today(now))
    db.rollback()
    done = 0
    for order_id in candidates:
        outbox = Outbox()
        try:
            locked = _lock_children_skip(db, order_id)
            if locked is None:
                db.rollback()
                continue
            order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id, CarePackageOrder.status == orders.STATUS_ACTIVE,
                                                       CarePackageOrder.cancelled_at.is_(None))
                     .with_for_update(skip_locked=True).populate_existing().first())
            if order is None or not _child_ids(db, order_id) <= locked:  # a month was created in between: its child is not ours yet
                db.rollback()
                continue
            process_order(db, order, now, outbox)
            db.commit()
            done += 1
        except Exception:
            db.rollback()
            logger.exception("unfilled-slot sweep failed for order %s", order_id)
            continue
        send(db, outbox)
    return done


# --- the patient's option ------------------------------------------------------------------------------------------------------------
def _already_refunded(db: Session, order_id: uuid.UUID) -> int:
    return int(db.query(func.coalesce(func.sum(Refund.amount_kobo), 0)).filter(Refund.subject_id == order_id, counted_refund_clause()).scalar() or 0)


def _left(db: Session, order: CarePackageOrder) -> int:
    return max(0, int(order.paid_kobo or 0) - _already_refunded(db, order.id))


def _position_state(db: Session, order: CarePackageOrder, slot: CarePackageSlot, position_slots: Sequence[CarePackageSlot],
                    live_count: int, today: date) -> Dict[str, Any]:
    start = first_day(db, order, slot)
    opens_on = start + timedelta(days=settings.CARE_PACKAGE_UNFILLED_REFUND_DAYS)
    empty = never_filled(position_slots)
    blocked: Optional[str] = None
    if slot.position_cancelled_at is not None:
        blocked = "already_cancelled"
    elif not empty:
        blocked = "slot_filled"
    elif today < opens_on:
        blocked = "option_not_open"
    elif live_count <= 1:
        blocked = "last_position"
    return {"slot_id": str(slot.id), "provider_kind": slot.provider_kind, "ordinal": slot.ordinal, "status": slot.status,
            "never_filled": empty, "first_visit_on": start, "unstaffed_days": int(slot.unstaffed_days or 0),
            "alerted_at": slot.unstaffed_alerted_at, "cancel_opens_on": opens_on, "position_cancelled_at": slot.position_cancelled_at,
            "can_cancel": blocked is None, "blocked_code": blocked}


def _order_blocked(order: CarePackageOrder) -> Optional[str]:
    if order.cancelled_at is not None:
        return "order_cancelled"
    if order.status != orders.STATUS_ACTIVE or order.payment_status != orders.PAYMENT_PAID:
        return "order_not_running"
    return None


def view(db: Session, order: CarePackageOrder, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The order's month-1 positions as the "unfilled places" screen reads them, with what cancelling would refund (a SUGGESTION: Oakly
    approves the refund and may approve less). Read-only."""
    from app.services import care_package_cancel  # local: that module imports this one
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    slots = _slots(db, order.id)
    by_position = _by_position(slots)
    live = _live_month1(slots)
    left = _left(db, order)
    before = cancelled_value(db, order) if order.payment_status == orders.PAYMENT_PAID else 0
    order_block = _order_blocked(order)
    open_refund = db.query(Refund.id).filter(Refund.subject_id == order.id, Refund.status.in_(
        ("pending_approval", "approved", "processing", "needs_attention", "needs_review", "failed"))).first() is not None
    positions = []
    for slot in [s for s in slots if s.month_index == 1]:
        state = _position_state(db, order, slot, by_position[(slot.provider_kind, slot.ordinal)], len(live), today)
        if state["can_cancel"] and (order_block or open_refund):
            state["can_cancel"], state["blocked_code"] = False, order_block or "refund_in_progress"
        value = position_value(order, slot.provider_kind, slot.ordinal)
        state["refund_kobo"] = min(position_refund(order, before, value), left) if state["can_cancel"] else None
        positions.append(state)
    whole = care_package_cancel.unfilled_preview(db, order, now) if order.payment_status == orders.PAYMENT_PAID else {
        "can_cancel": False, "blocked_code": "order_not_running"}
    return {"order_id": str(order.id), "ends_on": order.ends_on, "extension_days": int(order.extension_days or 0),
            "sold_ends_on": order.ends_on - timedelta(days=int(order.extension_days or 0)),
            "grace_days": settings.CARE_PACKAGE_STAFFING_GRACE_DAYS, "refund_after_days": settings.CARE_PACKAGE_UNFILLED_REFUND_DAYS,
            "positions": positions, "whole_order": whole}


def whole_order_open(db: Session, order: CarePackageOrder, today: date) -> Optional[str]:
    """None when every live position of the order was never filled and the option is open for each; else the blocking code."""
    slots = _slots(db, order.id)
    by_position = _by_position(slots)
    live = _live_month1(slots)
    if not live:
        return "no_position"
    for slot in live:
        if not never_filled(by_position[(slot.provider_kind, slot.ordinal)]):
            return "slot_filled"
        if today < first_day(db, order, slot) + timedelta(days=settings.CARE_PACKAGE_UNFILLED_REFUND_DAYS):
            return "option_not_open"
    return None


def void_position(db: Session, order: CarePackageOrder, position_slots: Sequence[CarePackageSlot], now: datetime) -> List[tuple]:
    """Cancel every slot of a position nobody ever filled: their children are cancelled (the slots follow to ``void``), a slot without one
    is set ``void``; the month-1 slot records the cancel. Returns carers to tell (none expected: nobody ever held these). Children locked by
    the caller."""
    from app.services import care_package_visits as visits
    from app.services import visit_days
    held: List[tuple] = []
    for slot in position_slots:
        child = db.get(Booking, slot.booking_id) if slot.booking_id else None
        if child is not None and child.status not in CLOSED:
            if visit_days.is_series(child):
                visit_days.cancel_open_days(db, child, now)  # else the missed-day sweep keeps finding its scheduled days
            who = visits._cancel_child(db, child, "package_slot_cancelled", now)
            if who is not None:
                held.append((who, child.id))
        elif slot.status != SLOT_VOID and (child is None or child.status == BookingStatus.CANCELLED):
            slot.status = SLOT_VOID
        if slot.month_index == 1:
            slot.position_cancelled_at = now
    return held


def cancel_position(db: Session, order_id: uuid.UUID, slot_id: uuid.UUID, *, by: str, reason: Optional[str],
                    admin: Optional[AdminUser] = None, patient_id: Optional[uuid.UUID] = None, request: Optional[Request] = None,
                    now: Optional[datetime] = None) -> Dict[str, Any]:
    """Cancel one provider position nobody ever filled, for the rest of the term, and raise its refund REQUEST (Finance approves). Commits.
    Returns ``{"outcome": cancelled | already_cancelled, "refund_id", "suggested_refund_kobo"}``; a repeat changes nothing."""
    from app.services import care_package_visits as visits
    from app.services import refunds
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    probe = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).populate_existing().first()
    if probe is None or (patient_id is not None and probe.patient_id != patient_id):
        db.rollback()
        raise orders.OrderError(404, "order_not_found", "We could not find that order.")
    target = db.query(CarePackageSlot).filter(CarePackageSlot.id == slot_id, CarePackageSlot.order_id == order_id).first()
    if target is None:
        db.rollback()
        raise orders.OrderError(404, "slot_not_found", "We could not find that place in this package.")
    position = (target.provider_kind, target.ordinal)
    db.rollback()
    outbox = Outbox()
    try:
        for _attempt in range(3):  # booking, then order: the order of the accept path; a child the rollover made in between is locked too
            child_ids = _child_ids(db, order_id, position)
            for child_id in sorted(child_ids):
                db.query(Booking.id).filter(Booking.id == child_id).with_for_update().first()
            order = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).with_for_update().populate_existing().first()
            if _child_ids(db, order_id, position) <= child_ids:
                break
            db.rollback()
        else:
            raise orders.OrderError(409, "try_again", "This package changed while we were cancelling the place. Please try again.")
        slots = db.query(CarePackageSlot).filter(CarePackageSlot.order_id == order_id).populate_existing().all()
        mine = sorted([s for s in slots if (s.provider_kind, s.ordinal) == position], key=lambda s: s.month_index)
        first = next((s for s in mine if s.month_index == 1), None)
        if first is None:
            raise orders.OrderError(404, "slot_not_found", "We could not find that place in this package.")
        if first.position_cancelled_at is not None:
            db.rollback()
            return {"outcome": "already_cancelled", "refund_id": None, "suggested_refund_kobo": 0, "pushes": []}
        blocked = _order_blocked(order)
        if blocked is not None:
            raise orders.OrderError(409, blocked, "This package is not running, so a place cannot be cancelled.")
        live = _live_month1(slots)
        state = _position_state(db, order, first, mine, len(live), today)
        messages = {
            "slot_filled": "A carer has taken this place, so it cannot be cancelled this way.",
            "option_not_open": f"You can cancel this place from {state['cancel_opens_on']:%d %b} if it is still unfilled.",
            "last_position": "Every place of this package is unfilled: cancel the whole package instead.",
        }
        if state["blocked_code"] is not None:
            extra = {"opens_on": state["cancel_opens_on"].isoformat()} if state["blocked_code"] == "option_not_open" else {}
            raise orders.OrderError(409, state["blocked_code"], messages[state["blocked_code"]], **extra)
        if refunds._open_refund(db, order.id) is not None:
            raise orders.OrderError(409, "refund_in_progress",
                                    "A refund for this package is being reviewed. You can cancel this place once it is decided.")
        before_value = cancelled_value(db, order)
        value = position_value(order, *position)
        suggested = position_refund(order, before_value, value)
        held = void_position(db, order, mine, now)
        db.flush()
        refund = refunds.open_order_refund(
            db, order, reason_code=REFUND_REASON, origin=REFUND_ORIGIN_SYSTEM if by == "patient" else REFUND_ORIGIN_STAFF,
            suggested_kobo=suggested, requested_by_admin_id=admin.id if (admin is not None and by == "admin") else None,
            note=(f"Package {order.order_code}: {position[0]} {position[1]} never filled, cancelled for the rest of the term. Position "
                  f"value {naira_text(value)} a month x {order.term_months} months, re-priced: suggested {naira_text(suggested)}."))
        apply_extension(db, order, slots, today)  # this position's lost days no longer extend the term
        word = _kind_word(position[0])
        _notice(db, order, outbox, f"{first.id}:cancelled", f"Unfilled {word} place cancelled",
                f"{word.capitalize()} place {position[1]} of your care package is cancelled. We'll review its refund and tell you when it is sent.")
        if admin is not None:
            AuditService(db).record(admin_user_id=admin.id, action="package_order.cancel_unfilled_slot", entity_type="care_package_order",
                                    entity_id=order.id, before={"position": list(position)},
                                    after={"suggested_refund_kobo": refund.suggested_amount_kobo if refund else 0,
                                           "refund_id": str(refund.id) if refund else None},
                                    reason=reason, request=request)
        result = {"outcome": "cancelled", "refund_id": str(refund.id) if refund else None,
                  "suggested_refund_kobo": refund.suggested_amount_kobo if refund else 0, "pushes": held}
        db.commit()
    except Exception:
        db.rollback()
        raise
    for caregiver_id, booking_id in held:
        visits._push_cancelled(db, caregiver_id, booking_id)
    send(db, outbox)
    logger.info("Care package order %s: unfilled %s %s cancelled by %s", order_id, position[0], position[1], by)
    return result
