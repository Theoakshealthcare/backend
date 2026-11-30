"""Rules shared by every care entry a caregiver may write on the phone while offline (typed notes, visit notes, vitals).

Three things, in one place so the endpoints cannot drift apart:

* **Idempotency.** The phone mints ``client_entry_id`` once, when the caregiver taps Save, and sends it with every retry. The
  header ``Idempotency-Key`` is accepted as a synonym for the body field (the body wins when both are sent). A replay returns the
  stored entry (200) instead of a second row (201). The same id with a different text is ``409 client_entry_id_reused``.
* **Append-only.** ``entry_is_final`` is the one refusal for an edit or a delete of a saved care entry (409).
* **Late sync.** An entry created on the phone INSIDE the visit's note window is still accepted if it reaches the server after the
  window closed: the window is judged by the phone's ``client_created_at``, not by the moment of arrival. A phone clock proves
  nothing, so the claimed time is only believed when it is plausible (``plausible_client_time``): not further ahead than
  ``NOTES_CLIENT_CLOCK_SKEW_MINUTES`` (default 10) of the server clock, not before the visit actually started (a time the server
  knows), and no older than ``NOTES_OFFLINE_MAX_AGE_HOURS`` (default 72 h). A late entry with an implausible time is refused. An
  entry sent while the window is open is never refused over a clock (a clinical note must not be lost): it is saved, the server's
  ``created_at`` is its time, and an implausible ``client_created_at`` is stored as null instead of as a claim. The server's
  ``created_at`` is always the authoritative time; the phone's time, when believed, is kept beside it for audit.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional
from uuid import UUID

from fastapi import HTTPException, status

from app.core.config import settings
from app.db.models.booking import Booking, BookingStatus
from app.db.models.caregiver import Caregiver
from app.services import visit_windows

ENTRY_IS_FINAL = {"code": "entry_is_final",
                  "message": "Saved care notes cannot be changed or deleted. Add a follow-up note instead."}
ID_REUSED = {"code": "client_entry_id_reused",
             "message": "This entry id was already used for a different note. Start a new note."}
ADDENDUM_INVALID = {"code": "addendum_target_invalid",
                    "message": "The note you are adding to was not found on this visit."}
WINDOW_CLOSED = {"code": "visit_not_active", "message": visit_windows.NOTES_CLOSED_MESSAGE}


def entry_is_final() -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ENTRY_IS_FINAL, headers={"Cache-Control": "no-store"})


def id_reused() -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=ID_REUSED, headers={"Cache-Control": "no-store"})


def addendum_invalid() -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=ADDENDUM_INVALID,
                         headers={"Cache-Control": "no-store"})


def naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """The schema stores naive UTC; a time with an offset is converted first."""
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value


def resolve_entry_id(body_value: Optional[UUID], header_value: Optional[str]) -> Optional[UUID]:
    """The body field wins; else a parseable ``Idempotency-Key`` header; else none (the entry is then not idempotent)."""
    if body_value is not None:
        return body_value
    if header_value:
        try:
            return UUID(header_value.strip())
        except ValueError:
            return None
    return None


def plausible_client_time(booking: Optional[Booking], client_created_at: Optional[datetime], now: datetime, *,
                          require_start: bool = False) -> Optional[datetime]:
    """The phone's claimed time as naive UTC if the server can believe it, else None.

    Believed only when it is not further ahead than the clock-skew allowance, no older than ``NOTES_OFFLINE_MAX_AGE_HOURS``
    and, for an entry tied to a visit, not before the moment the visit actually started. ``require_start`` (late sync) also
    refuses when the server has no recorded start to check the claim against."""
    written = naive_utc(client_created_at)
    if written is None:
        return None
    if written > now + timedelta(minutes=settings.NOTES_CLIENT_CLOCK_SKEW_MINUTES):
        return None
    if now - written > timedelta(hours=settings.NOTES_OFFLINE_MAX_AGE_HOURS):
        return None
    # A recurring booking's own start describes only the CURRENT day. While that day is in progress (an open window) it is the
    # right lower bound, so it applies; otherwise (a late sync between days) the day rows judge the entry
    # (``visit_days.written_during_a_day``, which also refuses a time before that day's start).
    if booking is not None and (booking.recurrence is None or booking.status == BookingStatus.IN_PROGRESS):
        start = booking.actual_start_time
        if start is None and require_start:
            return None
        if start is not None and written < start:
            return None
    return written


def clamp_recorded_at(recorded_at: Optional[datetime], now: datetime) -> datetime:
    """The time a reading is filed under (``recorded_at``), never the phone's say-so alone.

    ``recorded_at`` orders "latest" and decides how fresh a reading is for the care alerts, so a phone must not be able to put a
    reading in the future (it would sit on top of every real reading) or far in the past. A claimed time is kept only if it is
    plausible (``plausible_client_time``: not ahead of the server beyond the skew, not older than ``NOTES_OFFLINE_MAX_AGE_HOURS``)
    and is then capped at the server's ``now`` (a clock a few minutes fast is the skew allowance, not the future). Anything else,
    or no time, becomes the server's ``now``."""
    written = plausible_client_time(None, recorded_at, now)
    return now if written is None else min(written, now)


def late_entry_allowed(caregiver: Caregiver, booking: Booking, client_created_at: Optional[datetime], now: datetime, *,
                       after_end_ok: bool = True) -> bool:
    """May an entry written on the phone at ``client_created_at`` be accepted although the window is closed now?

    ``after_end_ok`` False limits it to time during the visit itself (used by routes whose post-visit grace belongs to a nurse
    only; the caller passes True when the author is entitled to the grace)."""
    written = plausible_client_time(booking, client_created_at, now, require_start=True)
    if written is None:
        return False
    if booking.recurrence is not None:
        # A recurring booking: the booking mirrors only the CURRENT day, so a note written on an earlier day is judged against the
        # day rows (it may sync between two days, when the booking is `accepted`). The entry must fall inside a day this caregiver
        # worked, or inside the usual grace after it.
        if caregiver.profile_status != "approved" or booking.status in (BookingStatus.CANCELLED, BookingStatus.DECLINED):
            return False  # as for any booking: a cancelled series takes no late entries
        from sqlalchemy.orm import object_session
        from app.services import visit_days  # local: visit_days imports the booking service
        return visit_days.written_during_a_day(object_session(booking), booking, caregiver.id, written, grace_ok=after_end_ok)
    if booking.status not in (BookingStatus.IN_PROGRESS, BookingStatus.COMPLETED):
        return False
    if caregiver.profile_status != "approved":
        return False  # a suspended caregiver keeps no access outside a visit in progress
    if booking.status == BookingStatus.IN_PROGRESS:
        return True
    end = visit_windows.ended_at(booking)
    if written <= end:
        return True
    grace = timedelta(minutes=settings.VOICE_NOTE_POST_VISIT_GRACE_MINUTES)
    return after_end_ok and written <= end + grace
