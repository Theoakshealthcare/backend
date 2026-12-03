"""Recurring visits at run time: the day rows, the mirror, completing a day, closing a series, missed days, drop-out.

Design: ``docs/plans/2026-11-30-recurring-visits.md``. The one idea to hold on to: **the booking row mirrors the current day**.
The current day is the lowest ``day_index`` whose status is ``scheduled`` or ``in_progress``. While a series runs, the booking's
``status``, ``scheduled_date`` / ``scheduled_end_date``, ``on_my_way_*``, ``arrived_at``, ``actual_*`` and visit-code columns
describe that day, so every code path that reads the booking (arrival window, visit code, notes, care plans, push, home) sees an
ordinary single visit. ``booking_visit_days`` is the durable record of every day.

Nothing here runs for a booking whose ``recurrence`` is NULL. Callers hold the booking row lock and own the transaction.
All timestamps are naive UTC.
"""

import logging
import secrets
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.security import encrypt
from app.db.models.booking import Booking, BookingDispatchWave, BookingStatus
from app.db.models.dropout import CaregiverDropout
from app.db.models.visit_day import (
    DAY_CANCELLED, DAY_COMPLETED, DAY_IN_PROGRESS, DAY_MISSED, DAY_SCHEDULED, OPEN_DAY_STATUSES, BookingVisitDay,
)
from app.services import earnings
from app.services.booking import BookingStateConflict
from app.services.notification_service import NotificationService

logger = logging.getLogger(__name__)

MAX_VISIT_DAYS = 93  # about three months of daily visits
PATTERNS = ("daily", "weekdays", "per_week", "dates")
HOLD_CHANGED_HANDS = "Series changed hands: more than one caregiver completed days (held for Finance to split)"
HOLD_UNSTAFFED_TAIL = "Series ended with no caregiver on it after a drop-out (held for Finance review)"


def attendance_hold_reason(min_percent: int) -> str:
    return (f"Short attendance: under {min_percent}% of the scheduled visit days were attended "
            "(held for Finance review)")


class RecurrenceError(ValueError):
    """The recurrence recipe is not valid; the message says why (the internal creator surfaces it to its caller)."""


@dataclass(frozen=True)
class DayWindow:
    day_date: date
    starts_at: datetime
    ends_at: datetime


# --- the recipe -----------------------------------------------------------------------------------------------------------
def _parse_date(value: Any, field: str) -> date:
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise RecurrenceError(f"{field} must be an ISO date (YYYY-MM-DD)")


def _parse_clock(value: Any) -> time:
    try:
        hour, minute = str(value).split(":")
        return time(int(hour), int(minute))
    except (ValueError, TypeError):
        raise RecurrenceError("start_local must be HH:MM")


def _spread_offsets(per_week: int) -> List[int]:
    """Day offsets inside a 7-day block for ``per_week`` visits, as evenly as possible (integer half-up: 3 a week is 0, 2, 5)."""
    return sorted({(i * 14 + per_week) // (2 * per_week) for i in range(per_week)})


def _dates_of(spec: Dict[str, Any]) -> List[date]:
    pattern = spec["pattern"]
    if pattern == "dates":
        dates = sorted({_parse_date(d, "dates") for d in spec.get("dates") or []})
        if not dates:
            raise RecurrenceError("dates must list at least one date")
        return dates
    start, end = _parse_date(spec.get("start_date"), "start_date"), _parse_date(spec.get("end_date"), "end_date")
    if end < start:
        raise RecurrenceError("end_date must not be before start_date")
    if (end - start).days + 1 > 400:
        raise RecurrenceError("The series is too long")
    span = [start + timedelta(days=n) for n in range((end - start).days + 1)]
    if pattern == "daily":
        return span
    if pattern == "weekdays":
        weekdays = spec.get("weekdays")
        if not weekdays or not all(isinstance(w, int) and 0 <= w <= 6 for w in weekdays):
            raise RecurrenceError("weekdays must list days 0 (Monday) to 6 (Sunday)")
        return [d for d in span if d.weekday() in set(weekdays)]
    per_week = spec.get("visits_per_week")  # per_week
    if not isinstance(per_week, int) or not 1 <= per_week <= 7:
        raise RecurrenceError("visits_per_week must be 1 to 7")
    offsets = _spread_offsets(per_week)
    return [d for d in span if (d - start).days % 7 in offsets]


def expand(spec: Dict[str, Any]) -> List[DayWindow]:
    """The day windows of a recipe, in date order. Pure: no database, no clock. Raises ``RecurrenceError``."""
    if spec.get("pattern") not in PATTERNS:
        raise RecurrenceError(f"pattern must be one of {', '.join(PATTERNS)}")
    minutes = spec.get("minutes_per_day")
    if not isinstance(minutes, int) or not 1 <= minutes <= 1440:
        raise RecurrenceError("minutes_per_day must be 1 to 1440")
    clock = _parse_clock(spec.get("start_local"))
    try:
        zone = ZoneInfo(spec.get("tz") or settings.HOME_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        raise RecurrenceError("tz is not a known time zone")
    dates = _dates_of(spec)
    if not dates:
        raise RecurrenceError("The pattern gives no visit day inside start_date and end_date")
    if len(dates) > MAX_VISIT_DAYS:
        raise RecurrenceError(f"A series can have at most {MAX_VISIT_DAYS} visit days")
    windows = []
    for d in dates:
        start = datetime.combine(d, clock, tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
        windows.append(DayWindow(d, start, start + timedelta(minutes=minutes)))
    return windows


def normalise(spec: Dict[str, Any]) -> Dict[str, Any]:
    """The recipe as it is stored: validated, with ``tz`` filled in and the derived ``start_date``, ``end_date`` and
    ``visit_days`` (count) added, so a reader never has to expand it to show the span."""
    windows = expand(spec)
    out = {k: v for k, v in spec.items() if v is not None}
    out["tz"] = spec.get("tz") or settings.HOME_TIMEZONE
    out["start_date"], out["end_date"] = windows[0].day_date.isoformat(), windows[-1].day_date.isoformat()
    out["visit_days"] = len(windows)
    return out


# --- reading the days -----------------------------------------------------------------------------------------------------
def is_series(booking: Booking) -> bool:
    return booking.recurrence is not None


def days_of(db: Session, booking: Booking) -> List[BookingVisitDay]:
    db.flush()  # the session does not autoflush, and populate_existing below would throw away a status set a moment ago
    return (db.query(BookingVisitDay).filter(BookingVisitDay.booking_id == booking.id)
            .order_by(BookingVisitDay.day_index).populate_existing().all())


def current_day(days: List[BookingVisitDay]) -> Optional[BookingVisitDay]:
    return next((d for d in days if d.status in OPEN_DAY_STATUSES), None)


def counts(days: List[BookingVisitDay]) -> Dict[str, int]:
    out = {"days_total": len(days), "days_completed": 0, "days_missed": 0, "days_cancelled": 0, "days_remaining": 0}
    for d in days:
        if d.status == DAY_COMPLETED:
            out["days_completed"] += 1
        elif d.status == DAY_MISSED:
            out["days_missed"] += 1
        elif d.status == DAY_CANCELLED:
            out["days_cancelled"] += 1
        else:
            out["days_remaining"] += 1
    return out


def day_view(day: BookingVisitDay) -> Dict[str, Any]:
    """One day as the apps and the admin console read it. Never the visit code."""
    return {"day_index": day.day_index, "day_date": day.day_date, "starts_at": day.starts_at, "ends_at": day.ends_at,
            "status": day.status, "caregiver_id": day.caregiver_id, "on_my_way_at": day.on_my_way_at,
            "arrived_at": day.arrived_at, "actual_start_time": day.actual_start_time, "actual_end_time": day.actual_end_time}


SUMMARY_KEYS = ("day_index", "day_date", "starts_at", "ends_at", "status")


def summary(db: Session, booking: Booking) -> Optional[Dict[str, Any]]:
    """The ``visit_day`` object of a booking view: the current day (or the last one when the series is finished) plus the
    counts. None for an ordinary booking. Deliberately no caregiver id and no per-visit stamps: this object reaches the family and
    a caregiver who only holds an offer (the booking's own mirrored columns carry the stamps for those who may see them)."""
    if not is_series(booking):
        return None
    days = days_of(db, booking)
    if not days:
        return None
    day = current_day(days) or days[-1]
    view = day_view(day)
    return {**{key: view[key] for key in SUMMARY_KEYS}, **counts(days)}


def start_stamps(db: Session, booking: Booking) -> Tuple[Optional[datetime], Optional[datetime]]:
    """When the visit really started (naive UTC), for the assigned caregiver's own views only: ``(booking level, visit_day level)``.

    These are the columns the short-visit rule reads: an ordinary booking's ``actual_start_time`` (``earnings.is_short_visit``), a
    series day's own ``actual_start_time`` (``_is_short_day``). For a series the booking-level value is the CURRENT open day's start,
    never the booking column: that column keeps the previous day's start until the next day is started (``_reset_flow`` leaves it),
    and a clock-out timer read from it would count from yesterday. Once no day is open it is the column ``close_series`` set (the last
    completed day). The visit-day value is the start of the day ``summary`` shows. An ordinary booking: ``(column, None)``."""
    if not is_series(booking):
        return booking.actual_start_time, None
    days = days_of(db, booking)
    if not days:
        return booking.actual_start_time, None
    day = current_day(days)
    if day is not None:
        return day.actual_start_time, day.actual_start_time
    return booking.actual_start_time, days[-1].actual_start_time


# --- creating the rows ----------------------------------------------------------------------------------------------------
def create_days(db: Session, booking: Booking, windows: List[DayWindow]) -> List[BookingVisitDay]:
    now = datetime.utcnow()
    rows = [BookingVisitDay(booking_id=booking.id, day_index=i, day_date=w.day_date, starts_at=w.starts_at, ends_at=w.ends_at,
                            status=DAY_SCHEDULED, created_at=now, updated_at=now)
            for i, w in enumerate(windows, start=1)]
    db.add_all(rows)
    db.flush()
    sync_to_day(booking, rows[0])
    return rows


def extend_series(db: Session, booking: Booking, extra_calendar_days: int) -> int:
    """Move a series' ``end_date`` ``extra_calendar_days`` later and add the visit days the same pattern gives in the new span (make-up
    care for a care package slot nobody filled). Returns how many visit days were added. The caller holds the booking row lock and owns
    the transaction. Days already there are never touched; the new ones are ``scheduled`` and are reached by the normal ``advance``.
    Refused (``RecurrenceError``) for a booking that is not a series, or one that has closed (completed or cancelled)."""
    if extra_calendar_days <= 0:
        return 0
    if not is_series(booking) or booking.status in (BookingStatus.COMPLETED, BookingStatus.CANCELLED):
        raise RecurrenceError("Only a series that is still running can be extended")
    spec = dict(booking.recurrence)
    if spec.get("pattern") == "dates":
        raise RecurrenceError("A series of chosen dates cannot be extended")
    spec["end_date"] = (_parse_date(spec["end_date"], "end_date") + timedelta(days=extra_calendar_days)).isoformat()
    recipe = normalise(spec)
    existing = days_of(db, booking)
    last_date = existing[-1].day_date if existing else None
    added = [w for w in expand(recipe) if last_date is None or w.day_date > last_date]
    now = datetime.utcnow()
    start_index = (existing[-1].day_index if existing else 0) + 1
    db.add_all([BookingVisitDay(booking_id=booking.id, day_index=i, day_date=w.day_date, starts_at=w.starts_at, ends_at=w.ends_at,
                                status=DAY_SCHEDULED, created_at=now, updated_at=now)
                for i, w in enumerate(added, start=start_index)])
    booking.recurrence = recipe
    db.flush()
    return len(added)


# --- the mirror -----------------------------------------------------------------------------------------------------------
def sync_to_day(booking: Booking, day: BookingVisitDay) -> None:
    """Make the booking's window the day's window."""
    booking.scheduled_date = day.starts_at
    booking.scheduled_end_date = day.ends_at


def _new_code() -> str:
    return encrypt(f"{secrets.randbelow(10_000):04d}")


def _reset_flow(booking: Booking) -> None:
    booking.on_my_way_at = None
    booking.on_my_way_distance_m = None
    booking.arrived_at = None
    booking.visit_code_failed_attempts = 0
    booking.visit_code_locked_until = None


def on_assigned(db: Session, booking: Booking) -> None:
    """A caregiver now holds the series (their accept, or an admin's assign): the current day adopts the fresh visit code the
    accept just put on the booking, and its per-visit stamps are cleared (the new caregiver has not set out)."""
    day = current_day(days_of(db, booking))
    if day is None:
        return
    day.visit_code_enc = booking.visit_code_enc
    day.on_my_way_at = day.on_my_way_distance_m = day.arrived_at = None
    sync_to_day(booking, day)


def _activate(booking: Booking, day: BookingVisitDay) -> None:
    """``day`` is now the current day: the booking's window, flow columns and visit code become its own."""
    sync_to_day(booking, day)
    _reset_flow(booking)
    if booking.caregiver_id is None:  # waiting for a caregiver: no code exists until someone holds the series
        booking.visit_code_enc = None
        return
    day.visit_code_enc = day.visit_code_enc or _new_code()
    booking.visit_code_enc = day.visit_code_enc


def _expected_day(days: List[BookingVisitDay], booking: Booking, visit_day: Optional[int]) -> BookingVisitDay:
    day = current_day(days)
    if day is None:
        raise BookingStateConflict("This recurring booking has no visit day left", code="visit_day_none_left")
    if visit_day is not None and visit_day != day.day_index:
        raise BookingStateConflict(
            f"Visit day {visit_day} is not the current visit day (day {day.day_index}). Refresh and try again",
            code="visit_day_not_current")
    return day


def pre_action(db: Session, booking: Booking, action: str, visit_day: Optional[int],
               now: datetime) -> Optional[BookingVisitDay]:
    """The day an on_my_way / arrived / start / complete / cancel acts on, checked. Raises ``BookingStateConflict`` with a
    ``visit_day_*`` code when the app is showing a stale day, when there is no day left, when ``start`` comes before the day's
    gate, or when a caregiver cancels while a day is under way. None for an ordinary booking."""
    if not is_series(booking):
        return None
    days = days_of(db, booking)
    day = _expected_day(days, booking, visit_day)
    if action == "start":
        earliest = day.starts_at - timedelta(minutes=settings.ARRIVAL_EARLIEST_MINUTES_BEFORE)
        if now < earliest:
            raise BookingStateConflict(
                f"This visit day starts later. You can start it from {settings.ARRIVAL_EARLIEST_MINUTES_BEFORE} minutes before it begins",
                code="visit_day_not_started_yet")
    if action == "cancel" and day.status == DAY_IN_PROGRESS:
        raise BookingStateConflict("Finish today's visit first, or contact support", code="visit_day_in_progress")
    if action == "complete" and day.status != DAY_IN_PROGRESS:
        raise BookingStateConflict("Only a visit day in progress can be completed", code="visit_day_not_in_progress")
    return day


def record_flow(day: BookingVisitDay, booking: Booking, action: str, now: datetime) -> None:
    """After the booking's own on_my_way / arrived / start branch ran, copy what it stamped onto the day row."""
    if action == "on_my_way":
        day.on_my_way_at, day.on_my_way_distance_m = booking.on_my_way_at, booking.on_my_way_distance_m
    elif action == "arrived":
        day.arrived_at = booking.arrived_at
    elif action == "start":
        day.status = DAY_IN_PROGRESS
        day.actual_start_time = booking.actual_start_time
        day.caregiver_id = booking.caregiver_id
        booking.actual_end_time = None  # the previous day's end is not this visit's end (readers pair start with end)
    day.updated_at = now


# --- completing a day, closing the series -----------------------------------------------------------------------------------
def complete_day(db: Session, booking: Booking, day: BookingVisitDay, now: datetime) -> None:
    """The caregiver's ``complete`` for a series: close the day, tell the earnings code, then either move the mirror to the next
    open day (the booking goes back to ``accepted``) or close the series. Same transaction as the action, under the lock."""
    day.status = DAY_COMPLETED
    day.actual_end_time = now
    day.updated_at = now
    booking.actual_end_time = now
    earnings.on_visit_day_completed(db, booking, day, now)
    NotificationService(db).visit_completed(booking, day_key=f"d{day.day_index}")
    advance(db, booking, now)


def advance(db: Session, booking: Booking, now: datetime) -> None:
    """A day just closed (completed, missed or cancelled): put the next open day on the booking, or close the series."""
    days = days_of(db, booking)
    nxt = current_day(days)
    if nxt is not None:
        _activate(booking, nxt)
        if booking.caregiver_id is not None and booking.status in (BookingStatus.IN_PROGRESS, BookingStatus.EN_ROUTE):
            booking.status = BookingStatus.ACCEPTED
        return
    close_series(db, booking, days, now)


def completed_days_by_caregiver(db: Session, booking: Booking) -> Dict[uuid.UUID, int]:
    rows = (db.query(BookingVisitDay.caregiver_id, func.count(BookingVisitDay.id))
            .filter(BookingVisitDay.booking_id == booking.id, BookingVisitDay.status == DAY_COMPLETED)
            .group_by(BookingVisitDay.caregiver_id).all())
    return {cid: n for cid, n in rows if cid is not None}


def _is_short_day(day: BookingVisitDay, minutes_per_day: int, min_percent: int) -> bool:
    if day.actual_start_time is None or day.actual_end_time is None:
        return False
    return (day.actual_end_time - day.actual_start_time) * 100 < timedelta(minutes=minutes_per_day) * min_percent


def attendance(days: List[BookingVisitDay], minutes_per_day: int, min_percent: int) -> Dict[str, int]:
    """``attended`` = completed days that were not themselves short; ``scheduled`` = attended + short completed days + missed
    days a caregiver was responsible for (``cancelled`` days, and days missed while nobody held the series, are nobody's fault)."""
    attended = short = missed = 0
    for d in days:
        if d.status == DAY_COMPLETED:
            if _is_short_day(d, minutes_per_day, min_percent):
                short += 1
            else:
                attended += 1
        elif d.status == DAY_MISSED and d.caregiver_id is not None:
            missed += 1
    return {"attended": attended, "scheduled": attended + short + missed}


def series_hold(db: Session, booking: Booking, min_percent: int) -> Dict[str, Any]:
    """The ``held_reason`` / ``held_by`` a series' earning is credited with, else ``{}``. Order: changed hands, then attendance
    (the no-show flag is checked first by the caller)."""
    days = days_of(db, booking)
    by_person = completed_days_by_caregiver(db, booking)
    if len(by_person) > 1:
        return {"held_reason": HOLD_CHANGED_HANDS, "held_by": None}
    if by_person and booking.caregiver_id is not None and booking.caregiver_id not in by_person:
        return {"held_reason": HOLD_CHANGED_HANDS, "held_by": None}  # the person on it at the end worked no day
    minutes = int(booking.duration_minutes or 0)
    stats = attendance(days, minutes, min_percent)
    if stats["scheduled"] > 0 and stats["attended"] * 100 < stats["scheduled"] * min_percent:
        return {"held_reason": attendance_hold_reason(min_percent), "held_by": None}
    return {}


def close_series(db: Session, booking: Booking, days: List[BookingVisitDay], now: datetime) -> None:
    """No open day is left. At least one completed: the booking completes and the ONE earning is credited (held when attendance
    is short or the series changed hands). None completed: the booking is cancelled, no earning, no refund flag (the order owns
    the money; see the design, section 3)."""
    done = [d for d in days if d.status == DAY_COMPLETED]
    if not done:
        booking.status = BookingStatus.CANCELLED
        booking.cancel_reason = "series_not_attended"
        logger.warning("series %s closed with no completed day", booking.booking_code)
        return
    last = done[-1]
    booking.status = BookingStatus.COMPLETED
    booking.actual_end_time = last.actual_end_time
    booking.actual_start_time = last.actual_start_time
    unstaffed = booking.caregiver_id is None
    if unstaffed:  # the caregiver dropped out and nobody took the tail: the person who worked the last day is credited
        booking.caregiver_id = last.caregiver_id
    terms = earnings.terms_for(db, booking)
    hold = {} if not unstaffed else {"held_reason": HOLD_UNSTAFFED_TAIL, "held_by": None}
    earnings.credit_visit(db, booking, now, check_short_visit=True, extra_hold=hold)


def written_during_a_day(db: Session, booking: Booking, caregiver_id: uuid.UUID, written: datetime, *,
                         grace_ok: bool = True) -> bool:
    """Was ``written`` (naive UTC, the phone's clock) inside a visit day this caregiver started: from its start to its end (or still
    open), or, when ``grace_ok``, within the post-visit note grace after it? Used by the late-sync rule for offline entries
    (``offline_entries.late_entry_allowed``), because a recurring booking's own columns only describe the current day."""
    grace = timedelta(minutes=settings.VOICE_NOTE_POST_VISIT_GRACE_MINUTES)
    for d in days_of(db, booking):
        if d.status not in (DAY_IN_PROGRESS, DAY_COMPLETED):  # a cancelled or missed day is never a window
            continue
        if d.caregiver_id != caregiver_id or d.actual_start_time is None or written < d.actual_start_time:
            continue
        if d.status == DAY_IN_PROGRESS:  # open: the visit is still going (the age bound of the caller still applies)
            return True
        if d.actual_end_time is None:
            continue
        if written <= d.actual_end_time:
            return True
        if grace_ok and written <= d.actual_end_time + grace:
            return True
    return False


# --- missed days ----------------------------------------------------------------------------------------------------------
def sweep_missed(db: Session, now: Optional[datetime] = None) -> int:
    """Mark every ``scheduled`` day that ended more than ``VISIT_DAY_MISSED_GRACE_MINUTES`` ago ``missed`` (under the booking
    lock; a booking another worker holds is skipped), then move that booking's mirror on. Returns how many days were marked.
    A day left ``in_progress`` is never touched: the caregiver is on site, a person decides."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(minutes=settings.VISIT_DAY_MISSED_GRACE_MINUTES)
    booking_ids = [row[0] for row in db.query(BookingVisitDay.booking_id).filter(
        BookingVisitDay.status == DAY_SCHEDULED, BookingVisitDay.ends_at < cutoff).distinct()]
    db.rollback()
    marked = 0
    for booking_id in booking_ids:
        try:
            booking = (db.query(Booking).filter(Booking.id == booking_id).with_for_update(skip_locked=True)
                       .populate_existing().first())
            if booking is None:
                db.rollback()
                continue
            if booking.status in (BookingStatus.CANCELLED, BookingStatus.COMPLETED):
                db.rollback()
                continue
            days = days_of(db, booking)
            overdue = [d for d in days if d.status == DAY_SCHEDULED and d.ends_at < cutoff]
            for d in overdue:
                d.status = DAY_MISSED
                d.caregiver_id = booking.caregiver_id  # None while the series was waiting for a caregiver
                d.updated_at = now
            marked += len(overdue)
            if overdue:
                advance(db, booking, now)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("visit-day sweep failed for booking %s", booking_id)
    return marked


# --- cancel and drop-out --------------------------------------------------------------------------------------------------
def cancel_open_days(db: Session, booking: Booking, now: datetime) -> None:
    """An admin cancelled the booking: every day that has not happened is cancelled with it (completed days stay)."""
    for d in days_of(db, booking):
        if d.status in OPEN_DAY_STATUSES:
            d.status = DAY_CANCELLED
            d.updated_at = now


def reopen_for_replacement(db: Session, booking: Booking, caregiver_id: uuid.UUID, now: datetime,
                           offers: List[Dict[str, Any]]) -> None:
    """The caregiver drops out of a series that is under way (no day in progress: ``pre_action`` refused that): record the
    drop-out so they are never re-offered the series, and offer the remaining days to others by the normal waves. Completed
    days stay completed with their caregiver. ``dropout_state`` stays NULL: the WhatsApp family-choice machine is not used,
    an unfilled series ends in the admin unmatched queue like any booking."""
    from app.services import dispatch  # local: dispatch imports the booking service

    minutes = int((booking.scheduled_date - now).total_seconds() // 60)
    db.add(CaregiverDropout(caregiver_id=caregiver_id, booking_id=booking.id, dropped_at=now, minutes_before_start=minutes,
                            was_en_route=booking.status == BookingStatus.EN_ROUTE))
    db.flush()
    booking.status = BookingStatus.PENDING
    booking.caregiver_id = None
    booking.cancel_reason = None
    booking.visit_code_enc = None
    booking.no_show_flagged_at = None
    booking.no_show_flagged_by = None
    _reset_flow(booking)
    current = current_day(days_of(db, booking))
    if current is not None:
        current.visit_code_enc = None
        current.on_my_way_at = current.on_my_way_distance_m = current.arrived_at = None
        sync_to_day(booking, current)
    booking.dispatch_state = dispatch.DISPATCHING
    booking.dispatch_started_at = now
    latest = db.query(func.max(BookingDispatchWave.wave_no)).filter(BookingDispatchWave.booking_id == booking.id).scalar() or 0
    dispatch.send_wave(db, booking, latest + 1, now, offers, renotify=True)
    logger.info("series %s: caregiver dropped out, remaining days offered again", booking.booking_code)
