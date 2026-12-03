"""A patient moves ONE visit day of a recurring booking (a series). Owner decision 2026-12-01: one day at a time, the same free
rules as a single booking; moving the whole series stays refused (``booking_reschedule``) and an admin does that by hand.

The single reschedule (``booking_reschedule``) releases the caregiver and offers the booking again. A series must not: the
caregiver holds the whole series, one day moving does not end that, and the recurring-visits work keeps dispatch out of it. So:

* **The caregiver stays.** No release, no new wave, no stale offers to close. They are told (a notice row and a push). Their
  earnings are untouched: the series earns once at close, and a day that is moved is not a missed day.
* **Who / when** (all re-checked under the booking row lock): the booker only; the booking is paid, not cancelled or completed
  and has a caregiver (a series still being staffed is refused: ``series_not_staffed``); the day is ``scheduled`` and starts
  MORE than ``reschedule_free_hours`` from now (exactly that is refused); fewer than ``reschedule_max_free`` moves of THIS day
  were made (each day behaves like a single booking). Same admin settings as a single booking.
* **The new time**: different, MORE than the free window from now, at most ``reschedule_max_days_ahead`` days from now; the
  local START date lies inside the series' term (``recurrence.start_date`` to ``end_date``: the family paid for that span); no other
  visit of the series is on that date or overlaps it; the assigned caregiver has no other accepted visit overlapping it (their
  single bookings and the open days of their other series; the system has no availability calendar, so a clash with their own
  visits is all there is to check). That last check runs only when the person confirms, never in the terms preview (a free
  preview would be a calendar-scanning oracle), and its answer never says what the other visit is. The visit keeps its length.
* **Order**: ``day_index`` is the order of the days, and the booking mirrors the lowest open one. After a move the OPEN days are
  renumbered in date order among their own index slots (done days keep theirs), and the mirror is re-pointed. While a visit is
  under way a move that would change which day is current is refused (``visit_under_way``).
* **Price**: a series is priced when it is ordered (a package), not by the per-visit price engine, and the order owns the money.
  Moving a day never changes it: the answer carries the same ``price`` object as a single reschedule with a difference of 0.
* **Idempotent**: the same ``request_id`` replays the stored result while the day is still where that move put it (after a later
  move of the same day the id is ``request_id_reused``); a repeat of the same target time for a day that was
  already moved there replays too. ``booking_reschedules`` has no day column (no migration), so a move's audit row is the
  booking's reschedule row (old and new start of the day); a day's own history is the chain of rows that led to its current time.
* **Locks**: the booking row first, nothing else. Pushes go out after the commit.
"""

import logging
import uuid
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.booking import Booking, BookingNotification, BookingReschedule, BookingStatus, PaymentStatus
from app.db.models.caregiver import Caregiver
from app.db.models.user import User
from app.db.models.visit_day import (
    DAY_CANCELLED, DAY_COMPLETED, DAY_IN_PROGRESS, DAY_MISSED, DAY_SCHEDULED, OPEN_DAY_STATUSES, BookingVisitDay,
)
from app.services import booking_policy, visit_days
from app.services import push as push_service
from app.services.booking_reschedule import (
    HANDLING_NONE, REQUEST_ID_MAX, Quote, _hours_words, _plain, naive_utc,
)
from app.services.patient_booking_cancel import PatientCancelError, is_booker

logger = logging.getLogger(__name__)

PUSH_TYPE = "booking_visit_day_rescheduled"
_INDEX_PARK = 10_000  # open days are parked above any real index while they are renumbered (the unique key is not deferrable)

_DAY_NOT_MOVABLE = {
    DAY_IN_PROGRESS: "This visit has already started, so it cannot be rescheduled.",
    DAY_COMPLETED: "This visit is already completed, so it cannot be rescheduled.",
    DAY_MISSED: "This visit day has passed, so it cannot be rescheduled. Please contact support.",
    DAY_CANCELLED: "This visit day is cancelled, so it cannot be rescheduled.",
}


def _error(status_code: int, code: str, message: str, **extra: Any) -> PatientCancelError:
    return PatientCancelError(status_code, code, message, **extra)


# --- loading ---------------------------------------------------------------------------------------------------------------
def _load_booking(db: Session, user: User, booking_id: uuid.UUID, *, lock: bool = False) -> Booking:
    query = db.query(Booking).filter(Booking.id == booking_id)
    if lock:
        query = query.with_for_update()
    booking = query.populate_existing().first()
    if booking is None:
        raise _error(404, "booking_not_found", "We could not find that booking.")
    if not is_booker(db, booking, user):
        raise _error(403, "not_your_booking", "Only the person who made this booking can reschedule it.")
    if booking.recurrence is None:
        raise _error(409, "not_a_series", "This booking is a single visit. Reschedule the whole booking instead.")
    return booking


def _load_day(db: Session, booking: Booking, day_id: uuid.UUID) -> Tuple[BookingVisitDay, List[BookingVisitDay]]:
    days = visit_days.days_of(db, booking)
    day = next((d for d in days if d.id == day_id), None)
    if day is None:
        raise _error(404, "visit_day_not_found", "We could not find that visit day on this booking.")
    return day, days


# --- a day's own reschedule history ----------------------------------------------------------------------------------------
def _history_rows(db: Session, booking: Booking) -> List[BookingReschedule]:
    return (db.query(BookingReschedule).filter(BookingReschedule.booking_id == booking.id)
            .order_by(BookingReschedule.created_at.desc(), BookingReschedule.id).all())


def day_chain(rows: Sequence[BookingReschedule], day: BookingVisitDay) -> List[BookingReschedule]:
    """The reschedule rows that led this day to its current start, newest first. ``booking_reschedules`` has no day column:
    every row of a series is one day's move, and a day's moves chain (each row's ``old`` is the previous row's ``new``). Walk
    back from the day's current start, never past the time a row was written and never reusing a row, so two days that took
    over each other's vacated time are not mixed up (a day cannot be at a time another day holds: one visit per date)."""
    chain: List[BookingReschedule] = []
    cursor, before = day.starts_at, None
    seen = set()
    while True:
        candidates = [r for r in rows if r.id not in seen and r.new_scheduled_date == cursor
                      and (before is None or r.created_at <= before)]
        if not candidates:
            return chain
        row = max(candidates, key=lambda r: r.created_at)
        chain.append(row)
        seen.add(row.id)
        cursor, before = row.old_scheduled_date, row.created_at


# --- the rules --------------------------------------------------------------------------------------------------------------
def _booking_problem(booking: Booking) -> Optional[Tuple[int, str, str]]:
    if booking.status == BookingStatus.CANCELLED:
        return 409, "booking_already_cancelled", "This booking is cancelled, so it cannot be rescheduled."
    if booking.status in (BookingStatus.COMPLETED, BookingStatus.DECLINED):
        return 409, "booking_not_reschedulable", "This booking can no longer be rescheduled."
    if booking.payment_status in (PaymentStatus.PENDING, PaymentStatus.FAILED):
        return 409, "booking_unpaid", "Pay for this booking first, or make a new booking."
    if booking.payment_status != PaymentStatus.PAID:
        return 409, "booking_not_reschedulable", "This booking can no longer be rescheduled."
    if booking.caregiver_id is None:
        return (409, "series_not_staffed",
                "A caregiver has not been confirmed for this booking yet. You can move a visit day once someone is on it.")
    return None


def _day_problem(booking: Booking, day: BookingVisitDay, used: int, policy: booking_policy.PolicyValues,
                 now: datetime) -> Optional[Tuple[int, str, str]]:
    """Why THIS day cannot be rescheduled right now, as ``(http status, code, message)``, or None."""
    problem = _booking_problem(booking)
    if problem is not None:
        return problem
    if day.status != DAY_SCHEDULED:
        return 409, "visit_day_not_reschedulable", _DAY_NOT_MOVABLE.get(day.status, "This visit day cannot be rescheduled.")
    if day.starts_at - now <= timedelta(hours=policy.reschedule_free_hours):
        return (409, "reschedule_window_closed",
                f"A visit can only be rescheduled more than {_hours_words(policy.reschedule_free_hours)} before it starts. "
                "You can ask support to change it.")
    if used >= policy.reschedule_max_free:
        return (409, "reschedule_limit_reached",
                f"This visit has used its {policy.reschedule_max_free} free reschedule"
                f"{'' if policy.reschedule_max_free == 1 else 's'}. Please contact support to move it again.")
    return None


def _zone(booking: Booking) -> ZoneInfo:
    return ZoneInfo((booking.recurrence or {}).get("tz") or settings.HOME_TIMEZONE)


def local_date(booking: Booking, moment: datetime) -> date:
    """The calendar date of a naive-UTC moment in the series' own time zone (the zone its ``day_date`` values use)."""
    return moment.replace(tzinfo=timezone.utc).astimezone(_zone(booking)).date()


def _client_name(booking: Booking) -> str:
    """The client's name for the caregiver's in-app notice (she sees it on the booking already). Never in a push (lock screen)."""
    name = (booking.patient.full_name if booking.patient is not None else None) or ""
    return name.strip() or "Your client"


def _local_text(booking: Booking, moment: datetime) -> str:
    return moment.replace(tzinfo=timezone.utc).astimezone(_zone(booking)).strftime("%a %-d %b, %H:%M")


def term_of(booking: Booking) -> Tuple[date, date]:
    rec = booking.recurrence or {}
    return date.fromisoformat(rec["start_date"]), date.fromisoformat(rec["end_date"])


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


def _caregiver_busy(db: Session, booking: Booking, start: datetime, end: datetime) -> bool:
    """Does the series' caregiver have another accepted visit overlapping ``[start, end)``? Another booking of theirs (a single
    visit, or another series' open days) only: the system has no availability calendar and nothing about a patient is read."""
    singles = (db.query(Booking.id).filter(
        Booking.caregiver_id == booking.caregiver_id, Booking.id != booking.id, Booking.recurrence.is_(None),
        Booking.status.in_((BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)),
        Booking.scheduled_date < end, func.coalesce(Booking.scheduled_end_date, Booking.scheduled_date) > start).first())
    if singles is not None:
        return True
    other_days = (db.query(BookingVisitDay.id).join(Booking, Booking.id == BookingVisitDay.booking_id).filter(
        Booking.caregiver_id == booking.caregiver_id, Booking.id != booking.id,
        Booking.status.in_((BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)),
        BookingVisitDay.status.in_(OPEN_DAY_STATUSES), BookingVisitDay.starts_at < end, BookingVisitDay.ends_at > start).first())
    return other_days is not None


def _new_time_problem(db: Session, booking: Booking, day: BookingVisitDay, days: List[BookingVisitDay], new: datetime,
                      policy: booking_policy.PolicyValues, now: datetime, *,
                      check_caregiver: bool = True) -> Optional[Tuple[int, str, str]]:
    if new == day.starts_at:
        return 422, "same_time", "That is the time the visit already has. Please choose a different time."
    if new - now <= timedelta(hours=policy.reschedule_free_hours):
        return (422, "new_time_too_soon",
                f"The new time must be more than {_hours_words(policy.reschedule_free_hours)} from now.")
    if new - now > timedelta(days=policy.reschedule_max_days_ahead):
        return (422, "new_time_too_far",
                f"The new time can be at most {policy.reschedule_max_days_ahead} days from now. "
                "Please contact support to book further ahead.")
    start, end = term_of(booking)
    new_end = new + (day.ends_at - day.starts_at)
    if not start <= local_date(booking, new) <= end:   # the START date, like the recipe's own days (a long day may end after it)
        return (422, "new_time_outside_series",
                f"This visit can only move to a day between {start.strftime('%-d %b %Y')} and {end.strftime('%-d %b %Y')}, "
                "the dates of this booking. Please contact support to change the dates.")
    new_date = local_date(booking, new)
    for other in days:
        if other.id == day.id or other.status == DAY_CANCELLED:
            continue
        if other.day_date == new_date or _overlaps(new, new_end, other.starts_at, other.ends_at):
            return (422, "another_visit_that_day",
                    "This booking already has a visit on that day. Please choose a day without a visit.")
    if check_caregiver and _caregiver_busy(db, booking, new, new_end):
        return (409, "caregiver_unavailable",
                "Your caregiver cannot make that time. Please choose another time, or contact support.")
    return None


# --- the preview ------------------------------------------------------------------------------------------------------------
def _quote(booking: Booking) -> Quote:
    """A series' price is fixed when it is ordered: moving a day changes nothing, so paid and new are the same."""
    total = int(booking.total_amount_kobo)
    return Quote(paid_kobo=total, new_kobo=total)


def _window_limits(booking: Booking, policy: booking_policy.PolicyValues, now: datetime) -> Dict[str, Any]:
    """The range a picker may offer: the free window and the day limit, narrowed to the booking's dates (local midnight of the
    first date to local midnight after the last). The earliest is exclusive when the free window binds (the first date's midnight is itself allowed when the term start binds); the latest is inclusive."""
    start, end = term_of(booking)
    zone = _zone(booking)

    def utc(day: date) -> datetime:
        return datetime(day.year, day.month, day.day, tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)

    latest = min(now + timedelta(days=policy.reschedule_max_days_ahead), utc(end + timedelta(days=1)) - timedelta(seconds=1))
    earliest = min(max(now + timedelta(hours=policy.reschedule_free_hours), utc(start)), latest)   # never an inverted range
    return {"earliest_new_time": earliest, "latest_new_time": latest}


def _day_row(booking: Booking, day: BookingVisitDay, used: int, policy: booking_policy.PolicyValues,
             now: datetime) -> Dict[str, Any]:
    problem = _day_problem(booking, day, used, policy, now)
    return {
        "id": day.id, "day_index": day.day_index, "day_date": day.day_date, "starts_at": day.starts_at, "ends_at": day.ends_at,
        "status": day.status, "can_reschedule": problem is None, "reason": problem[1] if problem else None,
        "message": problem[2] if problem else None, "reschedules_used": used,
        "reschedules_left": max(0, policy.reschedule_max_free - used),
    }


def days_view(db: Session, user: User, booking_id: uuid.UUID, now: Optional[datetime] = None) -> Dict[str, Any]:
    """Every visit day of the booker's series with whether it can be moved right now (no price, no per-day queries beyond one
    read of the booking's reschedule rows). The server decides again when the person confirms."""
    now = now or datetime.utcnow()
    booking = _load_booking(db, user, booking_id)
    policy = booking_policy.current(db)
    days = visit_days.days_of(db, booking)
    rows = _history_rows(db, booking)
    start, end = term_of(booking)
    return {
        "booking_id": booking.id, "booking_code": booking.booking_code, "status": booking.status.value,
        "free_hours": policy.reschedule_free_hours, "reschedules_allowed_per_day": policy.reschedule_max_free,
        "term_start": start, "term_end": end, "caregiver_assigned": booking.caregiver_id is not None,
        **_window_limits(booking, policy, now), "as_of": now,
        "visit_days": [_day_row(booking, d, len(day_chain(rows, d)), policy, now) for d in days],
    }


def terms_view(db: Session, user: User, booking_id: uuid.UUID, day_id: uuid.UUID,
               new_scheduled_date: Optional[datetime] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What moving this one day allows right now. Read-only: ``reschedule`` decides again under the lock."""
    now = now or datetime.utcnow()
    booking = _load_booking(db, user, booking_id)
    day, days = _load_day(db, booking, day_id)
    policy = booking_policy.current(db)
    used = len(day_chain(_history_rows(db, booking), day))
    problem = _day_problem(booking, day, used, policy, now)
    start, end = term_of(booking)
    out: Dict[str, Any] = {
        "booking_id": booking.id, "booking_code": booking.booking_code,
        "visit_day": {k: v for k, v in _day_row(booking, day, used, policy, now).items()
                      if k not in ("can_reschedule", "reason", "message", "reschedules_used", "reschedules_left")},
        "can_reschedule": problem is None, "reason": problem[1] if problem else None, "message": problem[2] if problem else None,
        "free_hours": policy.reschedule_free_hours, "reschedules_used": used,
        "reschedules_allowed": policy.reschedule_max_free, "reschedules_left": max(0, policy.reschedule_max_free - used),
        "term_start": start, "term_end": end, **_window_limits(booking, policy, now),
        "caregiver_assigned": booking.caregiver_id is not None,
        "price": None, "new_time_ok": None, "new_time_reason": None, "new_time_message": None, "as_of": now,
    }
    if problem is not None:
        return out
    out["price"] = _quote(booking).as_dict()
    if new_scheduled_date is not None:
        # The caregiver's own visits are NOT checked in a preview: a free read-only check would let anyone scan the caregiver's
        # calendar slot by slot. They are checked when the person confirms (``reschedule``), which answers one generic sentence.
        bad = _new_time_problem(db, booking, day, days, naive_utc(new_scheduled_date), policy, now, check_caregiver=False)
        out.update(new_time_ok=bad is None, new_time_reason=bad[1] if bad else None,
                   new_time_message=bad[2] if bad else None)
    return out


# --- the reschedule ---------------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Result:
    booking: Booking
    day: BookingVisitDay
    row: BookingReschedule
    already: bool
    used: int
    policy: booking_policy.PolicyValues

    def as_dict(self) -> Dict[str, Any]:
        b, d, r = self.booking, self.day, self.row
        quote = Quote(paid_kobo=int(r.old_total_kobo), new_kobo=int(r.new_total_kobo))
        return {
            "booking_id": b.id, "booking_code": b.booking_code, "status": b.status.value,
            "already_rescheduled": self.already,
            "visit_day": {"id": d.id, "day_index": d.day_index, "day_date": d.day_date, "starts_at": d.starts_at,
                          "ends_at": d.ends_at, "status": d.status},
            "previous_starts_at": r.old_scheduled_date,
            "reschedules_used": self.used, "reschedules_left": max(0, self.policy.reschedule_max_free - self.used),
            "caregiver_kept": True, "price": quote.as_dict(),
        }


def _find_replay(rows: Sequence[BookingReschedule], day: BookingVisitDay, new: datetime,
                 request_id: Optional[str]) -> Optional[BookingReschedule]:
    if request_id:
        row = next((r for r in rows if r.request_id == request_id), None)
        if row is not None:
            # A replay is the first answer again. The day must still be where that move put it; anything else means the id
            # was used for another move.
            if row.new_scheduled_date != new or day.starts_at != row.new_scheduled_date:
                raise _error(409, "request_id_reused", "That request id was already used for a different move.")
            return row
    if new != day.starts_at:
        return None
    chain = day_chain(rows, day)
    return chain[0] if chain else None   # a repeat of the move that already put this day there (a double tap, no id)


def reschedule(db: Session, user: User, booking_id: uuid.UUID, day_id: uuid.UUID, new_scheduled_date: datetime, *,
               request_id: Optional[str] = None, accepted_total_kobo: Optional[int] = None,
               now: Optional[datetime] = None) -> Result:
    """Move one visit day for the booker. Commits (or rolls back and raises); see the module docstring."""
    now = now or datetime.utcnow()
    new = naive_utc(new_scheduled_date)
    request_id = (request_id or "").strip() or None
    if request_id is not None and len(request_id) > REQUEST_ID_MAX:
        raise _error(422, "request_id_too_long", f"The request id can be at most {REQUEST_ID_MAX} characters.")
    try:
        booking = _load_booking(db, user, booking_id, lock=True)
        if booking.caregiver_id is not None:
            # Serialises two moves onto the same caregiver's calendar (booking row first, then caregiver: accept's order too).
            db.query(Caregiver.id).filter(Caregiver.id == booking.caregiver_id).with_for_update(key_share=True).first()   # NO KEY UPDATE: does not block inserts that point at the caregiver
        day, days = _load_day(db, booking, day_id)
        policy = booking_policy.current(db)
        rows = _history_rows(db, booking)
        replay = _find_replay(rows, day, new, request_id)
        if replay is not None:
            used = len(day_chain(rows, day))
            db.rollback()   # nothing to change: release the lock (the attributes reload on first read)
            return Result(booking, day, replay, True, used, policy)
        used = len(day_chain(rows, day))
        for problem in (_day_problem(booking, day, used, policy, now),
                        _new_time_problem(db, booking, day, days, new, policy, now)):
            if problem is not None:
                raise _error(*problem)
        quote = _quote(booking)
        if accepted_total_kobo is not None and accepted_total_kobo != quote.new_kobo:
            raise _error(409, "price_changed", "The price changed since you last looked. Please check it again.",
                         price=_plain(quote.as_dict()))
        row, notify = _apply(db, booking, day, days, user, new, quote, request_id, now)
        db.commit()
    except BaseException:
        db.rollback()
        raise
    db.refresh(booking)
    db.refresh(day)
    db.refresh(row)
    _push(db, booking, notify)
    return Result(booking, day, row, False, used + 1, policy)


def _renumber_open_days(db: Session, days: List[BookingVisitDay]) -> None:
    """Put the open days back in date order inside their own index slots (done, missed and cancelled days keep theirs).
    Two passes through parked values, because ``(booking_id, day_index)`` is unique and not deferrable."""
    open_days = [d for d in days if d.status in OPEN_DAY_STATUSES]
    slots = sorted(d.day_index for d in open_days)
    ordered = sorted(open_days, key=lambda d: (d.starts_at, d.day_index))
    if [d.day_index for d in ordered] == slots:
        return
    for d in open_days:
        d.day_index += _INDEX_PARK
    db.flush()
    for d, slot in zip(ordered, slots):
        d.day_index = slot
    db.flush()


def _apply(db: Session, booking: Booking, day: BookingVisitDay, days: List[BookingVisitDay], user: User, new: datetime,
           quote: Quote, request_id: Optional[str], now: datetime) -> Tuple[BookingReschedule, Optional[Dict[str, Any]]]:
    old_start = day.starts_at
    current_before = visit_days.current_day(days)
    length = day.ends_at - day.starts_at
    day.starts_at, day.ends_at = new, new + length
    day.day_date = local_date(booking, new)
    day.updated_at = now
    db.flush()
    _renumber_open_days(db, days)
    current_after = visit_days.current_day(visit_days.days_of(db, booking))
    # A visit under way owns the mirror: the move must not change which day that is (the moved day is never the current one
    # then, because an in-progress or too-soon day was refused above).
    under_way = booking.status in (BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)
    if under_way and (current_after is None or current_before is None or current_after.id != current_before.id
                      or day.id == current_before.id):
        raise _error(409, "visit_under_way",
                     "A visit of this booking is under way. Please try again when it has finished, or contact support.")
    mirror_changes = current_before is not None and (day.id == current_before.id or current_after.id != current_before.id)
    if not under_way and mirror_changes:
        # re-points the mirror at the (possibly new) current day. Only then: advance() also resets the day's flow columns
        # (a visit-code lockout), which must survive a patient moving some other, later day. The moved current day is at least the
        # free window away, so nobody is mid-flow on it.
        visit_days.advance(db, booking, now)
    row = BookingReschedule(
        booking_id=booking.id, requested_by_user_id=user.id, request_id=request_id, old_scheduled_date=old_start,
        new_scheduled_date=new, old_total_kobo=quote.paid_kobo, new_total_kobo=quote.new_kobo,
        price_difference_kobo=0, price_handling=HANDLING_NONE, released_caregiver_id=None, created_at=now)
    db.add(row)
    db.flush()
    notify = None
    if booking.caregiver_id is not None:
        db.add(BookingNotification(
            booking_id=booking.id, caregiver_id=booking.caregiver_id, title="Visit day moved",
            message=f"{_client_name(booking)}'s visit day of {_local_text(booking, old_start)} was moved to "
                    f"{_local_text(booking, new)} (booking {booking.booking_code}). The rest of the series is unchanged.",
            notification_type="booking_update", response="info"))  # informational: a non-null response keeps it off the offers list
        notify = {"caregiver_id": booking.caregiver_id, "new_text": _local_text(booking, new)}
    logger.info("series %s: visit day %s moved %s -> %s", booking.booking_code, day.day_index, old_start, new)
    return row, notify


def _push(db: Session, booking: Booking, notify: Optional[Dict[str, Any]]) -> None:
    """After the commit, best effort. A booking id only: never the patient, address or condition."""
    if notify is None:
        return
    try:
        user_id = db.query(Caregiver.user_id).filter(Caregiver.id == notify["caregiver_id"]).scalar()
        if user_id is not None:
            push_service.get_push_service().send_to_users(
                db, [user_id], title="Visit day moved",
                body=f"A visit day of booking {booking.booking_code} was moved to {notify['new_text']}.",
                data={"type": PUSH_TYPE, "booking_id": str(booking.id)})
    except Exception:
        db.rollback()
        logger.warning("push: visit-day reschedule notice for booking %s failed", booking.id, exc_info=True)
