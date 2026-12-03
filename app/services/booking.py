import hmac
import logging
import math
import secrets
import string
from datetime import datetime, timedelta
from typing import List, Dict, Any, Optional, Sequence
from uuid import UUID
from cryptography.fernet import InvalidToken
from sqlalchemy.orm import Session
from sqlalchemy import and_, or_

from app.db.models.booking import (
    Booking, BookingNotification, ChatMessage, BookingNote,
    BookingStatus, PaymentStatus
)
from app.db.models.booking_settings import BookingSettings
from app.db.models.caregiver import Caregiver
from app.db.models.patient import Patient
from app.schemas.booking import BookingCreate, BookingActionRequest, BookingPreviewRequest, BookingPreviewResponse
from app.services import booking_policy, earnings, service_catalog
from app.services.booking_cancellation import flag_refund
from app.services.location import LocationService
from app.services.notification_service import NotificationService
from app.services.onmyway import distance_m as onmyway_distance_m
from app.services.gemini import gemini_service
from app.services.paystack import PaystackService, paystack_email_for
from app.services.pricing import PriceBreakdown, compute_price, service_multiplier
# aliased: `settings` is shadowed by BookingSettings locals in this module's methods
from app.core.config import settings as app_settings
from app.core.money import kobo_to_naira
from app.core.security import decrypt, encrypt

logger = logging.getLogger(__name__)


def _naira(kobo: int) -> float:
    """Kobo -> naira for the (float-typed) response fields. Display only."""
    return float(kobo_to_naira(kobo))


class BookingSettingsNotConfigured(Exception):
    """No ``booking_settings`` row exists, so nothing can be priced (a new environment). The endpoints answer 503 with
    ``detail.code`` ``booking_settings_not_configured``. Still an ``Exception`` with the old message for other callers."""

    def __init__(self) -> None:
        super().__init__("Booking settings not configured.")


def _no_settings() -> BookingSettingsNotConfigured:
    logger.error(
        "booking_settings has no row: pricing is unavailable and bookings cannot be previewed or created. Every new "
        "environment needs its first pricing version (POST /api/v1/booking-settings/ as an admin with pricing.write); "
        "it is never seeded automatically.")
    return BookingSettingsNotConfigured()


class BookingActionForbidden(Exception):
    """The caregiver is not allowed to perform this action on this booking (HTTP 403).

    ``code`` is set only for the actions whose errors already use the ``detail = {code, message}`` convention (today:
    ``arrived``); the others still answer a plain string, which the app reads."""

    def __init__(self, message: str = "", code: Optional[str] = None):
        super().__init__(message)
        self.code = code


LOCATION_FRESH_MINUTES = 5  # a fix older than this is not "where they were when they tapped on my way"


def _minutes_words(minutes: int) -> str:
    if minutes % 60 == 0:
        hours = minutes // 60
        return f"{hours} hour" + ("" if hours == 1 else "s")
    return f"{minutes} minute" + ("" if minutes == 1 else "s")


class BookingStateConflict(Exception):
    """The booking is not in a state that allows this action (HTTP 409). ``code``: see ``BookingActionForbidden``."""

    def __init__(self, message: str = "", code: Optional[str] = None):
        super().__init__(message)
        self.code = code


class BookingArrivalTooEarly(Exception):
    """"I've arrived" before the allowed window (HTTP 422). ``earliest_at`` is the first allowed instant (naive UTC)."""

    def __init__(self, message: str, earliest_at: datetime):
        super().__init__(message)
        self.earliest_at = earliest_at


class BookingVisitCodeError(Exception):
    """The visit code was missing or wrong (HTTP 400), or is locked after too many wrong tries
    (HTTP 423, with ``retry_after`` seconds)."""

    def __init__(self, detail: str, status_code: int, retry_after: Optional[int] = None):
        super().__init__(detail)
        self.detail = detail
        self.status_code = status_code
        self.retry_after = retry_after


def specialization_match(specialization: Optional[str], service_type: str) -> str:
    """How well a caregiver's free-text specialization fits the service: 'exact', 'partial' or 'none'. Every candidate
    already holds the skill (eligibility checks it); this only orders them, in dispatch and in the admin's candidate list."""
    spec = (specialization or "").lower()
    service = service_type.lower()
    if service in spec:
        return "exact"
    if any(keyword in spec for keyword in (service[:4], "general", "all")):
        return "partial"
    return "none"


class BookingService:
    def __init__(self, db: Session):
        self.db = db
        self.location_service = LocationService(db)
        self.paystack_service = PaystackService()

    def generate_booking_code(self) -> str:
        """Generate unique booking code"""
        while True:
            code = ''.join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
            existing = self.db.query(Booking).filter(Booking.booking_code == code).first()
            if not existing:
                return code

    def calculate_booking_preview(self, preview_data: BookingPreviewRequest) -> BookingPreviewResponse:
        """Calculate booking pricing and details for preview without creating booking"""
        
        # Fetch latest booking settings
        settings = self.db.query(BookingSettings).order_by(BookingSettings.created_at.desc(), BookingSettings.id.desc()).first()
        if not settings:
            raise _no_settings()
        # a hidden or unpriced service is refused, never priced at a guess (raises ServiceUnavailable)
        entry = service_catalog.get_bookable(self.db, preview_data.service_type, settings)
        service_catalog.check_duration(entry, preview_data.duration_minutes)  # raises InvalidDuration

        # Price in kobo (single source of truth shared with create_booking)
        multiplier = service_multiplier(settings, preview_data.service_type, channel="app")
        surge_active = bool(settings.surge_pricing and settings.surge_multiplier)
        price = compute_price(
            base_fee_kobo=settings.base_fee_kobo,
            minutes=preview_data.duration_minutes,
            multiplier=multiplier,
            surge_multiplier=settings.surge_multiplier if surge_active else None,
            discount_percent=settings.discount,
            platform_fee_percent=settings.platform_fee_percent,
        )

        # Detailed breakdown (naira, 2dp, for the client)
        pricing_breakdown = {
            "base_calculation": _naira(price.base_calculation_kobo),
            "surge_adjustment": _naira(price.surge_adjustment_kobo),
            "discount_savings": _naira(price.discount_savings_kobo),
            "service_fee_final": _naira(price.service_fee_kobo),
            "platform_fee": _naira(price.platform_fee_kobo),
            "total": _naira(price.total_kobo),
        }

        # Check available caregivers if location provided
        estimated_caregivers = None
        if preview_data.patient_latitude and preview_data.patient_longitude:
            nearby_caregivers = self.location_service.get_nearby_active_caregivers_with_eta(
                preview_data.patient_latitude,
                preview_data.patient_longitude,
                radius_km=app_settings.MATCH_RADIUS_KM,
                service_type=preview_data.service_type
            )
            estimated_caregivers = len(nearby_caregivers) if nearby_caregivers else 0
        
        # Peak hours warning
        current_hour = datetime.now().hour
        peak_hours_warning = None
        if 17 <= current_hour <= 21:  # 5-9 PM peak hours
            peak_hours_warning = "Peak hours (5-9 PM): Higher demand may affect caregiver availability"
        elif settings.surge_pricing and settings.surge_multiplier > 1.0:
            peak_hours_warning = f"Surge pricing active: {int((settings.surge_multiplier - 1) * 100)}% increase due to high demand"
        
        return BookingPreviewResponse(
            service_type=preview_data.service_type,
            duration_minutes=preview_data.duration_minutes,
            duration_hours=preview_data.duration_hours,
            base_fee_per_hour=_naira(settings.base_fee_kobo),
            service_multiplier=multiplier,
            service_fee=_naira(price.service_fee_kobo),
            platform_fee=_naira(price.platform_fee_kobo),
            platform_fee_percent=settings.platform_fee_percent,
            total_amount=_naira(price.total_kobo),
            currency="NGN",
            
            # Pricing factors
            surge_pricing_active=bool(settings.surge_pricing and settings.surge_multiplier > 1.0),
            surge_multiplier=settings.surge_multiplier if settings.surge_pricing else None,
            discount_active=bool(settings.discount and settings.discount > 0),
            discount_percent=settings.discount if settings.discount else None,
            
            # Detailed breakdown
            pricing_breakdown=pricing_breakdown,
            
            # Additional info
            estimated_caregivers_available=estimated_caregivers,
            peak_hours_warning=peak_hours_warning
        )

    def create_booking(self, patient_id: UUID, booking_data: BookingCreate) -> Dict[str, Any]:
        """Create a new booking with payment initiation"""
        booking = self.insert_booking(patient_id, booking_data, commit=True)
        return self.start_payment(
            booking, callback_url=app_settings.PAYMENT_CALLBACK_URL,
            channels=booking_data.channels,
        )

    def insert_booking(
        self,
        patient_id: UUID,
        booking_data: BookingCreate,
        *,
        commit: bool = True,
        locked_price: Optional[PriceBreakdown] = None,
        channel: str = "app",
        booked_by_user_id: Optional[UUID] = None,
        care_recipient_id: Optional[UUID] = None,
        condition_encrypted: Optional[str] = None,
        needs_address_check: bool = False,
    ) -> Booking:
        """Price and insert the booking row. ``commit=False`` only flushes, so a caller (the WhatsApp channel)
        can link it to its quote in the same transaction. ``locked_price`` is a price that was shown to the
        person and has not been recomputed since (WA-FR-20); without it the current settings decide."""

        if locked_price is not None:
            price = locked_price
        else:
            # Fetch latest booking settings
            settings = self.db.query(BookingSettings).order_by(BookingSettings.created_at.desc(), BookingSettings.id.desc()).first()
            if not settings:
                raise _no_settings()
            entry = service_catalog.get_bookable(self.db, booking_data.service_type, settings)  # raises ServiceUnavailable
            service_catalog.check_duration(entry, booking_data.duration_minutes)  # raises InvalidDuration

            # Price in kobo. What we store is exactly what we send to Paystack and what settlement
            # later compares against.
            multiplier = service_multiplier(settings, booking_data.service_type, channel="app")
            price = compute_price(
                base_fee_kobo=settings.base_fee_kobo,
                minutes=booking_data.duration_minutes,
                multiplier=multiplier,
                surge_multiplier=settings.surge_multiplier if settings.surge_pricing else None,
                discount_percent=settings.discount,
                platform_fee_percent=settings.platform_fee_percent,
            )

        scheduled_end = booking_data.scheduled_date + timedelta(minutes=booking_data.duration_minutes)

        # Generate unique payment reference
        booking_code = self.generate_booking_code()
        paystack_reference = f"BKG_{booking_code}_{patient_id.hex[:8]}"

        booking = Booking(
            booking_code=booking_code,
            patient_id=patient_id,
            service_type=booking_data.service_type,
            assistance_type=booking_data.assistance_type,
            condition=booking_data.condition,
            condition_encrypted=condition_encrypted,
            duration_minutes=booking_data.duration_minutes,
            scheduled_date=booking_data.scheduled_date,
            scheduled_end_date=scheduled_end,
            patient_address=booking_data.patient_address,
            patient_latitude=booking_data.patient_latitude,
            patient_longitude=booking_data.patient_longitude,
            patient_city=booking_data.patient_city,
            patient_state=booking_data.patient_state,
            needs_address_check=needs_address_check,
            special_instructions=booking_data.special_instructions,
            booking_for=booking_data.booking_for,
            channel=channel,
            booked_by_user_id=booked_by_user_id,
            care_recipient_id=care_recipient_id,
            earnings_terms=booking_policy.earnings_snapshot(booking_policy.current(self.db)),
            total_amount_kobo=price.total_kobo,
            service_fee_kobo=price.service_fee_kobo,
            platform_fee_kobo=price.platform_fee_kobo,
            paystack_reference=paystack_reference,
            payment_expires_at=datetime.utcnow() + timedelta(minutes=app_settings.PAYMENT_LINK_TTL_MINUTES),
        )

        self.db.add(booking)
        if commit:
            self.db.commit()
            self.db.refresh(booking)
        else:
            self.db.flush()
        return booking

    def initialise_payment(self, booking: Booking, *, callback_url: str,
                           channels: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Ask Paystack to initialise the transaction for the booking's own reference and total. No database writes.
        ``channels`` (already validated by the request schema) limits the checkout page to those methods; it is passed on
        only when given, so a call without it is exactly what it was before channels existed. The amount, currency and
        metadata always come from the booking, never from the client.
        Returns Paystack's answer as ``PaystackService.initialize_transaction`` gives it (``status`` true with
        ``authorization_url`` and ``access_code``, or ``status`` false with ``message``)."""
        patient = self.db.query(Patient).filter(Patient.id == booking.patient_id).first()
        if not patient:
            raise Exception("Patient not found for payment processing.")

        extra = {"channels": list(channels)} if channels else {}
        return self.paystack_service.initialize_transaction(
            email=paystack_email_for(patient),
            amount_kobo=booking.total_amount_kobo,
            reference=booking.paystack_reference,
            callback_url=callback_url,
            metadata={
                "booking_id": str(booking.id),
                "patient_id": str(booking.patient_id),
                "service_type": booking.service_type,
                "booking_code": booking.booking_code
            },
            **extra,
        )

    def start_payment(self, booking: Booking, *, callback_url: str,
                      channels: Optional[Sequence[str]] = None) -> Dict[str, Any]:
        """Initialise the Paystack transaction for a booking that was just created."""
        payment_response = self.initialise_payment(booking, callback_url=callback_url, channels=channels)

        if not payment_response.get("status"):
            # If payment initialization fails, mark booking as cancelled
            booking.status = BookingStatus.CANCELLED
            booking.payment_status = PaymentStatus.FAILED
            self.db.commit()
            self.db.refresh(booking)

            return {
                "booking": booking,
                "payment_url": None,
                "payment_error": payment_response.get("message", "Payment initialization failed")
            }

        self.store_payment_link(booking, payment_response)
        return {
            "booking": booking,
            "payment_url": payment_response.get("authorization_url"),
            "access_code": payment_response.get("access_code")
        }

    def store_payment_link(self, booking: Booking, payment_response: Dict[str, Any]) -> None:
        """Keep the link Paystack just gave on the booking, so it can be handed out again: Paystack will not initialise this
        reference a second time. A failure to save never costs the person the link they were just given (the booking is
        then treated like one from before the link was stored)."""
        url, code = payment_response.get("authorization_url"), payment_response.get("access_code")
        if not url or not code:  # Paystack always sends both; a half link is not worth keeping
            return
        try:
            booking.paystack_authorization_url = url
            booking.paystack_access_code = code
            self.db.commit()
            self.db.refresh(booking)
        except Exception:  # noqa: BLE001 - the link in hand matters more than the copy
            self.db.rollback()
            logger.exception("Booking %s: could not store the Paystack payment link", booking.id)

    def smart_caregiver_matching(self, booking: Booking, now: Optional[datetime] = None,
                                 radius_km: Optional[float] = None) -> List[Dict[str, Any]]:
        """Uber-like smart matching algorithm considering multiple factors.

        Eligibility (approved, not suspended, skill for the service type, fresh available
        location, within the radius) is decided in LocationService; this only orders the result.
        """
        
        # Get enhanced caregivers with ETA and scoring
        base_caregivers = self.location_service.get_nearby_active_caregivers_with_eta(
            booking.patient_latitude, booking.patient_longitude,
            radius_km=radius_km if radius_km is not None else app_settings.MATCH_RADIUS_KM,
            service_type=booking.service_type,
            now=now,
        )
        
        if not base_caregivers:
            return []
        
        # Enhanced scoring with additional factors
        scored_caregivers = []
        
        for caregiver in base_caregivers:
            # Start with base match score from location service
            score = caregiver.get('match_score', 100)
            
            # Time-based bonus (better availability during certain hours)
            current_hour = datetime.now().hour
            if 8 <= current_hour <= 20:  # Regular working hours
                score += 10
            elif 6 <= current_hour <= 22:  # Extended hours
                score += 5
            
            # Service type specialization bonus
            match = specialization_match(caregiver.get('specialization'), booking.service_type)
            if match == "exact":
                score += 20  # Perfect match
            elif match == "partial":
                score += 10  # Partial match
            
            # Urgency factor (for future implementation)
            # if booking has urgent flag, prioritize closer caregivers more heavily
            
            # Recent activity bonus (caregivers who updated location recently)
            if caregiver.get('last_location_update'):
                # This would need to be calculated in the location service
                pass
            
            # Update caregiver with final score
            caregiver_copy = caregiver.copy()
            caregiver_copy['final_match_score'] = round(score, 2)
            scored_caregivers.append(caregiver_copy)
        
        # Sort by final match score (highest first)
        scored_caregivers.sort(key=lambda x: x['final_match_score'], reverse=True)
        
        return scored_caregivers

    def get_booking_demand_surge_multiplier(self, patient_city: str, service_type: str) -> float:
        """Calculate surge pricing multiplier based on current demand (Uber-like)"""
        
        # Check recent bookings in the area (last 2 hours)
        recent_bookings = self.db.query(Booking).filter(
            and_(
                Booking.patient_city == patient_city,
                Booking.service_type == service_type,
                Booking.created_at >= datetime.utcnow() - timedelta(hours=2)
            )
        ).count()
        
        # Check available caregivers in the area
        available_caregivers = len(self.location_service.find_nearby_caregivers(
            # We would need patient coordinates here - this is simplified
            0, 0,  # Placeholder coordinates
            radius_km=15,
            service_type=service_type
        ))
        
        if available_caregivers == 0:
            return 2.5  # Maximum surge when no caregivers available
        
        # Calculate demand-to-supply ratio
        demand_ratio = recent_bookings / max(1, available_caregivers)
        
        # Surge multiplier based on demand ratio
        if demand_ratio > 4:
            return 2.5  # 2.5x surge (very high demand)
        elif demand_ratio > 3:
            return 2.0  # 2x surge
        elif demand_ratio > 2:
            return 1.5  # 1.5x surge
        elif demand_ratio > 1:
            return 1.25  # 1.25x surge
        else:
            return 1.0  # No surge

    def _check_visit_code(self, booking: Booking, code: Optional[str]) -> None:
        """Verify the visit code for `start`, under the booking row lock the caller holds.

        A wrong guess is counted and saved *before* raising (the caller rolls back on errors, which
        would otherwise throw the counter away). Three wrong guesses lock the code for
        VISIT_CODE_LOCK_MINUTES; while locked even the right code is refused and nothing is counted.
        """
        now = datetime.utcnow()
        if booking.visit_code_enc is None:
            # accepted before codes existed: fail closed rather than skip the check
            raise BookingStateConflict("This booking has no visit code. Contact support")
        locked_until = booking.visit_code_locked_until
        if locked_until is not None and locked_until > now:
            raise self._locked_error(locked_until, now)
        if not code:
            raise BookingVisitCodeError("A visit code is required to start the visit", status_code=400)
        try:
            expected = decrypt(booking.visit_code_enc)
        except InvalidToken:
            logger.error("Booking %s: visit code cannot be decrypted (encryption key rotated away?)", booking.id)
            raise BookingStateConflict("This booking has no visit code. Contact support")
        if hmac.compare_digest(expected.encode(), code.encode()):
            return

        attempts = (booking.visit_code_failed_attempts or 0) + 1
        if attempts >= app_settings.VISIT_CODE_MAX_ATTEMPTS:
            booking.visit_code_failed_attempts = 0
            booking.visit_code_locked_until = now + timedelta(minutes=app_settings.VISIT_CODE_LOCK_MINUTES)
            error: BookingVisitCodeError = self._locked_error(booking.visit_code_locked_until, now)
        else:
            booking.visit_code_failed_attempts = attempts
            left = app_settings.VISIT_CODE_MAX_ATTEMPTS - attempts
            error = BookingVisitCodeError(
                f"Incorrect visit code. {left} attempt{'s' if left != 1 else ''} left before the code is locked",
                status_code=400,
            )
        self.db.commit()
        logger.warning("Booking %s: wrong visit code (attempt %d)", booking.id, attempts)
        raise error

    @staticmethod
    def _locked_error(locked_until: datetime, now: datetime) -> "BookingVisitCodeError":
        seconds = max(1, math.ceil((locked_until - now).total_seconds()))
        minutes = max(1, math.ceil(seconds / 60))
        return BookingVisitCodeError(
            f"Too many incorrect attempts. The visit code is locked for {minutes} minute{'s' if minutes != 1 else ''}",
            status_code=423, retry_after=seconds,
        )

    def _remember_on_my_way(self, booking: Booking, caregiver_id: UUID) -> None:
        """When the caregiver tapped, and how far from the patient they were, so a late cancellation can later tell
        whether they really set out (app/services/onmyway.py). No fix on record: no distance, so no compensation."""
        booking.on_my_way_at = datetime.utcnow()
        booking.on_my_way_distance_m = None
        fix = self.location_service.get_caregiver_location(str(caregiver_id))
        # A fix from long ago says nothing about where they are now; pings are client-reported, so this is best-effort.
        fresh = fix is not None and getattr(fix, "updated_at", None) is not None and (
            booking.on_my_way_at - fix.updated_at) <= timedelta(minutes=LOCATION_FRESH_MINUTES)
        if fresh and booking.patient_latitude is not None and booking.patient_longitude is not None:
            booking.on_my_way_distance_m = int(round(onmyway_distance_m(
                fix.latitude, fix.longitude, booking.patient_latitude, booking.patient_longitude)))

    def _after_caregiver_cancel(self, booking: Booking) -> None:
        """WA-FR-37, for a visit that had already *started* (a drop-out before that never gets here from WhatsApp: it is
        reopened for a replacement, see app/services/dropout.py). A paid booking is flagged for a refund and queued for
        approval: a WhatsApp one with the amount left to a person when the visit had started, an app one in full (RF-D8, it
        used to be left unrefunded). The WhatsApp booker is told in the same transaction."""
        paid = booking.payment_status == PaymentStatus.PAID
        if booking.channel != "whatsapp":
            if paid:
                flag_refund(booking, "caregiver_cancelled", int(booking.total_amount_kobo))
            NotificationService(self.db).cancelled_by_caregiver(booking)  # an app booker hears it in the app
            return
        if paid:
            started = booking.actual_start_time is not None
            flag_refund(booking, "caregiver_cancelled", None if started else int(booking.total_amount_kobo))  # kept for safety
        NotificationService(self.db).cancelled_by_caregiver(booking)

    def apply_caregiver_dropout(self, booking: Booking, caregiver_id: UUID, offers: List[Dict[str, Any]]) -> None:
        """The caregiver is out of this booking: reopen it for a replacement (paid WhatsApp booking, before the visit
        started) or cancel it as it always was. No time-window rule here: the caregiver-facing cancel enforces that
        before calling this, while an internal or admin-initiated drop-out (and a late one, which goes to the family's
        choice) comes straight here. Caller holds the booking lock and owns the transaction."""
        from app.services import dropout
        before_visit = booking.status in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE)
        if booking.recurrence is not None and before_visit:
            # A series under way: the remaining days are offered to someone else (visit_days.reopen_for_replacement), whatever
            # the channel; a day in progress was refused earlier by visit_days.pre_action.
            from app.services import visit_days
            visit_days.reopen_for_replacement(self.db, booking, caregiver_id, datetime.utcnow(), offers)
            return
        if booking.package_visit_id is not None and before_visit:
            # A specialist or add-on visit of a care package: the SAME booking is offered to others (never a cancel and a refund; the
            # order owns the money), whatever the channel.
            from app.services import care_package_visits  # local: it imports the dispatch module, which imports this one
            care_package_visits.reopen_for_replacement(self.db, booking, caregiver_id, datetime.utcnow(), offers)
            return
        reopened = before_visit and dropout.on_caregiver_cancel(
            self.db, booking, caregiver_id, booking.status, datetime.utcnow(), offers)
        if not reopened:
            booking.status = BookingStatus.CANCELLED
            booking.cancel_reason = "caregiver_cancelled"
            self._after_caregiver_cancel(booking)

    def handle_booking_action(self, booking_id: UUID, caregiver_id: UUID,
                            action_data: BookingActionRequest, now: Optional[datetime] = None) -> Booking:
        """Handle a caregiver action on a booking.

        Raises BookingActionForbidden (403) when this caregiver may not act on the booking,
        BookingStateConflict (409) when the booking is not in a state that allows the action,
        BookingArrivalTooEarly (422) when "arrived" is sent before the allowed window,
        ValueError (404) when the booking does not exist.

        ``now`` (naive UTC) is injectable so the arrival window can be tested at exact instants; it defaults to the clock.
        """
        action = action_data.action

        # Row lock: concurrent accepts serialise here, so exactly one sees PENDING.
        # populate_existing makes sure we read the locked row, not a stale identity-map copy.
        booking = (
            self.db.query(Booking)
            .filter(Booking.id == booking_id)
            .with_for_update()
            .populate_existing()
            .first()
        )
        if not booking:
            raise ValueError("Booking not found")

        offers: List[Dict[str, Any]] = []  # job-offer pushes owed by a drop-out re-dispatch: sent after the commit
        try:
            notification = self.db.query(BookingNotification).filter(
                and_(
                    BookingNotification.booking_id == booking_id,
                    BookingNotification.caregiver_id == caregiver_id,
                    BookingNotification.notification_type == "new_booking",  # the offer, never an informational notice row
                )
            ).first()
            is_assigned = booking.caregiver_id == caregiver_id

            if action == "accept":
                # FOR SHARE, taken after the booking lock (suspend never locks bookings, so no cycle):
                # it waits for an in-flight suspend and blocks a new one until this commits, so an
                # accepted booking always appears in suspend's affected_bookings.
                caregiver_row = (
                    self.db.query(Caregiver)
                    .filter(Caregiver.id == caregiver_id)
                    .with_for_update(read=True)
                    .populate_existing()
                    .first()
                )
                if caregiver_row is None or caregiver_row.profile_status != "approved":
                    # e.g. suspended after the offer was sent
                    raise BookingActionForbidden("Your account is not approved to accept bookings")
                if notification is None:
                    raise BookingActionForbidden("You were not offered this booking")
                from app.services import dropout  # local: dropout -> dispatch -> this module
                if dropout.has_dropped(self.db, booking.id, caregiver_id):
                    raise BookingActionForbidden("You cancelled this booking")
                # A decline is final (owner rule 2026-11-07): the app hides Accept for a declined offer, and the server
                # refuses it too. Nothing is touched (no dropout, no earnings). A fresh offer (admin re-offer or a
                # re-dispatch wave) resets the response to None, so it is a new offer, not this one.
                if self.db.query(BookingNotification.id).filter(
                        BookingNotification.booking_id == booking_id,
                        BookingNotification.caregiver_id == caregiver_id,
                        BookingNotification.response == "declined").first() is not None:
                    raise BookingActionForbidden("You declined this offer")
                # The patient moved the visit after this offer was made (booking_reschedule): the offer is for the old time.
                # It is only valid again if the new wave re-offered it (which resets the response).
                if notification.response == "rescheduled":
                    raise BookingActionForbidden(
                        "This visit was rescheduled. Open it again to see the new time, if it is offered to you.")
                if booking.status != BookingStatus.PENDING or booking.caregiver_id is not None:
                    raise BookingStateConflict("Booking is no longer available")
                if booking.payment_status != PaymentStatus.PAID:
                    raise BookingStateConflict("Booking has not been paid for")
                if booking.is_package_child:
                    from app.services import care_package_staffing  # local: it imports the dispatch module, which imports this one
                    if care_package_staffing.holds_another_slot(self.db, booking, caregiver_id):
                        raise BookingActionForbidden("You already hold another slot of this care package",
                                                     code="package_slot_already_held")
                    if care_package_staffing.lacks_skill(self.db, booking, caregiver_id):  # the skill was removed after the offer
                        raise BookingActionForbidden("You no longer hold the skill this care package slot needs",
                                                     code="package_skill_missing")

                booking.caregiver_id = caregiver_id
                booking.status = BookingStatus.ACCEPTED
                # Allowed from any dispatch state: an offer from an earlier wave stays valid, and so
                # does one from a booking already escalated to 'unmatched'.
                booking.dispatch_state = "matched"
                dropout.clear_on_assignment(booking)  # a replacement was found: no drop-out is in progress any more
                booking.visit_code_enc = encrypt(f"{secrets.randbelow(10_000):04d}")
                booking.visit_code_failed_attempts = 0
                booking.visit_code_locked_until = None
                if booking.recurrence is not None:
                    from app.services import visit_days  # local: visit_days imports this module
                    visit_days.on_assigned(self.db, booking)  # the current day adopts the code; the mirror is set
                NotificationService(self.db).caregiver_accepted(booking)  # same transaction: who is coming + the code
                notification.response = "accept"
                notification.response_at = datetime.utcnow()

                # Mark other notifications as declined
                other_notifications = self.db.query(BookingNotification).filter(
                    and_(
                        BookingNotification.booking_id == booking_id,
                        BookingNotification.caregiver_id != caregiver_id
                    )
                ).all()
                for notif in other_notifications:
                    notif.response = "auto_declined"
                    notif.response_at = datetime.utcnow()

            elif action == "decline":
                if notification is None:
                    raise BookingActionForbidden("You were not offered this booking")
                notification.response = "declined"
                notification.response_at = datetime.utcnow()

            else:  # start / complete / cancel: assigned caregiver only
                if not is_assigned:
                    raise BookingActionForbidden("This booking is not assigned to you",
                                                 code="booking_not_assigned" if action == "arrived" else None)
                if action in ("on_my_way", "arrived", "start"):
                    # A suspended caregiver may still finish a visit already under way (they're with
                    # the patient), but must not set out for or begin a new one.
                    status_row = (
                        self.db.query(Caregiver.profile_status)
                        .filter(Caregiver.id == caregiver_id)
                        .with_for_update(read=True)
                        .scalar()
                    )
                    if status_row != "approved":
                        raise BookingActionForbidden("Your account is not approved to start visits",
                                                     code="caregiver_not_approved" if action == "arrived" else None)

                visit_day_row = None
                if booking.recurrence is not None and action in ("on_my_way", "arrived", "start", "complete", "cancel"):
                    # A recurring booking: these act on its CURRENT visit day (the booking mirrors it). ``visit_day`` is a
                    # staleness guard; it never selects another day. See app/services/visit_days.py.
                    from app.services import visit_days
                    visit_day_row = visit_days.pre_action(self.db, booking, action, action_data.visit_day,
                                                          now or datetime.utcnow())

                if action == "on_my_way":
                    if booking.status != BookingStatus.ACCEPTED:
                        raise BookingStateConflict("Only an accepted booking can be marked on the way")
                    from app.services import booking_policy
                    window = booking_policy.current(self.db).onmyway_compensation_window_minutes
                    if datetime.utcnow() < booking.scheduled_date - timedelta(minutes=window):
                        raise BookingStateConflict(
                            f"You can mark yourself on the way from {_minutes_words(window)} before the visit")
                    booking.status = BookingStatus.EN_ROUTE
                    self._remember_on_my_way(booking, caregiver_id)
                    NotificationService(self.db).caregiver_on_the_way(booking)
                    if visit_day_row is not None:
                        visit_days.record_flow(visit_day_row, booking, action, datetime.utcnow())
                elif action == "arrived":
                    # "I've arrived": the caregiver is at the door. Optional like on_my_way (the visit still starts with the
                    # visit code), allowed from accepted or en_route, and a repeat is a no-op (the first tap's time is kept
                    # and the family is told once: the notification is keyed by the assignment too).
                    if booking.status not in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE):
                        raise BookingStateConflict("Only an accepted booking can be marked as arrived",
                                                   code="booking_not_arrivable")
                    if booking.arrived_at is None:
                        # Not before ARRIVAL_EARLIEST_MINUTES_BEFORE the start (owner rule 2026-11-08: 60). A repeat tap
                        # (arrived_at already set) is a no-op and never reaches this check. After the start time it is
                        # allowed until the visit starts, by the status rule above.
                        arrival_now = now or datetime.utcnow()
                        window = app_settings.ARRIVAL_EARLIEST_MINUTES_BEFORE
                        earliest = booking.scheduled_date - timedelta(minutes=window)
                        if arrival_now < earliest:
                            raise BookingArrivalTooEarly(
                                f"You can mark yourself as arrived from {window} minutes before the visit starts.", earliest)
                        booking.arrived_at = arrival_now
                        NotificationService(self.db).caregiver_arrived(booking)
                        if visit_day_row is not None:
                            visit_days.record_flow(visit_day_row, booking, action, arrival_now)
                elif action == "start":
                    # on_my_way is optional: a caregiver who never pressed it can still start.
                    if booking.status not in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE):
                        raise BookingStateConflict("Only an accepted booking can be started")
                    self._check_visit_code(booking, action_data.visit_code)
                    booking.status = BookingStatus.IN_PROGRESS
                    booking.actual_start_time = datetime.utcnow()
                    booking.visit_code_failed_attempts = 0
                    booking.visit_code_locked_until = None
                    if visit_day_row is not None:
                        visit_days.record_flow(visit_day_row, booking, action, booking.actual_start_time)
                        NotificationService(self.db).visit_started(booking, day_key=f"d{visit_day_row.day_index}")
                    else:
                        NotificationService(self.db).visit_started(booking)
                elif action == "complete":
                    if booking.status != BookingStatus.IN_PROGRESS:
                        raise BookingStateConflict("Only a booking in progress can be completed")
                    if visit_day_row is not None:
                        # One day of a series: close the day; the booking returns to accepted for the next open day, or the series
                        # closes (and is credited once). See visit_days.complete_day.
                        visit_days.complete_day(self.db, booking, visit_day_row, datetime.utcnow())
                    else:
                        booking.status = BookingStatus.COMPLETED
                        booking.actual_end_time = datetime.utcnow()
                        earnings.credit_visit(self.db, booking, booking.actual_end_time,
                                              check_short_visit=True)  # same transaction, under the lock
                        from app.services import booking_reschedule  # local: it imports this module
                        booking_reschedule.queue_credit_refund(self.db, booking)  # a lower price after a reschedule: owed back
                        NotificationService(self.db).visit_completed(booking)
                elif action == "cancel":
                    if booking.status not in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS):
                        raise BookingStateConflict("This booking can no longer be cancelled")
                    from app.services import booking_policy
                    if booking.channel == "whatsapp":
                        # The family is relying on this visit: the app lets a caregiver drop it only while it is still
                        # ACCEPTED and further out than the re-dispatch lead (same whole-minute floor and naive-UTC
                        # clock as dropout.on_caregiver_cancel, so "allowed" always means "a replacement is searched
                        # for"). Later, or once under way, they contact support, who reassign or cancel from the admin.
                        lead = booking_policy.current(self.db).dropout_redispatch_min_lead_minutes
                        minutes = int((booking.scheduled_date - datetime.utcnow()).total_seconds() // 60)
                        if booking.status != BookingStatus.ACCEPTED or minutes <= lead:
                            raise BookingStateConflict(
                                "It's too close to the visit to cancel in the app. Please contact support.")
                    self.apply_caregiver_dropout(booking, caregiver_id, offers)

            self.db.commit()
        except Exception:
            self.db.rollback()  # also releases the row lock
            raise

        if offers:
            from app.services import dispatch  # local: dispatch imports this module
            dispatch.push_offers(self.db, offers)  # after the commit: never an HTTP call under the lock

        self.db.refresh(booking)
        return booking

    def get_caregiver_bookings(self, caregiver_id: UUID, status: str = None) -> List[Booking]:
        """Get bookings for a caregiver"""
        query = self.db.query(Booking).filter(Booking.caregiver_id == caregiver_id)
        
        if status == "new_requests":
            # Get bookings where caregiver has pending notifications
            notifications = self.db.query(BookingNotification).filter(
                and_(
                    BookingNotification.caregiver_id == caregiver_id,
                    BookingNotification.response.is_(None)
                )
            ).all()
            booking_ids = [n.booking_id for n in notifications]
            query = self.db.query(Booking).filter(Booking.id.in_(booking_ids))
            from app.services import care_package_staffing  # local: it imports the dispatch module, which imports this one
            # CG-N (sim pass 2, M-1): a slot of a package month in which she already holds another slot is no offer she can take
            return [b for b in query.order_by(Booking.created_at.desc()).all()
                    if not care_package_staffing.is_held_slot_sibling(self.db, b, caregiver_id)]

        elif status:
            query = query.filter(Booking.status == status)
        
        return query.order_by(Booking.created_at.desc()).all()

    def get_booking_notifications(self, caregiver_id: UUID, unread_only: bool = False) -> List[BookingNotification]:
        """Get notifications for a caregiver"""
        query = self.db.query(BookingNotification).filter(
            BookingNotification.caregiver_id == caregiver_id
        )
        
        if unread_only:
            query = query.filter(BookingNotification.is_read == False)

        from app.services import care_package_staffing  # local: it imports the dispatch module, which imports this one
        # CG-N (sim pass 2, M-1): an unanswered offer of a sibling slot is dropped; answered ones stay as history
        return [n for n in query.order_by(BookingNotification.created_at.desc()).all()
                if n.response is not None or not care_package_staffing.is_held_slot_sibling(self.db, n.booking, caregiver_id)]

    def send_chat_message(self, booking_id: UUID, sender_id: UUID, message: str) -> ChatMessage:
        """Send a chat message"""
        chat_message = ChatMessage(
            booking_id=booking_id,
            sender_id=sender_id,
            message=message
        )
        
        self.db.add(chat_message)
        self.db.commit()
        self.db.refresh(chat_message)
        return chat_message

    def get_chat_messages(self, booking_id: UUID) -> List[ChatMessage]:
        """Get chat messages for a booking"""
        return self.db.query(ChatMessage).filter(
            ChatMessage.booking_id == booking_id
        ).order_by(ChatMessage.created_at.asc()).all()

    async def create_booking_note(self, booking_id: UUID, caregiver_id: UUID, 
                                title: str, content: str = None, 
                                audio_transcript: str = None, client_entry_id: UUID = None,
                                client_created_at: datetime = None, addendum_to_id: UUID = None) -> BookingNote:
        """Create a booking note with AI analysis"""
        
        # Get booking details for context
        booking = self.db.query(Booking).filter(Booking.id == booking_id).first()
        
        note = BookingNote(
            booking_id=booking_id,
            caregiver_id=caregiver_id,
            title=title,
            content=content,
            audio_transcript=audio_transcript,
            client_entry_id=client_entry_id,
            client_created_at=client_created_at,
            addendum_to_id=addendum_to_id,
        )
        
        # If we have audio transcript, analyze it with AI
        if audio_transcript and booking:
            patient_info = {
                'service_type': booking.service_type,
                'assistance_type': booking.assistance_type,
                'condition': booking.condition,
                'special_instructions': booking.special_instructions
            }
            
            ai_analysis = await gemini_service.transcribe_and_analyze_audio(
                audio_transcript, patient_info
            )
            
            note.ai_summary = ai_analysis.get('summary')
            note.ai_keywords = ai_analysis.get('keywords')
            note.ai_recommendations = '\n'.join(ai_analysis.get('recommendations', []))
        
        self.db.add(note)
        self.db.commit()
        self.db.refresh(note)
        return note

    def get_booking_notes(self, booking_id: UUID) -> List[BookingNote]:
        """Get notes for a booking"""
        return self.db.query(BookingNote).filter(
            BookingNote.booking_id == booking_id
        ).order_by(BookingNote.created_at.desc()).all()
