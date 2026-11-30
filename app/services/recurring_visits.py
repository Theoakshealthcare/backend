"""Create a recurring booking: ONE booking, assigned to ONE caregiver, that holds many scheduled visit days.

Internal service function only (the care-packages slices call it; there is no public route yet). Design:
``docs/plans/2026-11-30-recurring-visits.md``. It flushes the booking and its day rows and never commits or dispatches: the caller
commits, then calls ``dispatch.start_dispatch(db, booking.id)`` exactly as for any paid booking.
"""
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.booking import Booking, BookingStatus, PaymentStatus
from app.services import booking_policy, visit_days
from app.services.booking import BookingService
from app.services.visit_days import RecurrenceError  # noqa: F401  (re-exported for callers)


def create_recurring_booking(
    db: Session, *, patient_id: uuid.UUID, service_type: str, assistance_type: str, recurrence: Dict[str, Any],
    patient_address: Optional[str], patient_latitude: Optional[float], patient_longitude: Optional[float],
    patient_city: str, patient_state: str, booking_for: str,
    total_amount_kobo: int, service_fee_kobo: int, platform_fee_kobo: int, paid: bool,
    channel: str = "app", condition: Optional[str] = None, special_instructions: Optional[str] = None,
    care_recipient_id: Optional[uuid.UUID] = None, earnings_terms: Optional[Dict[str, Any]] = None,
) -> Booking:
    """The money is the caller's: ``service_fee_kobo`` is what the one earning is computed from (a care package sets it to the
    slot's share and ``earnings_terms['visit_share_percent'] = 100``). ``paid`` must be explicit: a package child is paid by its
    order; an unpaid recurring booking has no payment route yet. Raises ``RecurrenceError`` for a bad recipe."""
    recipe = visit_days.normalise(recurrence)
    windows = visit_days.expand(recipe)
    now = datetime.utcnow()
    booking = Booking(
        booking_code=BookingService(db).generate_booking_code(),
        patient_id=patient_id, service_type=service_type, assistance_type=assistance_type, condition=condition,
        duration_minutes=recipe["minutes_per_day"],
        scheduled_date=windows[0].starts_at, scheduled_end_date=windows[0].ends_at,
        patient_address=patient_address, patient_latitude=patient_latitude, patient_longitude=patient_longitude,
        patient_city=patient_city, patient_state=patient_state, special_instructions=special_instructions,
        booking_for=booking_for, channel=channel, care_recipient_id=care_recipient_id,
        earnings_terms=earnings_terms or booking_policy.earnings_snapshot(booking_policy.current(db)),
        total_amount_kobo=total_amount_kobo, service_fee_kobo=service_fee_kobo, platform_fee_kobo=platform_fee_kobo,
        status=BookingStatus.PENDING, payment_status=PaymentStatus.PAID if paid else PaymentStatus.PENDING,
        payment_expires_at=None if paid else now + timedelta(minutes=settings.PAYMENT_LINK_TTL_MINUTES),
        recurrence=recipe,
    )
    db.add(booking)
    db.flush()
    visit_days.create_days(db, booking, windows)
    return booking
