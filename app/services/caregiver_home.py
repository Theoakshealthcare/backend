"""Data behind the caregiver app's home screen and availability switch."""

from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.money import kobo_to_naira
from app.db.models.booking import Booking, BookingNotification, BookingStatus, CaregiverLocation, PaymentStatus
from app.db.models.caregiver import SERVICE_TYPE_LABELS, SERVICE_TYPES, Caregiver, CaregiverSkill, CaregiverWallet
from app.db.models.patient import Patient
from app.services import care_package_staffing, visit_days
from app.services.care_plan_access import is_care_plan_author

HOME_LIST_LIMIT = 50
ACTIVE_STATUSES = (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)


class NotApproved(Exception):
    """Only approved caregivers may change availability."""


class LocationRequired(Exception):
    """Going available needs a location on file, otherwise matching could never see the caregiver."""


def set_availability(db: Session, caregiver: Caregiver, is_available: bool) -> bool:
    """Flip ``caregiver_locations.is_available``, the flag matching reads.

    Only the flag changes: the timestamp is left alone, so a toggle can't make a stale position look
    fresh. Already-sent offers and accepted bookings are untouched. Locks the row so two taps in a
    row (or a location ping racing the toggle) apply in order.
    """
    if caregiver.profile_status != "approved":
        raise NotApproved()
    location = (
        db.query(CaregiverLocation)
        .filter(CaregiverLocation.caregiver_id == caregiver.id)
        .with_for_update()
        .populate_existing()
        .first()
    )
    if location is None:
        db.rollback()
        if is_available:
            raise LocationRequired()
        return False  # nothing to switch off: never matchable anyway
    # Naming updated_at in the SET (to itself) stops the column's onupdate from refreshing it, which
    # would make a stale position count as fresh for matching.
    db.query(CaregiverLocation).filter(CaregiverLocation.id == location.id).update(
        {"is_available": is_available, "updated_at": CaregiverLocation.updated_at},
        synchronize_session=False,
    )
    db.commit()
    return is_available


def _local_day_bounds_utc(now: datetime) -> tuple[datetime, datetime]:
    """Start of tomorrow in HOME_TIMEZONE, as naive UTC (every timestamp in this schema is naive UTC)."""
    tz = ZoneInfo(settings.HOME_TIMEZONE)
    local_now = now.replace(tzinfo=timezone.utc).astimezone(tz)
    tomorrow_start_local = (local_now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return local_now, tomorrow_start_local.astimezone(timezone.utc).replace(tzinfo=None)


def _visit(booking: Booking, patient: Optional[Patient], db: Optional[Session] = None) -> Dict[str, Any]:
    visit = {
        "id": booking.id,
        "booking_code": booking.booking_code,
        "service_type": booking.service_type,
        "status": booking.status,
        "dispatch_state": booking.dispatch_state,
        "scheduled_date": booking.scheduled_date,
        "scheduled_end_date": booking.scheduled_end_date,
        "duration_minutes": booking.duration_minutes,
        "duration_hours": booking.duration_hours,
        "patient_name": patient.full_name if patient else None,
        "patient_address": booking.patient_address,
        "patient_city": booking.patient_city,
        "patient_state": booking.patient_state,
        "package": care_package_staffing.package_marker(db, booking) if db is not None else None,  # a query for a package child only
    }
    if booking.recurrence is not None:  # a recurring booking only: an ordinary visit's dict is exactly what it always was
        visit["recurrence"] = booking.recurrence
        visit["visit_day"] = visit_days.summary(db, booking) if db is not None else None
    return visit


def _granted_roles(db: Session, caregiver: Caregiver) -> List[Dict[str, str]]:
    """The roles an admin has confirmed, in the platform's order, so the app can name the caregiver's job correctly."""
    held = {row[0] for row in db.query(CaregiverSkill.service_type).filter(CaregiverSkill.caregiver_id == caregiver.id)}
    return [{"service_type": t, "label": SERVICE_TYPE_LABELS[t]} for t in SERVICE_TYPES if t in held]


def build_home(db: Session, caregiver: Caregiver, now: Optional[datetime] = None) -> Dict[str, Any]:
    now = now or datetime.utcnow()
    _, tomorrow_start = _local_day_bounds_utc(now)

    location = db.query(CaregiverLocation).filter(CaregiverLocation.caregiver_id == caregiver.id).first()
    wallet = db.query(CaregiverWallet).filter(CaregiverWallet.caregiver_id == caregiver.id).first()

    assigned = (
        db.query(Booking, Patient)
        .outerjoin(Patient, Patient.id == Booking.patient_id)
        .filter(Booking.caregiver_id == caregiver.id, Booking.status.in_(ACTIVE_STATUSES))
    )
    # Today = anything still to do that is due before tomorrow starts (overdue included, so a missed
    # visit doesn't vanish), plus any visit already underway whatever its date (a caregiver who
    # left early for tomorrow's visit still needs it on screen). Upcoming = accepted, due later.
    today = (
        assigned.filter(or_(
            Booking.scheduled_date < tomorrow_start,
            Booking.status.in_((BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)),
        ))
        .order_by(Booking.scheduled_date).limit(HOME_LIST_LIMIT).all()
    )
    upcoming = (
        assigned.filter(Booking.status == BookingStatus.ACCEPTED, Booking.scheduled_date >= tomorrow_start)
        .order_by(Booking.scheduled_date).limit(HOME_LIST_LIMIT).all()
    )

    offers: List[Dict[str, Any]] = []
    if caregiver.profile_status == "approved":
        rows = (
            db.query(BookingNotification, Booking)
            .join(Booking, Booking.id == BookingNotification.booking_id)
            .filter(
                and_(
                    BookingNotification.caregiver_id == caregiver.id,
                    BookingNotification.notification_type == "new_booking",
                    BookingNotification.response.is_(None),
                    Booking.status == BookingStatus.PENDING,
                    Booking.caregiver_id.is_(None),
                    Booking.payment_status == PaymentStatus.PAID,
                )
            )
            .order_by(BookingNotification.created_at.desc())
            .limit(HOME_LIST_LIMIT)
            .all()
        )
        # Minimal on purpose: an offer is not yet this caregiver's job, so no patient details.
        offers = [
            {**{
                "booking_id": b.id,
                "service_type": b.service_type,
                "scheduled_date": b.scheduled_date,
                "scheduled_end_date": b.scheduled_end_date,
                "duration_minutes": b.duration_minutes,
                "duration_hours": b.duration_hours,
                "area": b.patient_city,
                "state": b.patient_state,
                "offered_at": n.created_at,
                "package": care_package_staffing.package_marker(db, b),  # one query per package child only
            }, **({"recurrence": b.recurrence} if b.recurrence is not None else {})}
            for n, b in rows
            # CG-N: once this caregiver holds one slot of a care package, a sibling slot of the same month is not hers to take
            # (accept refuses it with package_slot_already_held), so it leaves her New Request list. Read only: no lock taken.
            if not (b.package_slot_id is not None and caregiver.id in care_package_staffing.excluded_caregivers(db, b))
        ]

    return {
        "profile_status": caregiver.profile_status,
        "is_available": bool(location and location.is_available),
        "location_updated_at": location.updated_at if location else None,
        "today_visits": [_visit(b, p, db) for b, p in today],
        "upcoming_visits": [_visit(b, p, db) for b, p in upcoming],
        "open_offers": offers,
        "wallet_balance_naira": float(kobo_to_naira(wallet.balance or 0)) if wallet else 0.0,
        "can_author_care_plans": is_care_plan_author(db, caregiver),
        "roles": _granted_roles(db, caregiver),
        "currency": "NGN",
    }
