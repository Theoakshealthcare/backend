"""Care package staffing (slice 4a): a paid order gets the slots of its first month, and each slot one child booking that the
ordinary dispatch offers to caregivers. Design: ``docs/plans/2026-11-30-care-packages.md`` sections 3.3, 4, 7, 8.

* **A slot is a month, a child booking is one recurring booking.** ``create_month_slots`` makes one ``care_package_slots`` row per
  provider position of the plan (carer 1 of 2, ...) and, for each, one ordinary ``bookings`` row built by
  ``recurring_visits.create_recurring_booking`` (one caregiver, many visit days). ``service_type`` is ``caregiver`` for a carer slot
  and ``nurse`` for a nurse slot, ``channel`` is ``app``, and the booking is ``paid`` from the start: the order paid for it.
* **Built from what was SOLD.** The schedule (pattern, minutes of a visit, term days) comes from the order's
  ``plan_snapshot.slot_schedule`` and the pay from ``pay_terms``, never from today's settings or catalogue, so an edit after the sale
  changes nothing about this order. (The hold windows and late-fee terms in the child's ``earnings_terms`` are the booking policy
  as of the day the child is created, like any booking's; only the share, 100 percent of the slot's pay, is fixed by the order.)
* **Idempotent and crash-safe.** Settlement stages the slots inside a SAVEPOINT of its own transaction: a bug here can never roll
  back a payment (the order is still paid and active, and ``staff_paid_orders``, a cron sweep, staffs it a few minutes later). Slots
  are get-or-create under ``(order, month, kind, ordinal)``, so a replayed webhook, the sweep and a retry never make a second set.
* **Pay.** The slot stores ``provider_pay_kobo`` (the order's snapshot); the child's ``service_fee_kobo`` is that share with
  ``earnings_terms.visit_share_percent = 100`` and ``platform_fee_kobo = 0`` (design 3.3 and 8), so the existing earnings code, when
  the child completes, credits exactly the share. This module adds no crediting code of its own.
* **One provider never holds two slots of the same order in the same month.** ``excluded_caregivers`` takes them out of every
  offer wave, ``holds_another_slot`` refuses an accept or an admin assignment (under the order row lock, so two simultaneous accepts
  cannot both win), and a partial unique index is the backstop.
* **The slot follows the child**, never the other way round: ``care_package_slot.sync_from_booking`` (see its module) copies the
  child's state on every flush.

The caller commits. Dispatch of the children is started AFTER the commit (``start_dispatch_of``); a failed first wave is retried by
``dispatch_tick`` because the children are already marked ``dispatching``.
"""

import logging
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import exists
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.booking import Booking, BookingNotification, BookingStatus
from app.db.models.care_package import CarePackageTask
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_slot import (
    NEEDS_STAFF, SLOT_DONE, SLOT_FILLED, SLOT_VOID, CarePackageSlot,
)
from app.db.models.caregiver import Caregiver, CaregiverSkill
from app.db.models.dropout import CaregiverDropout
from app.db.models.user import User
from app.services import booking_policy, care_package_visits, care_packages, dispatch, visit_days
from app.services import care_package_orders as orders
from app.services.recurring_visits import create_recurring_booking

logger = logging.getLogger(__name__)

SERVICE_TYPE = {"carer": "caregiver", "nurse": "nurse"}  # the platform service type that matches each provider kind
KIND_WORD = {"carer": "carer", "nurse": "nurse"}


class StaffingError(Exception):
    """The order cannot be staffed (a snapshot that does not hold what staffing needs); the message says why."""


# --- what the order was sold with ---------------------------------------------------------------------------------------------------
def _slot_units(order: CarePackageOrder) -> List[Dict[str, Any]]:
    """The provider positions of ONE month, with each one's pay: the ``slot`` units of the order's ``pay_terms`` snapshot."""
    units = [u for u in (order.pay_terms or {}).get("monthly", {}).get("units", []) if u.get("unit") == "slot"]
    if not units:
        raise StaffingError(f"order {order.order_code} has no provider slot in its pay terms")
    return units


def _schedule_of(order: CarePackageOrder, kind: str) -> Tuple[str, int, int]:
    """``(pattern, minutes of one visit, term in calendar days)`` the slot was sold with. Orders always carry
    ``plan_snapshot.slot_schedule``; the fallback (today's settings applied to the sold ``provider_slots``) only guards an order made
    before that snapshot existed."""
    snapshot = order.plan_snapshot or {}
    schedule = snapshot.get("slot_schedule")
    if schedule:
        entry = next((s for s in schedule["slots"] if s["kind"] == kind), None)
        if entry is None:
            raise StaffingError(f"order {order.order_code} has no {kind} schedule in its plan snapshot")
        return schedule["pattern"], int(entry["visit_minutes"]), int(entry["term_days"])
    entry = next((s for s in snapshot.get("provider_slots", []) if s["kind"] == kind), None)
    if entry is None:
        raise StaffingError(f"order {order.order_code} has no {kind} slot in its plan snapshot")
    return settings.CARE_PACKAGE_SLOT_PATTERN, care_packages.slot_minutes(entry), care_packages.slot_term_days(entry)


def _assistance(db: Session, order: CarePackageOrder, kind: str) -> str:
    """The tasks this provider will do, as labels: the selected tasks of the provider's own category (the care a nurse alone is booked
    for is all of them, and so is a selection with none of this category). Free text, like any booking's ``assistance_type``."""
    rows = {t.code: t for t in db.query(CarePackageTask).filter(CarePackageTask.code.in_(order.task_codes or []))}
    chosen = [rows[c] for c in order.task_codes if c in rows]
    mine = [t for t in chosen if t.category == kind]
    labels = [t.label for t in (mine or chosen)]
    return ", ".join(labels) if labels else "Care package visits"


def first_start(order: CarePackageOrder, now: datetime) -> date:
    """When month 1's visits begin: the order's ``starts_on``, but never earlier than tomorrow (Lagos). An order paid late in its
    payment window can find ``starts_on`` already past; the term then starts the next day and ``ends_on`` is left as sold."""
    return max(order.starts_on, orders.home_today(now) + timedelta(days=1))


# --- creating a month ---------------------------------------------------------------------------------------------------------------
@dataclass
class MonthMade:
    """What creating one month produced: every child created now, those that still need dispatch (the rest were pre-assigned to the
    caregiver who held the position last month), and the notices owed to those caregivers after the commit."""
    created: List[Booking] = field(default_factory=list)
    to_dispatch: List[Booking] = field(default_factory=list)
    notices: List[Dict[str, Any]] = field(default_factory=list)


def _previous_position(db: Session, order: CarePackageOrder, month_index: int) -> Optional[Tuple[uuid.UUID, int]]:
    """``(order id, month)`` of the month before this one: last month of the same order, or, for month 1 of a RENEWAL, the last month of the
    order it renews (so the same carers are offered the next term first). None for month 1 of an ordinary order."""
    if month_index > 1:
        return order.id, month_index - 1
    if order.renews_order_id is not None:
        old = db.get(CarePackageOrder, order.renews_order_id)
        # A carer is committed to the new term without being asked, so only where the care is the SAME place: a renewal at another address
        # (the patient may change it at checkout) goes to ordinary dispatch, where the carer chooses.
        if old is not None and _same_place(old, order):
            return order.renews_order_id, int(old.term_months)
    return None


SAME_PLACE_DEGREES = 0.002  # about 200 metres


def _same_place(old: CarePackageOrder, new: CarePackageOrder) -> bool:
    """The renewal's care address is the old order's: same city and state, coordinates within about 200 metres."""
    if None in (old.patient_latitude, old.patient_longitude, new.patient_latitude, new.patient_longitude):
        return False
    return ((old.patient_city or "").strip().lower() == (new.patient_city or "").strip().lower()
            and (old.patient_state or "").strip().lower() == (new.patient_state or "").strip().lower()
            and abs(old.patient_latitude - new.patient_latitude) <= SAME_PLACE_DEGREES
            and abs(old.patient_longitude - new.patient_longitude) <= SAME_PLACE_DEGREES)


def continuing_caregiver(db: Session, order: CarePackageOrder, month_index: int, kind: str, ordinal: int) -> Optional[uuid.UUID]:
    """Who keeps this position from last month, or None for ordinary dispatch (design 7 step 5): the caregiver who holds the SAME position
    (kind and ordinal) in the previous month (filled, or done), when they are still approved, their account is open, they still hold the
    skill, and they hold no other position of this order in this month. Takes the caregiver FOR SHARE (like a caregiver's accept) so a
    suspension in flight finishes first. For month 1 of a renewal "the previous month" is the last month of the order it renews."""
    where = _previous_position(db, order, month_index)
    if where is None:
        return None
    previous = db.query(CarePackageSlot).filter(
        CarePackageSlot.order_id == where[0], CarePackageSlot.month_index == where[1], CarePackageSlot.provider_kind == kind,
        CarePackageSlot.ordinal == ordinal, CarePackageSlot.status.in_((SLOT_FILLED, SLOT_DONE)),
        CarePackageSlot.caregiver_id.isnot(None)).first()
    if previous is None:
        return None
    if previous.booking_id is not None and db.query(CaregiverDropout.id).filter(
            CaregiverDropout.booking_id == previous.booking_id, CaregiverDropout.caregiver_id == previous.caregiver_id).first() is not None:
        return None  # they walked out of last month (a series nobody took over closes under the last person who worked it)
    cg = (db.query(Caregiver).filter(Caregiver.id == previous.caregiver_id).with_for_update(read=True).populate_existing().first())
    if cg is None or cg.profile_status != "approved":
        return None
    if not db.query(User.is_active).filter(User.id == cg.user_id).scalar():
        return None
    if db.query(CaregiverSkill.id).filter(CaregiverSkill.caregiver_id == cg.id, CaregiverSkill.service_type == SERVICE_TYPE[kind]).first() is None:
        return None
    holds_other = db.query(CarePackageSlot.id).filter(
        CarePackageSlot.order_id == order.id, CarePackageSlot.month_index == month_index, CarePackageSlot.caregiver_id == cg.id,
        CarePackageSlot.status == SLOT_FILLED).first()
    return None if holds_other is not None else cg.id


def _assign_continuing(db: Session, child: Booking, caregiver_id: uuid.UUID, order: CarePackageOrder, slot: CarePackageSlot,
                       now: datetime) -> Dict[str, Any]:
    """What a caregiver's own accept does, for a child that continues last month's position: the caregiver, status, dispatch state and a
    fresh visit code, the booker told who is coming (and the new code). The caregiver gets one notice row (non-null response keeps it out of
    the new-requests list) and, after the commit, a push."""
    from app.core.security import encrypt
    from app.services import dropout
    from app.services.notification_service import NotificationService
    child.caregiver_id = caregiver_id
    child.status = BookingStatus.ACCEPTED
    child.dispatch_state = dispatch.MATCHED
    dropout.clear_on_assignment(child)
    child.visit_code_enc = encrypt(f"{secrets.randbelow(10_000):04d}")
    child.visit_code_failed_attempts = 0
    child.visit_code_locked_until = None
    visit_days.on_assigned(db, child)  # the first day adopts the code; the mirror is set
    NotificationService(db).caregiver_accepted(child)
    start = date.fromisoformat((child.recurrence or {}).get("start_date", order.starts_on.isoformat()))
    message = (f"Care package {order.order_code}: you continue as {KIND_WORD[slot.provider_kind]} for month {slot.month_index} of "
               f"{order.term_months}, visits from {start:%a %d %b}. You can still leave through the usual cancel.")
    db.add(BookingNotification(booking_id=child.id, caregiver_id=caregiver_id, title="Your care package continues", message=message,
                               notification_type="new_booking", response="continued", response_at=now))
    return {"caregiver_id": caregiver_id, "booking_id": child.id, "title": "Your care package continues",
            "body": f"Month {slot.month_index} of {order.term_months} starts {start:%a %d %b}"}


def push_continuations(db: Session, notices: Sequence[Dict[str, Any]]) -> None:
    """After the commit: tell each caregiver who continues. Best effort: the in-app notice row already exists."""
    from app.services import push as push_service
    for n in notices:
        try:
            user_id = db.query(Caregiver.user_id).filter(Caregiver.id == n["caregiver_id"]).scalar()
            if user_id is not None:
                push_service.get_push_service().send_to_users(
                    db, [user_id], title=n["title"], body=n["body"], data={"type": "job_assigned", "booking_id": str(n["booking_id"])})
        except Exception:
            db.rollback()
            logger.warning("push: continuation notice for booking %s failed", n.get("booking_id"), exc_info=True)


def create_month(db: Session, order: CarePackageOrder, month_index: int, now: datetime, start_date: Optional[date] = None, *,
                 term_days_cap: Optional[int] = None, continue_previous: bool = False) -> MonthMade:
    """Create the slots of one month that do not exist yet, each with its child booking. Flushes; never commits or dispatches.
    The sold term in days is always capped to what is left of the month's window from the first visit day (so two months' visits never overlap); ``term_days_cap`` can only shorten it further;
    ``continue_previous`` pre-assigns each position to last month's holder when ``continuing_caregiver`` allows it (the child is born
    ``accepted``); everyone else is left ``dispatching`` and listed in ``to_dispatch``."""
    existing = {(s.provider_kind, s.ordinal) for s in db.query(CarePackageSlot).filter(
        CarePackageSlot.order_id == order.id, CarePackageSlot.month_index == month_index)}
    from app.services import care_package_unfilled as unfilled  # local: that module imports this one
    existing |= unfilled.cancelled_positions(db, order.id)  # a position the patient cancelled because nobody ever filled it: never again
    makeup = unfilled.makeup_plan(db, order) if month_index == order.term_months else {}
    start = start_date or first_start(order, now)
    terms = {**booking_policy.earnings_snapshot(booking_policy.current(db)), "visit_share_percent": 100}  # the credit IS the share
    made = MonthMade()
    for unit in _slot_units(order):
        kind, ordinal, pay = unit["kind"], int(unit["ordinal"]), int(unit["provider_pay_kobo"])
        if (kind, ordinal) in existing:
            continue
        pattern, minutes, term_days = _schedule_of(order, kind)
        # the visits never run past the month's own window (its last Lagos day, ``ends_on`` for the last month), from the day they ACTUALLY
        # start (a month created late, or an order paid late, starts tomorrow): two months' visits never overlap for one caregiver
        _, window_end = care_package_visits.month_window(order, month_index)
        # the last month's window includes any extension (a slot nobody filled): only make-up care may use those extra days, so the sold
        # visits are capped by the end as SOLD and the extension goes to the positions that lost days, below
        sold_end = window_end - timedelta(days=int(order.extension_days or 0)) if month_index == order.term_months else window_end
        term_days = min(term_days, max(1, (sold_end - start).days + 1))
        if term_days_cap is not None:
            term_days = min(term_days, term_days_cap)
        extra_days, extra_pay = 0, 0
        if (kind, ordinal) in makeup:  # the last month of a position that lost days in month 1 carries them as make-up care
            sold_days = term_days
            term_days = min(term_days + makeup[(kind, ordinal)], max(1, (window_end - start).days + 1))
            extra_days = term_days - sold_days
            extra_pay = unfilled.makeup_pay(order, pay, extra_days, _schedule_of(order, kind)[2])
            pay_now = pay + extra_pay
        else:
            pay_now = pay
        recipe = care_packages.slot_recurrence({"visit_minutes": minutes, "visit_days": term_days}, start,
                                               settings.CARE_PACKAGE_SLOT_START_LOCAL, pattern=pattern)
        slot = CarePackageSlot(order_id=order.id, month_index=month_index, provider_kind=kind, ordinal=ordinal,
                               provider_pay_kobo=pay, visit_minutes=minutes,
                               visit_days=visit_days.normalise(recipe)["visit_days"], makeup_days=extra_days, makeup_pay_kobo=extra_pay)
        db.add(slot)
        db.flush()  # the slot row exists before the booking that points at it
        child = create_recurring_booking(
            db, patient_id=order.patient_id, service_type=SERVICE_TYPE[kind], assistance_type=_assistance(db, order, kind),
            recurrence=recipe, patient_address=order.patient_address, patient_latitude=order.patient_latitude,
            patient_longitude=order.patient_longitude, patient_city=order.patient_city, patient_state=order.patient_state,
            booking_for=order.booking_for, total_amount_kobo=pay_now, service_fee_kobo=pay_now, platform_fee_kobo=0, paid=True,
            channel="app", earnings_terms=dict(terms))
        child.package_slot_id = slot.id
        slot.booking_id = child.id
        keeper = continuing_caregiver(db, order, month_index, kind, ordinal) if continue_previous else None
        if keeper is not None:
            made.notices.append(_assign_continuing(db, child, keeper, order, slot, now))
        else:
            child.dispatch_state = dispatch.DISPATCHING  # the tick retries a first wave that fails
            child.dispatch_started_at = now
            made.to_dispatch.append(child)
        db.flush()  # the before_flush hook copies the child's state onto the slot
        made.created.append(child)
    return made


def create_month_slots(db: Session, order: CarePackageOrder, month_index: int, now: Optional[datetime] = None,
                       start_date: Optional[date] = None) -> MonthMade:
    """Month 1's creation (settlement, the sweep): ``create_month`` with its ``MonthMade`` (``created`` is empty on a repeat). The first
    month of a RENEWAL continues last term's carers (``continuing_caregiver``); an ordinary order's first month never does."""
    return create_month(db, order, month_index, now, start_date, continue_previous=order.renews_order_id is not None and month_index == 1)


def stage_first_month(db: Session, order: CarePackageOrder, now: datetime) -> MonthMade:
    """Settlement's call, inside its transaction and a SAVEPOINT: the first month's slots and children. A failure rolls back to the
    savepoint, is logged, and leaves the order paid and active for ``staff_paid_orders`` to retry; it never reaches the payment. The
    caller sends ``to_dispatch`` and the ``notices`` after its commit."""
    try:
        with db.begin_nested():
            return create_month_slots(db, order, 1, now)
    except Exception:
        logger.exception("Care package order %s is paid but its first month could not be staffed yet; the sweep will retry",
                         order.order_code)
        return MonthMade()


def start_dispatch_of(db: Session, booking_ids: Sequence[uuid.UUID]) -> None:
    """Send wave 1 for freshly created children, after the commit. Best effort: ``dispatch_tick`` finds any child whose first wave
    failed, because each is already ``dispatching``."""
    for booking_id in booking_ids:
        try:
            dispatch.start_dispatch(db, booking_id)
        except Exception:
            db.rollback()
            logger.exception("Care package child booking %s: first dispatch wave failed; dispatch_tick will retry", booking_id)


def staff_paid_orders(db: Session, now: Optional[datetime] = None) -> int:
    """Cron sweep: staff the active, paid orders that have no month-1 slot yet (settlement's staffing failed, or the process died
    between the payment's commit and the staffing). Each order is locked (SKIP LOCKED) and re-checked, so it cannot race a settlement
    or another worker. Returns how many orders were staffed. Running twice is a no-op."""
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    candidates = [row.id for row in db.query(CarePackageOrder.id).filter(
        CarePackageOrder.status == orders.STATUS_ACTIVE, CarePackageOrder.payment_status == orders.PAYMENT_PAID,
        CarePackageOrder.ends_on >= today,
        ~exists().where(CarePackageSlot.order_id == CarePackageOrder.id))]
    db.rollback()
    staffed = 0
    for order_id in candidates:
        try:
            order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id, CarePackageOrder.status == orders.STATUS_ACTIVE)
                     .with_for_update(skip_locked=True).populate_existing().first())
            if order is None:
                db.rollback()
                continue
            made = create_month_slots(db, order, 1, now)
            ids, notices = [b.id for b in made.to_dispatch], made.notices
            db.commit()
            staffed += 1 if made.created else 0
        except Exception:
            db.rollback()
            logger.exception("staff_paid_orders failed for order %s", order_id)
            continue
        start_dispatch_of(db, ids)
        push_continuations(db, notices)
    return staffed


# --- one provider, one slot --------------------------------------------------------------------------------------------------------
def _slot_of(db: Session, booking: Booking) -> Optional[CarePackageSlot]:
    return db.get(CarePackageSlot, booking.package_slot_id) if booking.package_slot_id is not None else None


def excluded_caregivers(db: Session, booking: Booking) -> Set[uuid.UUID]:
    """Caregivers who already HOLD (a `filled` slot) another slot of this child's order in the same month: never offered this slot.
    A slot that is `done` no longer holds anyone, matching the database index. Empty for any booking that is not a package child."""
    slot = _slot_of(db, booking)
    if slot is None:
        return set()
    return {row[0] for row in db.query(CarePackageSlot.caregiver_id).filter(
        CarePackageSlot.order_id == slot.order_id, CarePackageSlot.month_index == slot.month_index,
        CarePackageSlot.id != slot.id, CarePackageSlot.caregiver_id.isnot(None), CarePackageSlot.status == SLOT_FILLED)}


def is_held_slot_sibling(db: Session, booking: Booking, caregiver_id: uuid.UUID) -> bool:
    """Read-only CG-N rule for the caregiver's offer lists (Home, Bookings > New Request, Notifications): True when ``booking`` is a slot
    of a care package month in which ``caregiver_id`` already holds another slot. Accept refuses such an offer (``holds_another_slot``,
    ``package_slot_already_held``), so it must not be shown as one she can take. No lock (a list, not an accept); no query for a
    booking that is not a slot child."""
    return booking.package_slot_id is not None and caregiver_id in excluded_caregivers(db, booking)


def holds_another_slot(db: Session, booking: Booking, caregiver_id: uuid.UUID) -> bool:
    """True when ``caregiver_id`` already holds another slot of this child's order in the same month. Takes the order row lock first
    (the caller holds the booking lock, and every package accept takes the two in this order), so two accepts of two slots of one
    order by one caregiver serialise: the second one sees the first and is refused. False for a booking that is not a package child."""
    slot = _slot_of(db, booking)
    if slot is None:
        return False
    db.query(CarePackageOrder.id).filter(CarePackageOrder.id == slot.order_id).with_for_update().first()
    return caregiver_id in excluded_caregivers(db, booking)


def lacks_skill(db: Session, booking: Booking, caregiver_id: uuid.UUID) -> bool:
    """True for a package child when the caregiver does not hold the skill its service type needs (carer slot: ``caregiver``,
    nurse slot: ``nurse``). Matching already offers a slot only to caregivers with the skill; this is the rule for an admin who picks
    the person. False for a booking that is not a package child (an ordinary booking's assignment rules are unchanged)."""
    if not booking.is_package_child:  # a slot's child or a specialist visit's child: both are staffed by skill
        return False
    return db.query(CaregiverSkill.id).filter(CaregiverSkill.caregiver_id == caregiver_id,
                                              CaregiverSkill.service_type == booking.service_type).first() is None


def package_labels(db: Session, bookings: Sequence[Booking]) -> Dict[uuid.UUID, Dict[str, Any]]:
    """For the bookings that are package children, which order and slot they are: ``{booking_id: label}`` (one query for the page).
    Bookings that are not children are absent."""
    from app.services import care_package_visits  # local: that module imports this one's neighbours
    visit_labels = care_package_visits.labels(db, bookings)
    by_slot = {b.package_slot_id: b.id for b in bookings if b.package_slot_id is not None}
    if not by_slot:
        return visit_labels
    rows = (db.query(CarePackageSlot, CarePackageOrder.order_code, CarePackageOrder.term_months)
            .join(CarePackageOrder, CarePackageOrder.id == CarePackageSlot.order_id)
            .filter(CarePackageSlot.id.in_(by_slot)).all())
    slot_labels = {by_slot[s.id]: {"order_id": s.order_id, "order_code": code, "slot_id": s.id, "month_index": s.month_index,
                                   "months_total": months, "provider_kind": s.provider_kind, "ordinal": s.ordinal,
                                   "slot_status": s.status,
                                   "label": f"{code}: {s.provider_kind.capitalize()} {s.ordinal}, month {s.month_index} of {months}"}
                   for s, code, months in rows}
    return {**visit_labels, **slot_labels}


def staffed_months(slots: Sequence[CarePackageSlot]) -> List[int]:
    """The months in which a caregiver has EVER taken a position (a slot that is filled or done, or that was filled before it went
    ``replacing`` or ``void``: ``filled_at`` is kept): money for these is not given back without Finance looking at the order
    (design section 11: a consumed month is not refunded pro rata). Judged on the history, not the current status, so a drop-out or
    a cancel never makes a worked month disappear at the moment a refund is decided."""
    return sorted({s.month_index for s in slots if s.filled_at is not None or s.status == SLOT_DONE})


# --- what a caregiver is told -------------------------------------------------------------------------------------------------------
def _slots_needed(order: CarePackageOrder, kind: str) -> int:
    """How many providers of ``kind`` the plan needs in a month (the order's sold ``provider_slots``)."""
    return sum(int(s["count"]) for s in (order.plan_snapshot or {}).get("provider_slots", []) if s["kind"] == kind)


def _slot_label(slot: CarePackageSlot, order: CarePackageOrder) -> str:
    """The words that name a slot to a caregiver: "Carer slot, month 1 of 6 (2 carers needed)". The one source of both the offer text
    (``offer_label``) and the structured ``package.slot_label`` (``package_marker``), so the two can never drift."""
    count, word = _slots_needed(order, slot.provider_kind), KIND_WORD[slot.provider_kind]
    return f"{word.capitalize()} slot, month {slot.month_index} of {order.term_months} ({count} {word}{'' if count == 1 else 's'} needed)"


def _term_label(months: int) -> str:
    return f"{months} month{'' if months == 1 else 's'}"


def offer_label(db: Session, booking: Booking) -> Optional[str]:
    """How a package offer reads to a caregiver ("Care package: Carer slot, month 1 of 6 (2 carers needed), 4-hour visits from Mon 08
    Dec"), or None for a booking that is not a package child. Names the whole term: accepting is a commitment to it."""
    if booking.package_visit_id is not None:
        from app.services import care_package_visits  # local: it imports the dispatch module
        return care_package_visits.offer_label(db, booking)
    slot = _slot_of(db, booking)
    if slot is None:
        return None
    order = db.get(CarePackageOrder, slot.order_id)
    hours = slot.visit_minutes / 60
    length = f"{hours:g}-hour" if hours >= 1 else f"{slot.visit_minutes}-minute"
    start = date.fromisoformat((booking.recurrence or {}).get("start_date", order.starts_on.isoformat()))
    return f"Care package: {_slot_label(slot, order)}, {length} visits from {start:%a %d %b}"


def package_marker(db: Session, booking: Booking) -> Optional[Dict[str, Any]]:
    """The structured marker the caregiver app badges a package slot with, on every booking payload it reads (``package``): ``None``
    for an ordinary booking (no query is made for it), else ``kind``, ``slot_label``, ``month_index``, ``term_months``, ``term_label``
    and ``slots_needed``. Deliberately no money, no order id or code, no caregiver and no patient: it is shown to a caregiver who has
    not accepted yet, and to the patient on their own view. One query for a package child."""
    if booking.package_slot_id is None:
        return None
    row = (db.query(CarePackageSlot, CarePackageOrder).join(CarePackageOrder, CarePackageOrder.id == CarePackageSlot.order_id)
           .filter(CarePackageSlot.id == booking.package_slot_id).first())
    if row is None:
        return None
    slot, order = row
    return {"kind": slot.provider_kind, "slot_label": _slot_label(slot, order), "month_index": slot.month_index,
            "term_months": order.term_months, "term_label": _term_label(order.term_months),
            "slots_needed": _slots_needed(order, slot.provider_kind)}


# --- reads --------------------------------------------------------------------------------------------------------------------------
def slots_of(db: Session, order_id: uuid.UUID) -> List[CarePackageSlot]:
    return (db.query(CarePackageSlot).filter(CarePackageSlot.order_id == order_id)
            .order_by(CarePackageSlot.month_index, CarePackageSlot.provider_kind, CarePackageSlot.ordinal).all())


def staffing_state(slots: Sequence[CarePackageSlot]) -> str:
    """Derived, never stored (design section 4): ``full`` when every slot of the CURRENT month (the first month that is not wholly
    done or void) is filled or done, ``partial`` when some are, otherwise ``unstaffed``."""
    live = [s for s in slots if s.status != SLOT_VOID]
    if not live:
        return "unstaffed"
    open_months = sorted({s.month_index for s in live if s.status != SLOT_DONE})
    month = open_months[0] if open_months else max(s.month_index for s in live)
    current = [s for s in live if s.month_index == month]
    held = [s for s in current if s.status in (SLOT_FILLED, SLOT_DONE)]
    return "full" if len(held) == len(current) else ("partial" if held else "unstaffed")


def patient_care_team(db: Session, order: CarePackageOrder) -> Dict[str, Any]:
    """What the patient sees of the staffing of a PAID order: the derived state and one entry per slot. The caregiver is shown by
    name only (the patient reaches chat, the visit code and tracking through ``booking_id``, as for any booking)."""
    if order.payment_status != orders.PAYMENT_PAID:
        return {"staffing": None, "care_team": []}
    slots = slots_of(db, order.id)
    names = {c.id: c.full_name for c in db.query(Caregiver.id, Caregiver.full_name).filter(
        Caregiver.id.in_([s.caregiver_id for s in slots if s.caregiver_id]))} if slots else {}
    return {"staffing": staffing_state(slots),
            "care_team": [{"month_index": s.month_index, "provider_kind": s.provider_kind, "ordinal": s.ordinal, "status": s.status,
                           "caregiver_name": names.get(s.caregiver_id), "booking_id": str(s.booking_id) if s.booking_id else None}
                          for s in slots]}


def admin_slots(db: Session, order_id: uuid.UUID, pii: bool = False) -> List[Dict[str, Any]]:
    """Every slot of an order for the admin: unfilled ones first (the people who must act), then by month. The caregiver's name is
    shortened ("Ada O.") unless ``pii``, like the caregiver on an admin booking."""
    from app.services.admin_bookings import mask_name  # local: admin_bookings imports this module
    from app.services.admin_manual_offers import pending_manual_offers
    slots = slots_of(db, order_id)
    offers = pending_manual_offers(db, [s.booking_id for s in slots if s.booking_id], pii) if slots else {}
    bookings = {b.id: b for b in db.query(Booking).filter(Booking.id.in_([s.booking_id for s in slots if s.booking_id]))} if slots else {}
    names = {c.id: c.full_name for c in db.query(Caregiver.id, Caregiver.full_name).filter(
        Caregiver.id.in_([s.caregiver_id for s in slots if s.caregiver_id]))} if slots else {}
    rows = []
    for s in slots:
        b = bookings.get(s.booking_id)
        rows.append({"id": str(s.id), "month_index": s.month_index, "provider_kind": s.provider_kind, "ordinal": s.ordinal,
                     "status": s.status, "provider_pay_kobo": s.provider_pay_kobo, "visit_minutes": s.visit_minutes,
                     "visit_days": s.visit_days, "filled_at": s.filled_at, "first_filled_at": s.first_filled_at,
                     "unstaffed_days": int(s.unstaffed_days or 0), "unstaffed_alerted_at": s.unstaffed_alerted_at,
                     "makeup_days": int(s.makeup_days or 0), "makeup_pay_kobo": int(s.makeup_pay_kobo or 0),
                     "position_cancelled_at": s.position_cancelled_at,
                     "booking_id": str(s.booking_id) if s.booking_id else None,
                     "booking_code": b.booking_code if b else None, "dispatch_state": b.dispatch_state if b else None,
                     "caregiver_id": str(s.caregiver_id) if s.caregiver_id else None,
                     "caregiver_name": (names.get(s.caregiver_id) if pii or s.caregiver_id not in names else mask_name(names[s.caregiver_id])),
                     "pending_offer": offers.get(s.booking_id)})
    rows.sort(key=lambda r: (r["status"] not in NEEDS_STAFF, r["month_index"], r["provider_kind"], r["ordinal"]))
    return rows
