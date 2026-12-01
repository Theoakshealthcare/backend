"""'Alert my carer' (handover PDF section 6): tell the carer(s) already booked for this patient to check on them now.

**Who is told.** Only the carers on the patient's *current* booking (en route, in progress, or accepted with its window covering
now) or, when there is none, on their *next* booking (accepted, starting within ``FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS``;
all bookings sharing that earliest start). Nobody else: no family member, no emergency contact, no admin, no carer of another patient.
A booking made for a relative (``booking_for`` other than "myself", or a ``care_recipient_id`` that is not the patient's own recipient
row) is not the patient's visit and is ignored. The carer must be an approved caregiver with an active account.

**What it says.** Fixed and generic: "Please check on <first name> now." (PDF Appendix C ``carer.alert``). No health detail, no
FallGuard, no tier, no reason, on the lock screen or in the data payload (only ``type`` and ``booking_id``).

**Guards, in this order, all in the service so no route can skip them.**

1. SR-10: ``FallGuardConsentService.require(patient_id, "SHARING")``. Without an active SHARING consent at the current text version
   nothing is looked up, sent or recorded about the carers: 403 ``fallguard_consent_required``.
2. A per-patient advisory lock held to the commit of the record (the push runs on its own session so it cannot release it), so
   two taps (or two phones) run one after the other.
3. A replay: the same ``Idempotency-Key`` as an alert already ``SENT`` returns that record and sends nothing.
4. Rate limit: one ``SENT`` alert per ``FALLGUARD_CARER_ALERT_MIN_INTERVAL_MINUTES`` (PDF: 5) and at most
   ``FALLGUARD_CARER_ALERT_MAX_ATTEMPTS_PER_HOUR`` attempts of any outcome (429 ``fallguard_alert_rate_limited``).
5. No carer to tell: 409 ``fallguard_no_carer_booking`` (recorded as ``NO_CARER``).
6. Delivery: the push provider is asked inline so the answer is true. If it accepted nothing (no device registered, provider down) the
   answer is 502 ``fallguard_alert_not_delivered`` (recorded ``NOT_DELIVERED``, and it does NOT use up the 5-minute allowance, so the
   person can try again); the app must then tell the person to call their carer or the emergency number, never "your carer was told".

Every attempt that passes step 1 and reaches step 4 or later leaves one append-only row in ``fg_carer_alert`` (who, how many, when).
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, func, or_, select, text
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import settings
from app.db.models.booking import Booking, BookingStatus
from app.db.models.care import CareRelationship
from app.db.models.caregiver import Caregiver
from app.db.models.fallguard import FallGuardCarerAlert
from app.db.models.patient import Patient
from app.db.models.user import User
from app.services import fallguard_red_flags as red_flags
from app.services.fallguard_consent import ConsentError, FallGuardConsentService
from app.services.fallguard_errors import FallGuardSubmissionError
from app.services.push import get_push_service

log = logging.getLogger(__name__)

PUSH_TYPE = "check_in_request"
PUSH_TITLE = "Oakly"
ALERT_MESSAGE = "Please check on {name} now."  # PDF Appendix C key carer.alert
FALLBACK_NAME = "your client"

_CURRENT = (BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)
VISIT_GRACE_HOURS = 6  # a visit that ran late is still "current" this long after it was due to end (clinician access only)


def alert_view(row: FallGuardCarerAlert, replayed: bool = False) -> Dict[str, Any]:
    return {"id": row.id, "status": row.outcome, "carers_notified": len(row.recipient_user_ids),
            "delivered": row.delivered_count > 0, "requested_at": row.requested_at, "replayed": replayed}


def _first_name(full_name: Optional[str]) -> str:
    parts = (full_name or "").split()
    return parts[0] if parts else FALLBACK_NAME


def _patient_bookings(db: Session, patient: Patient):
    """The patient's own bookings with a carer on them (a visit for a relative is not theirs)."""
    own = db.scalars(select(CareRelationship.recipient_id).where(
        CareRelationship.contact_user_id == patient.user_id, CareRelationship.role == "self")).all()
    return select(Booking).where(
        Booking.patient_id == patient.id, Booking.caregiver_id.is_not(None),
        # App bookings leave care_recipient_id empty and say who the visit is for in ``booking_for`` (a visit booked for a mother is
        # not the patient's own), the same test the care-plan access rule uses (``is_self_booking``).
        func.lower(func.trim(Booking.booking_for)) == "myself",
        or_(Booking.care_recipient_id.is_(None), Booking.care_recipient_id.in_(own)))


def carer_bookings(db: Session, patient: Patient, now: datetime) -> List[Booking]:
    """The current booking(s), else the next one(s); empty when there is none. Read-only."""
    base = _patient_bookings(db, patient)
    current = db.scalars(base.where(or_(
        Booking.status.in_(_CURRENT),
        and_(Booking.status == BookingStatus.ACCEPTED, Booking.scheduled_date <= now, Booking.scheduled_end_date >= now)
    )).order_by(Booking.scheduled_date)).all()
    if current:
        return list(current)
    horizon = now + timedelta(hours=settings.FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS)
    upcoming = db.scalars(base.where(
        Booking.status == BookingStatus.ACCEPTED, Booking.scheduled_date > now, Booking.scheduled_date <= horizon
    ).order_by(Booking.scheduled_date)).all()
    if not upcoming:
        return []
    return [b for b in upcoming if b.scheduled_date == upcoming[0].scheduled_date]


def caregiver_has_visit(db: Session, patient: Patient, caregiver_id: UUID, now: datetime) -> bool:
    """True when this caregiver has a current booking with the patient (en route, in progress, or accepted with its window covering
    now) or an accepted one starting within the same next-booking horizon the alert uses. The patient's own visits only. Read-only.
    The tier override uses it as its "who may see and review this person's result" rule."""
    base = _patient_bookings(db, patient).where(Booking.caregiver_id == caregiver_id)
    horizon = now + timedelta(hours=settings.FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS)
    # A visit left "in progress" or "en route" (a carer who never finished it) must not open a client's result for ever: it counts only
    # until VISIT_GRACE_HOURS after its scheduled end.
    still_on = and_(Booking.status.in_(_CURRENT), Booking.scheduled_end_date >= now - timedelta(hours=VISIT_GRACE_HOURS),
                    Booking.scheduled_date <= horizon)
    window = or_(
        still_on,
        and_(Booking.status == BookingStatus.ACCEPTED, Booking.scheduled_date <= now, Booking.scheduled_end_date >= now),
        and_(Booking.status == BookingStatus.ACCEPTED, Booking.scheduled_date > now, Booking.scheduled_date <= horizon))
    return db.scalar(select(func.count()).select_from(base.where(window).subquery())) > 0


def carer_user_ids(db: Session, bookings: List[Booking]) -> List[UUID]:
    """The accounts to push: each booking's approved, active caregiver, once each."""
    ids = [b.caregiver_id for b in bookings if b.caregiver_id is not None]
    if not ids:
        return []
    rows = db.execute(select(Caregiver.user_id).join(User, User.id == Caregiver.user_id).where(
        Caregiver.id.in_(ids), Caregiver.profile_status == "approved", User.is_active.is_(True))).all()
    return sorted({r[0] for r in rows}, key=str)


class CarerAlertService:
    def __init__(self, db: Session):
        self.db = db

    def _lock(self, patient_id) -> None:
        self.db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"fg_carer_alert:{patient_id}"})

    def _record(self, *, patient_id, outcome: str, key: Optional[str], event_id, bookings: List[UUID],
                users: List[UUID], delivered: int) -> FallGuardCarerAlert:
        row = FallGuardCarerAlert(
            patient_id=patient_id, outcome=outcome, idempotency_key=key, red_flag_event_id=event_id,
            booking_ids=bookings, recipient_user_ids=users, delivered_count=delivered, requested_at=utcnow())
        self.db.add(row)
        self.db.commit()
        return row

    def alert(self, patient: Patient, *, idempotency_key: Optional[str] = None,
              red_flag_event_id: Optional[UUID] = None) -> Tuple[FallGuardCarerAlert, bool]:
        """Alert the carer(s). Returns ``(row, replayed)`` for a delivered alert; raises ``FallGuardSubmissionError`` otherwise."""
        patient_id, first_name = patient.id, _first_name(patient.full_name)
        try:
            FallGuardConsentService(self.db).require(patient_id, "SHARING")  # SR-10: before anything else is looked at
        except ConsentError as exc:
            raise FallGuardSubmissionError(exc.code, exc.message, fields=exc.fields, http_status=exc.http_status) from exc
        if red_flag_event_id is not None and red_flags.get_event(self.db, patient_id, red_flag_event_id) is None:
            raise FallGuardSubmissionError(
                "fallguard_red_flag_event_not_found", "That red-flag event was not found.", http_status=404)

        self._lock(patient_id)
        if idempotency_key is not None:
            sent = (self.db.query(FallGuardCarerAlert).filter(
                FallGuardCarerAlert.patient_id == patient_id, FallGuardCarerAlert.idempotency_key == idempotency_key,
                FallGuardCarerAlert.outcome == "SENT").first())
            if sent is not None:
                return sent, True
        self._check_limits(patient_id)

        now = utcnow()
        bookings = carer_bookings(self.db, patient, now)
        booking_ids = [b.id for b in bookings]
        users = carer_user_ids(self.db, bookings)
        if not users:
            self._record(patient_id=patient_id, outcome="NO_CARER", key=idempotency_key, event_id=red_flag_event_id,
                         bookings=booking_ids, users=[], delivered=0)
            log.info("FallGuard carer alert outcome=NO_CARER")
            raise FallGuardSubmissionError(
                "fallguard_no_carer_booking",
                "You have no carer booked for now or the next two days. Call the emergency number, or someone you trust.",
                http_status=409)

        # The push gets a session of its own: it prunes dead device tokens with a commit, and a commit on THIS session would release
        # the advisory lock taken above, letting a second tap through the limit check before this alert is recorded.
        push_db = Session(bind=self.db.get_bind())
        try:
            delivered = get_push_service().send_to_users(
                push_db, users, title=PUSH_TITLE, body=ALERT_MESSAGE.format(name=first_name),
                data={"type": PUSH_TYPE, "booking_id": str(booking_ids[0])})
        finally:
            push_db.close()
        outcome = "SENT" if delivered > 0 else "NOT_DELIVERED"
        row = self._record(patient_id=patient_id, outcome=outcome, key=idempotency_key, event_id=red_flag_event_id,
                           bookings=booking_ids, users=users, delivered=delivered)
        log.info("FallGuard carer alert outcome=%s carers=%d delivered=%d", outcome, len(users), delivered)  # counts only
        if outcome == "NOT_DELIVERED":
            raise FallGuardSubmissionError(
                "fallguard_alert_not_delivered",
                "We could not reach your carer. Call them, or call the emergency number.", http_status=502)
        return row, False

    def _check_limits(self, patient_id) -> None:
        now = utcnow()
        interval = timedelta(minutes=settings.FALLGUARD_CARER_ALERT_MIN_INTERVAL_MINUTES)
        last = self.db.scalar(select(FallGuardCarerAlert.requested_at).where(
            FallGuardCarerAlert.patient_id == patient_id, FallGuardCarerAlert.outcome == "SENT",
            FallGuardCarerAlert.requested_at > now - interval).order_by(FallGuardCarerAlert.requested_at.desc()))
        if last is not None:
            wait = max(1, int((last + interval - now).total_seconds()) + 1)
            raise FallGuardSubmissionError(
                "fallguard_alert_rate_limited", "Your carer was alerted a moment ago. Please wait before sending another.",
                fields={"retry_after_seconds": wait}, http_status=429)
        attempts = self.db.query(FallGuardCarerAlert).filter(
            FallGuardCarerAlert.patient_id == patient_id, FallGuardCarerAlert.requested_at > now - timedelta(hours=1)).count()
        if attempts >= settings.FALLGUARD_CARER_ALERT_MAX_ATTEMPTS_PER_HOUR:
            raise FallGuardSubmissionError(
                "fallguard_alert_rate_limited", "Too many alert attempts. Please call your carer or the emergency number.",
                fields={"retry_after_seconds": 3600}, http_status=429)
