import logging
from datetime import datetime
from typing import Any, List, Optional, Union
from uuid import UUID

from cryptography.fernet import InvalidToken
from fastapi import APIRouter, BackgroundTasks, Body, Depends, Header, HTTPException, Query, Response, status, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketDisconnected
from sqlalchemy import and_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db, get_current_caregiver, get_current_patient, get_user_or_admin, is_admin, require_permission, authenticate_websocket
from app.core.money import kobo_to_naira
from app.core.security import decrypt
from app.db.models.admin import AdminUser
from app.db.models.booking import Booking, BookingNote, BookingStatus, PaymentStatus, CaregiverLocation
from app.db.models.caregiver import Caregiver
from app.db.models.patient import Patient
from app.db.models.user import User
from app.schemas.service_catalog import BookableServiceOut, BookableServicesOut
from app.schemas.booking import (
    BookingCreate, BookingResponse, BookingActionRequest, CaregiverActionResponse,
    BookingPreviewRequest, BookingPreviewResponse,
    CaregiverLocationUpdate, CaregiverLocationResponse,
    ChatMessageCreate, ChatMessageResponse,
    BookingNoteCreate, BookingNoteResponse,
    BookingNotificationResponse,
    LiveTrackingResponse,
    CancelBookingRequest, CancelBookingResponse, CancelTermsResponse, PaymentLinkRequest, PaymentLinkResponse,
    RescheduleRequest, RescheduleResponse, RescheduleTermsResponse,
)
from app.services.booking import (
    BookingActionForbidden, BookingArrivalTooEarly, BookingService, BookingSettingsNotConfigured, BookingStateConflict, BookingVisitCodeError,
)
from app.services import booking_payment_link, booking_policy, booking_reschedule, care_package_staffing, earnings, offline_entries, patient_booking_cancel, visit_days, visit_windows
from app.services import service_catalog
from app.services.chat_push import push_new_message
from app.services.voice_notes.errors import not_found as voice_not_found
from app.services.booking_payment import SettleOutcome, settle_booking_payment
from app.services.location import LocationService
from app.services.websocket_manager import websocket_manager
from app.services.paystack import PaystackService

log = logging.getLogger(__name__)

router = APIRouter()


def _settings_not_configured() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail={"code": "booking_settings_not_configured",
                "message": "Pricing is not available right now. Please try again later."},
    )


def _service_unavailable() -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        detail={"code": "service_unavailable",
                "message": "This service is not available right now. Please choose another service."},
    )


def _invalid_duration(exc: service_catalog.InvalidDuration) -> HTTPException:
    return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=exc.detail())


def get_booking_service(db: Session = Depends(get_db)) -> BookingService:
    return BookingService(db)


def get_location_service(db: Session = Depends(get_db)) -> LocationService:
    return LocationService(db)


def redact_offer(booking_dict: dict) -> dict:
    """What a caregiver sees of a job they've been offered but don't hold: the job, not the patient.

    No patient identity or contact, no exact address, no clinical notes; the location is rounded
    to ~1 km so distance and area still work. Full details appear once they are the assigned
    caregiver (after accepting).
    """
    booking_dict["patient_details"] = None
    # Nor who took it: another caregiver's identity and live location are not theirs to see.
    booking_dict["caregiver_details"] = None
    booking_dict["caregiver_id"] = None
    booking_dict["condition"] = None
    booking_dict["special_instructions"] = None
    # Who booked, and for whom (WhatsApp bookings), is identity too.
    booking_dict["booked_by_user_id"] = None
    booking_dict["care_recipient_id"] = None
    booking_dict["arrived_at"] = None
    booking_dict["patient_address"] = f"{booking_dict.get('patient_city')}, {booking_dict.get('patient_state')}"
    for key in ("patient_latitude", "patient_longitude"):
        if booking_dict.get(key) is not None:
            booking_dict[key] = round(booking_dict[key], 2)
    return booking_dict


EARNING_SHOWN_FOR = (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS, BookingStatus.COMPLETED)


def attach_caregiver_earning(booking_dict: dict, booking: Booking, caregiver_id: Optional[UUID]) -> dict:
    """Add what the caregiver earns for this visit to a view that belongs to the booking's assigned caregiver. Never called
    for patients, admins or a caregiver who only holds an offer."""
    if caregiver_id is None or booking.caregiver_id != caregiver_id or booking.status not in EARNING_SHOWN_FOR:
        return booking_dict
    kobo = earnings.snapshot_visit_earning_kobo(booking)
    booking_dict["caregiver_earning"] = float(kobo_to_naira(kobo)) if kobo is not None else None
    return booking_dict


def attach_notes_window(booking_dict: dict, booking: Booking, caregiver: Optional[Caregiver]) -> dict:
    """Add the visit-note window (the voice-note rules, shared with typed notes) to a view that belongs to the booking's assigned
    caregiver. Never called for patients, admins or a caregiver who only holds an offer."""
    if caregiver is None or booking.caregiver_id != caregiver.id:
        return booking_dict
    window = visit_windows.notes_window(caregiver, booking, datetime.utcnow())
    booking_dict["notes_open"] = window.open
    booking_dict["notes_closes_at"] = window.closes_at
    booking_dict["notes_readable_until"] = visit_windows.notes_readable_until(booking)
    return booking_dict


def attach_visit_start(booking_dict: dict, booking: Booking, caregiver_id: Optional[UUID], db: Session) -> dict:
    """Add when the visit really started (``actual_start_time``, top level and, for a series, inside ``visit_day``) to a view that
    belongs to the booking's assigned caregiver: the app times clock-out from it and warns before a short visit's pay is held, also
    after a reload. The values are ``visit_days.start_stamps`` (the columns the short-visit hold reads). Never called for patients,
    admins or a caregiver who only holds an offer: theirs stay null (top level) and absent (``visit_day``)."""
    if caregiver_id is None or booking.caregiver_id != caregiver_id:
        return booking_dict
    top, day = visit_days.start_stamps(db, booking)
    booking_dict["actual_start_time"] = top
    if booking_dict.get("visit_day") is not None:
        booking_dict["visit_day"] = {**booking_dict["visit_day"], "actual_start_time": day}
    return booking_dict


def hide_package_money(enriched: dict, booking: Booking) -> dict:
    """A care package child's amounts are the caregiver's share of the package month, not a price the patient paid (the ORDER is what
    they paid): the patient's own views must not show them, or the provider pay split leaks. Caregiver and admin views are untouched."""
    if booking.is_package_child:
        for key in ("total_amount", "service_fee", "platform_fee"):
            enriched[key] = 0.0
        for key in ("total_amount_kobo", "service_fee_kobo", "platform_fee_kobo"):
            if key in enriched:
                enriched[key] = 0
    return enriched


def enrich_booking_with_details(
    booking: Booking, db: Session, viewer_caregiver_id: Optional[UUID] = None
) -> dict:
    """Helper function to enrich booking with patient and caregiver details.

    Pass ``viewer_caregiver_id`` when a caregiver is viewing: unless they are the booking's
    assigned caregiver, the result is redacted to an offer view (see ``redact_offer``).
    """
    booking_dict = booking.__dict__.copy()
    booking_dict.pop("_sa_instance_state", None)
    # The visit code never leaves through this helper (the action endpoint returns this dict as-is,
    # without a response model to filter it). The patient-facing GET adds the plain code explicitly.
    for secret in ("visit_code_enc", "visit_code_failed_attempts", "visit_code_locked_until",
                   "paystack_authorization_url", "paystack_access_code", "cancel_note"):
        booking_dict.pop(secret, None)
    booking_dict["visit_code"] = None
    booking_dict["duration_hours"] = booking.duration_hours  # derived from duration_minutes (not a column any more)
    booking_dict["caregiver_earning"] = None  # only the assigned caregiver's own views add it (attach_caregiver_earning)
    booking_dict["actual_start_time"] = None  # likewise (attach_visit_start): the column is a series' PREVIOUS day after a day closes
    # What the booker paid to cancel and the refund's state belong to the booker only: the patient views add them back
    # (patient_booking_cancel.attach_cancel_info); caregivers and admins never get them from here.
    booking_dict["cancel_fee_tier"] = None
    booking_dict["cancel_fee"] = None
    booking_dict["refund"] = None
    booking_dict["reschedule_count"] = None  # the booker's own views add the three reschedule fields (booking_reschedule.attach_reschedule_info)
    booking_dict["can_reschedule"] = None
    booking_dict["reschedules_left"] = None
    # A recurring booking only (a query for it alone): the current visit day and counts. ``recurrence`` is already a column.
    booking_dict["visit_day"] = visit_days.summary(db, booking) if booking.recurrence is not None else None
    # A care package child only (a query for it alone): which slot of which month it is. Safe for every viewer, an offer included.
    booking_dict["package"] = care_package_staffing.package_marker(db, booking)
    chat = visit_windows.chat_window(booking, datetime.utcnow())
    booking_dict["chat_open"] = chat.open
    booking_dict["chat_closes_at"] = chat.closes_at
    # The notes_* fields belong to the assigned caregiver's own views only (attach_notes_window); elsewhere they stay null.
    # A WhatsApp booking keeps the condition encrypted; the ciphertext never leaves, the plain text goes only to
    # whoever may see the condition (redact_offer below removes it for caregivers who only hold an offer).
    condition_cipher = booking_dict.pop("condition_encrypted", None)
    if condition_cipher and not booking_dict.get("condition"):
        try:
            booking_dict["condition"] = decrypt(condition_cipher)
        except InvalidToken:
            log.error("Booking %s: condition cannot be decrypted", booking.id)
    # Money is stored as kobo; responses keep the naira field names mobile clients already use.
    booking_dict["total_amount"] = booking.total_amount
    booking_dict["service_fee"] = booking.service_fee
    booking_dict["platform_fee"] = booking.platform_fee

    # Add patient details
    patient = db.query(Patient).filter(Patient.id == booking.patient_id).first()
    if patient:
        patient_details = {
            'patient_id': patient.id,
            'full_name': patient.full_name,
            'phone_number': patient.phone_number,
            'profile_image_url': patient.user.profile_image_url if patient.user else None,
            'emergency_contact_name': patient.emergency_contact_name,
            'emergency_contact_phone': patient.emergency_contact_phone
        }
        booking_dict['patient_details'] = patient_details
    
    # Add caregiver details if caregiver is assigned
    if booking.caregiver_id:
        caregiver = db.query(Caregiver).filter(
            Caregiver.id == booking.caregiver_id
        ).first()
        
        # Get caregiver's current location
        caregiver_location = db.query(CaregiverLocation).filter(
            CaregiverLocation.caregiver_id == booking.caregiver_id
        ).first()
        
        if caregiver:
            caregiver_details = {
                'caregiver_id': caregiver.id,
                'full_name': caregiver.full_name,
                'specialization': caregiver.specialization,
                'profile_image_url': caregiver.user.profile_image_url if caregiver.user else None,
                'current_latitude': caregiver_location.latitude if caregiver_location else None,
                'current_longitude': caregiver_location.longitude if caregiver_location else None,
                'is_online': caregiver_location.is_active if caregiver_location else False,
                'last_location_update': caregiver_location.updated_at if caregiver_location else None,
                'distance_from_patient': None,
                'estimated_arrival_time': None
            }
            
            # Calculate distance and ETA if both locations are available
            if (caregiver_location and booking.patient_latitude and booking.patient_longitude):
                from app.services.location import LocationService
                location_service = LocationService(db)
                
                distance = location_service.calculate_distance(
                    booking.patient_latitude, booking.patient_longitude,
                    caregiver_location.latitude, caregiver_location.longitude
                )
                caregiver_details['distance_from_patient'] = round(distance, 2)
                
                # Calculate ETA (assuming 25 km/h average speed in urban areas)
                eta_minutes = max(5, int((distance / 25) * 60))
                caregiver_details['estimated_arrival_time'] = eta_minutes
            
            booking_dict['caregiver_details'] = caregiver_details
    
    if viewer_caregiver_id is not None and booking.caregiver_id != viewer_caregiver_id:
        booking_dict = redact_offer(booking_dict)
    return booking_dict


def ensure_booking_read_access(db: Session, user: Union[User, AdminUser], booking: Booking) -> None:
    """Allow the booking's patient, its assigned caregiver, or an admin; refuse everyone else."""
    if is_admin(user):  # the route already checked bookings.read
        return
    if user.user_type == "patient":
        patient = db.query(Patient).filter(Patient.user_id == user.id).first()
        if patient and booking.patient_id == patient.id:
            return
    elif user.user_type == "caregiver":
        caregiver = db.query(Caregiver).filter(Caregiver.user_id == user.id).first()
        if caregiver and booking.caregiver_id == caregiver.id:
            return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")


# Patient Endpoints
@router.post(
    "/preview",
    response_model=BookingPreviewResponse,
    summary="Get booking price preview",
    description="Calculate booking pricing and availability without creating a booking. Use this to show pricing transparency to patients before they commit to booking.",
    responses={
        200: {
            "description": "Booking preview generated successfully",
            "model": BookingPreviewResponse
        },
        400: {
            "description": "Invalid input data",
            "content": {
                "application/json": {
                    "example": {"detail": "Duration must be between 1 and 24 hours"}
                }
            }
        },
        503: {
            "description": "No pricing version exists yet (a new environment). detail.code is booking_settings_not_configured",
            "content": {
                "application/json": {
                    "example": {"detail": {"code": "booking_settings_not_configured",
                                           "message": "Pricing is not available right now. Please try again later."}}
                }
            }
        }
    },
    tags=["Booking Preview"]
)
def get_booking_preview(
    preview_data: BookingPreviewRequest,
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get booking price preview and availability estimate.
    
    **This endpoint provides:**
    - Detailed pricing breakdown (service fee, platform fee, total)
    - Applied surge pricing and discounts
    - Estimated number of available caregivers (if location provided)
    - Peak hours warnings
    - Service type multipliers
    
    **Use this endpoint to:**
    - Show transparent pricing to patients before booking
    - Update pricing when service type or duration changes
    - Display availability estimates in the UI
    - Warn about surge pricing or peak hours
    
    **Optional location data:**
    - Include patient_latitude and patient_longitude to get caregiver availability estimates
    - Location is not required for basic pricing calculation
    
    **No authentication required** - this is a public pricing endpoint.
    """
    try:
        preview = booking_service.calculate_booking_preview(preview_data)
        return preview
    except BookingSettingsNotConfigured:
        raise _settings_not_configured()
    except service_catalog.ServiceUnavailable:
        raise _service_unavailable()
    except service_catalog.InvalidDuration as exc:
        raise _invalid_duration(exc)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.post(
    "/create", 
    response_model=BookingResponse,
    summary="Create a new booking",
    description="Create a new healthcare service booking. This endpoint allows patients to book various healthcare services including nurses, doctors, physiotherapists, caregivers, and nutritionists.",
    responses={
        200: {
            "description": "Booking created successfully",
            "model": BookingResponse
        },
        404: {
            "description": "Patient profile not found",
            "content": {
                "application/json": {
                    "example": {"detail": "Patient profile not found"}
                }
            }
        },
        500: {
            "description": "Internal server error",
            "content": {
                "application/json": {
                    "example": {"detail": "Error creating booking"}
                }
            }
        },
        422: {"description": "detail.code service_unavailable (the service is not on offer: disabled or unpriced) or "
                             "invalid_duration (the length is not one the service allows; the detail lists the allowed values)"},
        503: {"description": "No pricing version exists yet. detail.code is booking_settings_not_configured"},
    },
    tags=["Patient Bookings"]
)
async def create_booking(
    booking_data: BookingCreate,
    current_user: User = Depends(get_current_patient),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Create a new healthcare service booking.
    
    **Required Fields:**
    - **service_type**: Type of healthcare service (nurse, doctor, physiotherapist, caregiver, nutritionist)
    - **assistance_type**: Specific type of assistance needed
    - **duration_minutes** (or the older **duration_hours**): length of the service; each service's own minimum, step and maximum are in `GET /booking/services` (invalid lengths are `422 invalid_duration`)
    - **scheduled_date**: When the service should be provided (ISO 8601 format)
    - **patient_address**: Full address where service will be provided
    - **patient_latitude**: Latitude coordinate of service location
    - **patient_longitude**: Longitude coordinate of service location
    - **patient_city**: City where service will be provided
    - **patient_state**: State where service will be provided
    - **booking_for**: Who the booking is for
    
    **Optional Fields:**
    - **condition**: Medical condition or specific needs
    - **special_instructions**: Additional instructions for the caregiver
    - **channels**: Which payment methods Paystack's checkout page offers (`["card"]`, `["bank_transfer"]` or both);
      left out, Paystack shows its own default channels. Anything else is a 422. The amount, currency and reference are
      always the server's; no amount or card data is accepted.
    
    **Process:**
    1. Validates patient profile exists
    2. Creates booking with calculated pricing
    3. Notifies nearby available caregivers
    4. Returns booking details with unique booking code
    
    **Authentication:** Requires patient authentication token.
    """
    try:
        # Get patient record
        patient = booking_service.db.query(Patient).filter(
            Patient.user_id == current_user.id
        ).first()
        
        if not patient:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Patient profile not found"
            )
        
        # Create booking with payment initiation
        booking_result = booking_service.create_booking(patient.id, booking_data)
        booking = booking_result["booking"]
        
        # DO NOT notify caregivers yet - wait for payment confirmation
        # Notifications will be sent after successful payment via webhook
        
        # Enrich booking with patient and caregiver details
        enriched_booking = enrich_booking_with_details(booking, booking_service.db)
        
        # Add payment information to response
        enriched_booking["payment_url"] = booking_result.get("payment_url")
        enriched_booking["payment_access_code"] = booking_result.get("access_code")
        
        # If payment initialization failed, mark booking as failed
        if booking_result.get("payment_error"):
            enriched_booking["payment_error"] = booking_result.get("payment_error")
            enriched_booking["status"] = BookingStatus.CANCELLED
            enriched_booking["payment_status"] = PaymentStatus.FAILED
        
        return enriched_booking
        
    except BookingSettingsNotConfigured:
        raise _settings_not_configured()
    except service_catalog.ServiceUnavailable:
        raise _service_unavailable()
    except service_catalog.InvalidDuration as exc:
        raise _invalid_duration(exc)
    except Exception as e:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=str(e)
        )


@router.get(
    "/services",
    response_model=BookableServicesOut,
    summary="Which services can be booked right now",
    tags=["Patient Bookings"],
)
def list_bookable_services(
    _user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> Any:
    """The services a person may book now, in display order: enabled in the catalogue AND priced. A service with no
    price is simply absent. The response carries no prices (use ``/booking/preview`` for those). ``min_minutes``,
    ``step_minutes`` and ``max_minutes`` describe the allowed visit lengths; ``live_in_minutes`` is one more allowed
    length (the 24-hour "Live-in" choice), valid even above ``max_minutes``."""
    rows = service_catalog.bookable_services(db)
    live_in = service_catalog.live_in_minutes()
    return BookableServicesOut(services=[
        BookableServiceOut(
            service_type=row.service_type, display_name=row.display_name, mode=row.mode,
            min_minutes=row.min_minutes, step_minutes=row.step_minutes, max_minutes=row.max_minutes,
            live_in_minutes=live_in)
        for row in rows])


@router.get(
    "/patient/bookings", 
    response_model=List[BookingResponse],
    summary="Get patient's bookings",
    description="Retrieve all bookings for the authenticated patient with optional status filtering and detailed caregiver information.",
    responses={
        200: {
            "description": "List of patient bookings retrieved successfully",
            "model": List[BookingResponse]
        },
        404: {
            "description": "Patient profile not found",
            "content": {
                "application/json": {
                    "example": {"detail": "Patient profile not found"}
                }
            }
        }
    },
    tags=["Patient Bookings"]
)
def get_patient_bookings(
    status: Optional[str] = None,
    current_user: User = Depends(get_current_patient),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get patient's bookings with detailed caregiver information.
    
    **Query Parameters:**
    - **status** (optional): Filter bookings by status
      - Available options: "pending", "accepted", "in_progress", "completed", "cancelled", "declined"
      - If not provided, returns all bookings
    
    **Response includes:**
    - Complete booking details
    - Caregiver information (name and specialization) when assigned
    - Payment and status information
    - Scheduling details
    
    **Authentication:** Requires patient authentication token.
    """
    patient = booking_service.db.query(Patient).filter(
        Patient.user_id == current_user.id
    ).first()
    
    if not patient:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Patient profile not found"
        )
    
    query = booking_service.db.query(Booking).filter(Booking.patient_id == patient.id)
    
    if status:
        query = query.filter(Booking.status == status)
    
    bookings = query.order_by(Booking.created_at.desc()).all()
    
    # Enrich bookings with both patient and caregiver details
    enriched_bookings = [hide_package_money(enrich_booking_with_details(booking, booking_service.db), booking) for booking in bookings]
    refunds = patient_booking_cancel.refund_summaries(booking_service.db, [b.id for b in bookings])
    policy = booking_policy.current(booking_service.db)
    for booking, enriched in zip(bookings, enriched_bookings):
        patient_booking_cancel.attach_cancel_info(enriched, booking, refunds)
        booking_reschedule.attach_reschedule_info(enriched, booking, policy)

    return enriched_bookings


def _cancel_http_error(exc: patient_booking_cancel.PatientCancelError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.extra})


_CANCEL_ERRORS = {
    403: {"description": "Not the booker. detail = {code: not_your_booking, message}"},
    404: {"description": "No such booking. detail = {code: booking_not_found, message}"},
}


@router.get(
    "/{booking_id}/cancel-terms",
    response_model=CancelTermsResponse,
    summary="What would cancelling this booking cost right now?",
    responses=_CANCEL_ERRORS,
    tags=["Patient Bookings"],
)
def get_cancel_terms(
    booking_id: UUID,
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """The cancellation fee as it stands now, to show before the person confirms.

    Free before a caregiver is assigned or more than 12 hours before the visit; 20% of the service fee from 12 to 2 hours
    before; 50% under 2 hours or once the caregiver is on the way (the hours come from ``policy``). Always 200 for the
    booker: when the booking cannot be cancelled, ``can_cancel`` is false and ``reason`` says why. Only the booker may ask
    (403 ``not_your_booking``, 404 ``booking_not_found``). The answer is a preview: confirm with ``accepted_fee_kobo``.
    """
    try:
        return patient_booking_cancel.terms_view(db, current_user, booking_id).as_dict()
    except patient_booking_cancel.PatientCancelError as exc:
        raise _cancel_http_error(exc)


@router.post(
    "/{booking_id}/cancel",
    response_model=CancelBookingResponse,
    summary="Cancel a booking (booker only)",
    responses={
        **_CANCEL_ERRORS,
        409: {"description": "detail.code is one of booking_in_progress, booking_completed, booking_already_cancelled, "
                             "booking_closed, terms_changed (detail.terms holds the new terms) or payment_under_review"},
        503: {"description": "detail.code payment_check_unavailable: Paystack could not be asked; nothing changed, retry"},
    },
    tags=["Patient Bookings"],
)
def cancel_booking(
    booking_id: UUID,
    body: Optional[CancelBookingRequest] = None,
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """Cancel a booking while it is dispatching, accepted or on the way.

    Never moves money by itself: a paid booking gets a refund (paid minus the fee) that a person approves, sent back to the
    original payment method. Idempotent: repeating a cancel the booker already made returns the same result with
    ``already_cancelled`` true, with no second fee or refund. Cancelled for any other reason, or started, completed or
    closed: 409 with a stable ``detail.code``.
    """
    body = body or CancelBookingRequest()
    try:
        result = patient_booking_cancel.cancel(
            db, current_user, booking_id, reason=body.reason, accepted_fee_kobo=body.accepted_fee_kobo)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _cancel_http_error(exc)
    return result.as_dict()


_RESCHEDULE_ERRORS = {
    **_CANCEL_ERRORS,
    409: {"description": "detail.code is one of booking_already_cancelled, booking_not_reschedulable, booking_unpaid, "
                         "reschedule_window_closed, reschedule_limit_reached, price_increase_needs_support, service_unavailable, "
                         "request_id_reused or price_changed (detail.price holds the new quote)"},
    422: {"description": "detail.code is one of same_time, new_time_too_soon, new_time_too_far or request_id_too_long"},
    503: {"description": "detail.code booking_settings_not_configured: pricing is not set up; nothing changed"},
}


@router.get(
    "/{booking_id}/reschedule-terms",
    response_model=RescheduleTermsResponse,
    summary="Can this booking be rescheduled, and at what price? (booker only)",
    responses=_RESCHEDULE_ERRORS,
    tags=["Patient Bookings"],
)
def get_reschedule_terms(
    booking_id: UUID,
    new_scheduled_date: Optional[datetime] = Query(
        None, description="Optional: the time the person picked, to check it and to see the price before confirming"),
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """What rescheduling allows right now: free only when the visit is more than ``free_hours`` away and fewer than
    ``reschedules_allowed`` were used; the new time must be more than ``free_hours`` from now and at most 28 days ahead
    (the numbers come from the admin settings, in this response). Always 200 for the booker: ``can_reschedule`` is false
    with a ``reason`` when it cannot be done. ``price`` is what the visit costs at the live prices; the booking keeps the
    price it was paid at (a lower price is refunded after the visit, a higher one needs support). A preview only: confirm
    with POST ``/reschedule``."""
    try:
        return booking_reschedule.terms_view(db, current_user, booking_id, new_scheduled_date)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _cancel_http_error(exc)


@router.post(
    "/{booking_id}/reschedule",
    response_model=RescheduleResponse,
    summary="Reschedule a paid booking (booker only)",
    responses=_RESCHEDULE_ERRORS,
    tags=["Patient Bookings"],
)
def reschedule_booking(
    booking_id: UUID,
    body: RescheduleRequest,
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """Move a paid booking to a new time, free of charge (see ``reschedule-terms`` for the limits).

    The assigned caregiver, if any, is released and told; the booking is offered to caregivers again for the new time and,
    if nobody accepts, goes to Oakly operations for manual matching (``dispatch_state`` ``unmatched``). Never moves money.
    Idempotent: send a ``request_id``; repeating it (or repeating the same target time) returns the first result with
    ``already_rescheduled`` true and uses no second free reschedule. Send ``accepted_total_kobo`` (the price you showed)
    so a price change since is caught (409 ``price_changed``).
    """
    try:
        result = booking_reschedule.reschedule(
            db, current_user, booking_id, body.new_scheduled_date, request_id=body.request_id,
            accepted_total_kobo=body.accepted_total_kobo)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _cancel_http_error(exc)
    return result.as_dict()


_PAYMENT_LINK_ERRORS = {
    **_CANCEL_ERRORS,
    409: {"description": "detail.code is one of booking_already_paid, booking_already_cancelled, booking_not_payable, "
                         "payment_window_expired, payment_link_in_progress (a first request is still running: retry in "
                         "a moment) or payment_under_review"},
    503: {"description": "detail.code payment_check_unavailable (Paystack could not be asked whether it was paid) or "
                         "payment_link_unavailable (Paystack would not start the payment); nothing changed, retry"},
}


@router.post(
    "/{booking_id}/payment-link",
    response_model=PaymentLinkResponse,
    summary="Get the payment link of a booking that is not paid yet (booker only)",
    responses=_PAYMENT_LINK_ERRORS,
    tags=["Patient Bookings"],
)
def get_payment_link(
    booking_id: UUID,
    body: Optional[PaymentLinkRequest] = Body(
        None, description="Optional. Send nothing, or {\"channels\": [...]}; see the note on channels below."),
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """The "Pay now" link for a booking created earlier, so it survives an app restart.

    Same response as ``/create`` (the booking with ``payment_url`` and ``payment_access_code``) plus ``paystack_reference``
    and ``payment_expires_at``. The link is the one Paystack gave when the booking was created (stored on the booking). The
    booking keeps its one Paystack reference, so Paystack itself can charge it only once: tapping twice, or paying on an old page and a new
    one, can never charge twice. Paystack is asked first whether the booking was already paid (a late webhook): if so it
    is settled and the answer is 409 ``booking_already_paid``. Nothing is written when a link is handed out. Only for a
    pending booking whose payment window is still open; the window is not extended.

    **channels** (optional, ``["card"]``, ``["bank_transfer"]`` or both) limits Paystack's checkout page. It only applies
    when the server has to make a new link (a booking with no stored link). A booking that already has its link, which is
    every booking made through ``/create``, gets that same link back whatever this request names: the first link wins.
    The person's method is chosen on ``/create``. The body can be left out entirely; no amount or other field is accepted.
    """
    try:
        result = booking_payment_link.issue(db, current_user, booking_id,
                                            channels=body.channels if body else None)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _cancel_http_error(exc)
    enriched = enrich_booking_with_details(result["booking"], db)
    enriched["payment_url"] = result["payment_url"]
    enriched["payment_access_code"] = result["access_code"]
    enriched["paystack_reference"] = result["booking"].paystack_reference
    enriched["payment_expires_at"] = result["booking"].payment_expires_at
    return enriched


# Caregiver Endpoints
@router.get(
    "/caregiver/bookings", 
    response_model=List[BookingResponse],
    summary="Get caregiver's bookings",
    description="Retrieve all bookings assigned to the authenticated caregiver with optional status filtering.",
    tags=["Caregiver Bookings"]
)
def get_caregiver_bookings(
    status: Optional[str] = None,
    current_user: User = Depends(get_current_caregiver),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get caregiver's assigned bookings with optional status filtering.
    
    **Query Parameters:**
    - **status** (optional): Filter by booking status
      - Available options: "pending", "accepted", "in_progress", "completed", "cancelled", "declined"
      - Special option: "new_requests" - shows bookings with pending notifications
    
    **Authentication:** Requires caregiver authentication token.
    """
    caregiver = booking_service.db.query(Caregiver).filter(
        Caregiver.user_id == current_user.id
    ).first()
    
    if not caregiver:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Caregiver profile not found"
        )
    
    bookings = booking_service.get_caregiver_bookings(caregiver.id, status)
    
    # Enrich bookings with patient and caregiver details
    enriched_bookings = []
    for booking in bookings:
        enriched_booking = enrich_booking_with_details(
            booking, booking_service.db, viewer_caregiver_id=caregiver.id
        )
        attach_notes_window(enriched_booking, booking, caregiver)
        attach_visit_start(enriched_booking, booking, caregiver.id, booking_service.db)
        enriched_bookings.append(attach_caregiver_earning(enriched_booking, booking, caregiver.id))
    
    return enriched_bookings


@router.get(
    "/caregiver/notifications", 
    response_model=List[BookingNotificationResponse],
    summary="Get caregiver's booking notifications",
    description="Retrieve booking notifications for the authenticated caregiver with optional filtering for unread notifications.",
    tags=["Caregiver Bookings"]
)
def get_caregiver_notifications(
    unread_only: bool = False,
    current_user: User = Depends(get_current_caregiver),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get caregiver's booking notifications.
    
    **Query Parameters:**
    - **unread_only** (optional): If true, returns only unread notifications
    
    **Authentication:** Requires caregiver authentication token.
    """
    caregiver = booking_service.db.query(Caregiver).filter(
        Caregiver.user_id == current_user.id
    ).first()
    
    if not caregiver:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Caregiver profile not found"
        )
    
    notifications = booking_service.get_booking_notifications(caregiver.id, unread_only)
    return [
        {
            "id": n.id,
            "booking_id": n.booking_id,
            "title": n.title,
            "message": n.message,
            "notification_type": n.notification_type,
            "is_read": n.is_read,
            "created_at": n.created_at,
            "response": n.response,
            "booking": attach_visit_start(attach_caregiver_earning(
                enrich_booking_with_details(n.booking, booking_service.db, viewer_caregiver_id=caregiver.id),
                n.booking, caregiver.id), n.booking, caregiver.id, booking_service.db),
        }
        for n in notifications
    ]


# Actions whose errors use the backend convention ``detail = {code, message}``; the older actions still answer a plain
# string (the caregiver app reads those today). Add an action here together with its codes and an app change.
_CODED_ACTION_ERRORS = {"arrived"}


def _action_detail(action: str, message: str, code: Optional[str]):
    if code and (action in _CODED_ACTION_ERRORS or code.startswith("visit_day_")):  # a recurring booking's errors are always coded
        return {"code": code, "message": message}
    return message


@router.post(
    "/caregiver/action/{booking_id}",
    response_model=CaregiverActionResponse,
    summary="Handle caregiver booking actions",
    description="Allow caregiver to perform actions on bookings: accept, decline, start service, or complete service.",
    tags=["Caregiver Bookings"]
)
async def handle_booking_action(
    booking_id: UUID,
    action_data: BookingActionRequest,
    current_user: User = Depends(get_current_caregiver),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Handle caregiver actions on bookings.
    
    **Available Actions:**
    - **accept**: Accept a booking request
    - **decline**: Decline a booking request  
    - **on_my_way**: Tell the family you are on your way (accepted booking, inside the on-my-way window)
    - **arrived**: Tell the family you are at the door (accepted or en route; a repeat changes nothing and tells no one again)
    - **start**: Start providing service (booking must be accepted)
    - **complete**: Mark service as completed
    - **cancel**: Cancel the booking
    
    **Authentication:** Requires caregiver authentication token.
    """
    caregiver = booking_service.db.query(Caregiver).filter(
        Caregiver.user_id == current_user.id
    ).first()
    
    if not caregiver:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_action_detail(action_data.action, "Caregiver profile not found", "caregiver_profile_not_found")
        )
    
    try:
        booking = booking_service.handle_booking_action(
            booking_id, caregiver.id, action_data
        )
        # Enrich booking with patient and caregiver details
        enriched_booking = enrich_booking_with_details(
            booking, booking_service.db, viewer_caregiver_id=caregiver.id
        )
        attach_caregiver_earning(enriched_booking, booking, caregiver.id)
        attach_visit_start(enriched_booking, booking, caregiver.id, booking_service.db)
        return {"message": f"Booking {action_data.action} successfully", "booking": enriched_booking}
    except BookingActionForbidden as e:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_action_detail(action_data.action, str(e), e.code))
    except BookingStateConflict as e:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=_action_detail(action_data.action, str(e), e.code))
    except BookingArrivalTooEarly as e:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail={"code": "arrived_too_early", "message": str(e), "earliest_at": e.earliest_at.isoformat()})
    except BookingVisitCodeError as e:
        headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
        raise HTTPException(status_code=e.status_code, detail=e.detail, headers=headers)
    except ValueError as e:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=_action_detail(action_data.action, str(e), "booking_not_found")
        )


@router.get(
    "/booking/{booking_id}",
    response_model=BookingResponse,
    summary="Get booking details",
    description="Retrieve detailed information about a specific booking. Available to both patients and caregivers who have access.",
    tags=["Booking Details"]
)
def get_booking_details(
    booking_id: UUID,
    current_user: Union[User, AdminUser] = Depends(get_user_or_admin("bookings.read")),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get detailed information about a specific booking.
    
    **Access Control:**
    - Patients can access their own bookings
    - Caregivers can access bookings assigned to them
    
    **Authentication:** Requires user authentication token (patient or caregiver).
    """
    booking = booking_service.db.query(Booking).filter(Booking.id == booking_id).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found"
        )
    
    ensure_booking_read_access(booking_service.db, current_user, booking)

    # Enrich booking with patient and caregiver details
    enriched_booking = enrich_booking_with_details(booking, booking_service.db)
    enriched_booking["visit_code"] = _visit_code_for_patient(booking_service.db, current_user, booking)
    if isinstance(current_user, User) and current_user.user_type == "caregiver":  # ensure_booking_read_access: the assigned one
        caregiver = booking_service.db.query(Caregiver).filter(Caregiver.user_id == current_user.id).first()
        attach_caregiver_earning(enriched_booking, booking, caregiver.id if caregiver else None)
        attach_visit_start(enriched_booking, booking, caregiver.id if caregiver else None, booking_service.db)
        attach_notes_window(enriched_booking, booking, caregiver)
    if isinstance(current_user, User) and current_user.user_type == "patient":  # ensure_booking_read_access: its own patient
        hide_package_money(enriched_booking, booking)
        refunds = patient_booking_cancel.refund_summaries(booking_service.db, [booking.id])
        patient_booking_cancel.attach_cancel_info(enriched_booking, booking, refunds)
        booking_reschedule.attach_reschedule_info(enriched_booking, booking, booking_policy.current(booking_service.db))
    return enriched_booking


def _visit_code_for_patient(db: Session, user: Union[User, AdminUser], booking: Booking) -> Optional[str]:
    """The plain visit code, for the booking's own patient only and only while it can still be used
    (accepted or en_route). Everyone else, including the caregiver and admins, gets None."""
    if not isinstance(user, User) or user.user_type != "patient" or booking.visit_code_enc is None:
        return None
    if booking.status not in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE):
        return None
    patient = db.query(Patient).filter(Patient.user_id == user.id).first()
    if patient is None or booking.patient_id != patient.id:
        return None
    try:
        return decrypt(booking.visit_code_enc)
    except InvalidToken:
        log.error("Booking %s: visit code cannot be decrypted", booking.id)
        return None


def _refund_required_response(booking: Booking) -> dict:
    """Paid, but the booking stays cancelled (the payment link had expired and the visit is too
    close to reinstate). Distinct shape so the app can tell the patient a refund is coming."""
    return {
        "status": "success",
        "message": "Your payment was received after the booking was cancelled. "
                   "The booking will not go ahead and the payment will be refunded.",
        "booking_id": booking.id,
        "payment_status": "paid",
        "booking_status": booking.status.value,
        "refund_required": True,
    }


@router.post(
    "/booking/{booking_id}/verify-payment",
    summary="Verify booking payment",
    description="Verify the payment status of a booking and update the booking accordingly.",
    tags=["Booking Payments"]
)
def verify_booking_payment(
    booking_id: UUID,
    current_user: User = Depends(get_current_patient),
    booking_service: BookingService = Depends(get_booking_service),
    db: Session = Depends(get_db)
) -> Any:
    """
    Verify payment status for a booking.
    
    **Process:**
    1. Retrieves booking by ID
    2. Verifies payment with Paystack
    3. Updates booking payment status
    4. Returns payment verification result
    
    **Authentication:** Requires patient authentication token.
    """
    # Get booking
    booking = db.query(Booking).filter(Booking.id == booking_id).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found"
        )
    
    # Verify user owns this booking
    patient = db.query(Patient).filter(
        Patient.user_id == current_user.id
    ).first()
    
    if not patient or booking.patient_id != patient.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    # Already settled (webhook got there first, or a repeat call): nothing to re-verify or re-notify
    if booking.payment_status == PaymentStatus.PAID:
        if booking.refund_required:
            return _refund_required_response(booking)
        return {
            "status": "success",
            "message": "Payment verified successfully",
            "booking_id": booking_id,
            "payment_status": "paid",
            "amount_paid": 0 if booking.is_package_child else kobo_to_naira(booking.total_amount_kobo),  # a child's amount is the provider's share
            "paid_at": None
        }

    if not booking.paystack_reference:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Booking has no payment reference"
        )

    # Verify payment with Paystack
    paystack_service = PaystackService()
    verification_result = paystack_service.verify_transaction(booking.paystack_reference)
    
    if verification_result.get("status"):
        payment_data = verification_result.get("data", {})
        
        # Update booking payment status based on Paystack response
        if payment_data.get("status") == "success":
            outcome = settle_booking_payment(db, booking.id, payment_data.get("amount_kobo"),
                                            fees_kobo=payment_data.get("fees_kobo"))
            if outcome == SettleOutcome.AMOUNT_MISMATCH:
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail="Payment amount does not match booking total"
                )
            
            if outcome == SettleOutcome.PAID_NOT_DISPATCHED:
                db.refresh(booking)
                return _refund_required_response(booking)

            return {
                "status": "success",
                "message": "Payment verified successfully",
                "booking_id": booking_id,
                "payment_status": "paid",
                "amount_paid": kobo_to_naira(payment_data["amount_kobo"]) if payment_data.get("amount_kobo") is not None else None,
                "paid_at": payment_data.get("paid_at")
            }
        else:
            return {
                "status": "pending",
                "message": "Payment not yet completed",
                "booking_id": booking_id,
                "payment_status": payment_data.get("status")
            }
    else:
        return {
            "status": "error",
            "message": verification_result.get("message", "Payment verification failed"),
            "booking_id": booking_id
        }


# Location Endpoints
@router.post(
    "/caregiver/location", 
    response_model=CaregiverLocationResponse,
    summary="Update caregiver's real-time location (REST - Legacy)",
    description="Update caregiver's current GPS location for real-time tracking and matching. **⚠️ DEPRECATED: Consider using WebSocket endpoint `/ws/caregiver/location` for better scalability and real-time performance.**",
    responses={
        200: {
            "description": "Location updated successfully",
            "model": CaregiverLocationResponse
        },
        404: {
            "description": "Caregiver profile not found",
            "content": {
                "application/json": {
                    "example": {"detail": "Caregiver profile not found"}
                }
            }
        }
    },
    tags=["Caregiver Location (Legacy REST)"]
)
def update_caregiver_location(
    location_data: CaregiverLocationUpdate,
    current_user: User = Depends(get_current_caregiver),
    location_service: LocationService = Depends(get_location_service),
) -> Any:
    """
    Update caregiver's current GPS location for real-time tracking.
    
    **Required Data from Frontend:**
    - **latitude**: GPS latitude coordinate (-90 to 90)
    - **longitude**: GPS longitude coordinate (-180 to 180)
    - **is_available**: Whether caregiver is available for new bookings
    
    **Optional Data from Frontend:**
    - **accuracy**: GPS accuracy in meters (helps determine location reliability)
    - **heading**: Direction of movement in degrees (0-360, where 0 is North)
    - **speed**: Movement speed in meters per second (used for movement detection)
    
    **⚠️ PERFORMANCE WARNING:**
    - This REST endpoint creates significant server load with many users
    - Each caregiver polling every 10s = massive API requests
    - **RECOMMENDED: Use WebSocket `/ws/caregiver/location` instead**
    
    **Update Frequency (if using REST):**
    - **Active booking**: Every 10-15 seconds for real-time tracking
    - **Available but no booking**: Every 30-60 seconds for matching
    - **Offline**: Stop sending updates and set is_available to false
    
    **Migration Path:**
    1. **Phase 1**: Implement WebSocket alongside REST (current)
    2. **Phase 2**: Migrate mobile apps to use WebSocket
    3. **Phase 3**: Deprecate this REST endpoint
    
    **Authentication:** Requires caregiver authentication token.
    """
    caregiver = location_service.db.query(Caregiver).filter(
        Caregiver.user_id == current_user.id
    ).first()
    
    if not caregiver:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Caregiver profile not found"
        )
    
    location = location_service.update_caregiver_location(
        caregiver.id,
        location_data.latitude,
        location_data.longitude,
        accuracy=location_data.accuracy,
        heading=location_data.heading,
        speed=location_data.speed,
        is_available=location_data.is_available
    )
    
    return location


@router.get(
    "/caregiver/location", 
    response_model=CaregiverLocationResponse,
    summary="Get caregiver's current location",
    description="Retrieve the current GPS location and status of the authenticated caregiver.",
    responses={
        200: {
            "description": "Current location retrieved successfully",
            "model": CaregiverLocationResponse
        },
        404: {
            "description": "Caregiver profile or location not found",
            "content": {
                "application/json": {
                    "examples": {
                        "no_profile": {"value": {"detail": "Caregiver profile not found"}},
                        "no_location": {"value": {"detail": "Location not found"}}
                    }
                }
            }
        }
    },
    tags=["Caregiver Location (Legacy REST)"]
)
def get_caregiver_location(
    current_user: User = Depends(get_current_caregiver),
    location_service: LocationService = Depends(get_location_service),
) -> Any:
    """
    Get caregiver's current GPS location and status.
    
    **Returns:**
    - Current GPS coordinates
    - Availability status
    - Location accuracy and timestamp
    - Additional GPS metadata (heading, speed if available)
    
    **Use Cases:**
    - Caregiver app checking own location status
    - Debugging location tracking issues
    - Verifying successful location updates
    
    **Authentication:** Requires caregiver authentication token.
    """
    caregiver = location_service.db.query(Caregiver).filter(
        Caregiver.user_id == current_user.id
    ).first()
    
    if not caregiver:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Caregiver profile not found"
        )
    
    location = location_service.get_caregiver_location(caregiver.id)
    
    if not location:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Location not found"
        )
    
    return location


# Real-time Tracking Endpoints
@router.get(
    "/booking/{booking_id}/live-tracking",
    response_model=LiveTrackingResponse,
    summary="Get live caregiver tracking",
    description="Get real-time caregiver location and ETA for active booking",
    responses={
        200: {
            "description": "Live tracking data retrieved successfully",
            "model": LiveTrackingResponse
        },
        404: {
            "description": "Booking not found or no tracking data available",
            "content": {
                "application/json": {
                    "example": {"detail": "No tracking data available"}
                }
            }
        },
        403: {
            "description": "Access denied",
            "content": {
                "application/json": {
                    "example": {"detail": "Access denied"}
                }
            }
        }
    },
    tags=["Live Tracking"]
)
def get_live_booking_tracking(
    booking_id: UUID,
    current_user: Union[User, AdminUser] = Depends(get_user_or_admin("bookings.read")),
    booking_service: BookingService = Depends(get_booking_service),
    location_service: LocationService = Depends(get_location_service),
) -> Any:
    """
    Get real-time caregiver tracking for an active booking.
    
    **Features:**
    - Real-time caregiver location
    - Live distance calculation
    - Dynamic ETA updates
    - Movement detection
    - Booking status tracking
    
    **Access:** Both patients and caregivers can access their booking tracking data.
    
    **Authentication:** Requires user authentication token.
    """
    # Get booking and verify access
    booking = booking_service.db.query(Booking).filter(Booking.id == booking_id).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found"
        )
    
    ensure_booking_read_access(booking_service.db, current_user, booking)

    # The location is the caregiver's latest global position, so it must stop being visible
    # once the job is over (same rule as the tracking WebSocket). Admins keep access.
    if booking.status not in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS) and not is_admin(current_user):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Live tracking is only available while the booking is accepted or in progress",
        )

    # Check if booking has assigned caregiver
    if not booking.caregiver_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No caregiver assigned to this booking yet"
        )
    
    # Get caregiver and location data
    caregiver = booking_service.db.query(Caregiver).filter(
        Caregiver.id == booking.caregiver_id
    ).first()
    
    caregiver_location = booking_service.db.query(CaregiverLocation).filter(
        CaregiverLocation.caregiver_id == booking.caregiver_id
    ).first()
    
    if not caregiver_location:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="No tracking data available"
        )
    
    if booking.patient_latitude is None or booking.patient_longitude is None:
        # an erased patient's finished booking: the destination was wiped
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No tracking data available")

    # Calculate distance and ETA
    distance = location_service.calculate_distance(
        booking.patient_latitude, booking.patient_longitude,
        caregiver_location.latitude, caregiver_location.longitude
    )
    
    # Calculate ETA (25 km/h average speed, minimum 5 minutes)
    eta_minutes = max(5, int((distance / 25) * 60))
    
    # Determine if caregiver is moving (speed > 0.5 m/s)
    is_moving = bool(caregiver_location.speed and caregiver_location.speed > 0.5)
    
    return LiveTrackingResponse(
        booking_id=booking.id,
        caregiver_id=caregiver.id,
        caregiver_name=caregiver.full_name,
        current_latitude=caregiver_location.latitude,
        current_longitude=caregiver_location.longitude,
        distance_km=round(distance, 2),
        estimated_arrival_minutes=eta_minutes,
        last_updated=caregiver_location.updated_at,
        is_moving=is_moving,
        booking_status=booking.status
    )


# WebSocket Endpoints for Real-time Location Tracking
@router.websocket("/ws/caregiver/location")
async def caregiver_location_websocket(
    websocket: WebSocket,
    db: Session = Depends(get_db)
):
    """
    WebSocket endpoint for caregiver real-time location updates.
    
    **Scalable Alternative to REST Polling:**
    - Persistent connection instead of polling every 10-15 seconds
    - Real-time bidirectional communication
    - Automatic broadcasting to interested parties
    - Much lower server load with high user base
    
    **Message Types Supported:**
    - `location_update`: Send GPS location data
    - `heartbeat`: Keep connection alive
    
    **Authentication (required, caregiver accounts only):**
    - A JWT *access* token, as `?token=<jwt>` or in the `Sec-WebSocket-Protocol` header
      (`bearer, <jwt>`). Missing/invalid token closes with 4401; a non-caregiver with 4403.
    
    **Example Usage:**
    ```javascript
    const ws = new WebSocket('wss://api.example.com/ws/caregiver/location?token=...');
    
    // Send location update
    ws.send(JSON.stringify({
      type: "location_update",
      data: {
        latitude: 6.5244,
        longitude: 3.3792,
        accuracy: 10.5,
        heading: 45.0,
        speed: 2.3,
        is_available: true
      }
    }));
    ```
    """
    auth = await authenticate_websocket(websocket, db, required_user_type="caregiver")
    if auth is None:
        return
    user, subprotocol = auth
    user_id = str(user.id)

    try:
        await websocket_manager.connect_caregiver(websocket, user_id, subprotocol)

        try:
            while True:
                message = await websocket.receive_text()
                await websocket_manager.handle_caregiver_message(websocket, user_id, message, db)
        except (WebSocketDisconnect, WebSocketDisconnected):
            # also what a server-side close (a closed account) looks like from this loop
            websocket_manager.disconnect_caregiver(user_id)

    except Exception:
        log.exception("caregiver location websocket failed")
        websocket_manager.disconnect_caregiver(user_id)
        await websocket.close(code=4000, reason="Server error")


@router.websocket("/ws/patient/tracking")
async def patient_tracking_websocket(
    websocket: WebSocket,
    db: Session = Depends(get_db)
):
    """
    WebSocket endpoint for patient real-time booking tracking.
    
    **Features:**
    - Subscribe to specific booking tracking
    - Receive real-time caregiver location updates
    - Automatic ETA recalculation
    - Live movement detection
    
    **Message Types Supported:**
    - `tracking_subscribe`: Subscribe to booking tracking
    - `tracking_unsubscribe`: Stop tracking a booking
    - `heartbeat`: Keep connection alive
    
    **Authentication (required, patient accounts only):**
    - A JWT *access* token, as `?token=<jwt>` or in the `Sec-WebSocket-Protocol` header
      (`bearer, <jwt>`). Missing/invalid token closes with 4401; a non-patient with 4403.
    - A patient can only subscribe to their own booking while it is accepted or in progress.
    
    **Example Usage:**
    ```javascript
    const ws = new WebSocket('wss://api.example.com/ws/patient/tracking?token=...');
    
    // Subscribe to booking tracking
    ws.send(JSON.stringify({
      type: "tracking_subscribe",
      booking_id: "booking-uuid-here"
    }));
    
    // Listen for location updates
    ws.onmessage = (event) => {
      const data = JSON.parse(event.data);
      if (data.type === 'location_broadcast') {
        // Update UI with live tracking data
        updateCaregiverLocationOnMap(data.data);
      }
    };
    ```
    """
    auth = await authenticate_websocket(websocket, db, required_user_type="patient")
    if auth is None:
        return
    user, subprotocol = auth
    user_id = str(user.id)

    try:
        await websocket_manager.connect_patient(websocket, user_id, subprotocol)

        try:
            while True:
                message = await websocket.receive_text()
                await websocket_manager.handle_patient_message(websocket, user_id, message, db)
        except WebSocketDisconnect:
            websocket_manager.disconnect_patient(user_id)

    except Exception:
        log.exception("patient tracking websocket failed")
        websocket_manager.disconnect_patient(user_id)
        await websocket.close(code=4000, reason="Server error")


@router.get(
    "/ws/stats",
    summary="Get WebSocket connection statistics", 
    description="Get current WebSocket connection and subscription statistics for monitoring",
    tags=["WebSocket Monitoring"]
)
def get_websocket_stats(current_admin: AdminUser = Depends(require_permission("dashboard.read"))) -> dict:
    """
    Get WebSocket connection statistics for monitoring and debugging.
    
    **Returns:**
    - Active caregiver connections count
    - Active patient connections count  
    - Active tracking subscriptions count
    - Total subscribers count
    
    **Use Cases:**
    - System monitoring and health checks
    - Debugging connection issues
    - Scaling decisions based on connection load
    """
    return websocket_manager.get_connection_stats()


# Chat Endpoints
@router.post(
    "/chat/{booking_id}/send", 
    response_model=ChatMessageResponse,
    summary="Send chat message",
    description="Send a chat message in a booking conversation between patient and caregiver.",
    tags=["Chat & Communication"]
)
def send_chat_message(
    booking_id: UUID,
    message_data: ChatMessageCreate,
    background: BackgroundTasks,
    current_user: User = Depends(get_current_user),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Send a chat message in a booking conversation.
    
    **Access Control:**
    - Only patients and caregivers involved in the booking can send messages
    
    **Closed chat:** while the booking is not over the chat is open, and it stays open for 24 hours after the visit was
    completed (`CHAT_OPEN_HOURS_AFTER_VISIT`); after that, and at once for a cancelled or declined booking, it is read-only:
    **409** `{"detail": {"code": "chat_closed", "message": "..."}}`, nothing is saved and nobody is pushed. Reading the history
    (`GET /chat/{booking_id}/messages`) keeps working. The booking payloads carry `chat_open` and `chat_closes_at`.

    **Push:** once the message is saved, the other person in the chat gets a push (best effort: the title is the
    sender's first name, a patient's first name and last initial; the body is the text cut to 100 characters; `data` is
    `{type: "chat_message", booking_id}`). The sender never gets one.

    **Authentication:** Requires user authentication token.
    """
    # Verify user has access to this booking
    booking = booking_service.db.query(Booking).filter(Booking.id == booking_id).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found"
        )
    
    # Check access permissions
    has_access = False
    if current_user.user_type == "patient":
        patient = booking_service.db.query(Patient).filter(
            Patient.user_id == current_user.id
        ).first()
        has_access = patient and booking.patient_id == patient.id
    elif current_user.user_type == "caregiver":
        caregiver = booking_service.db.query(Caregiver).filter(
            Caregiver.user_id == current_user.id
        ).first()
        has_access = caregiver and booking.caregiver_id == caregiver.id
    
    if not has_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    # Read-only once the booking is cancelled, or 24 h after the visit was completed (reading history is unaffected).
    # A rejected message is never saved, so no push goes out for it.
    if not visit_windows.chat_window(booking, datetime.utcnow()).open:
        raise visit_windows.chat_closed_error()

    message = booking_service.send_chat_message(
        booking_id, current_user.id, message_data.message
    )
    # After the response, on its own session; never fails the send (the message is already saved).
    background.add_task(push_new_message, booking_id, current_user.id, current_user.user_type, message_data.message)

    return message


@router.get(
    "/chat/{booking_id}/messages", 
    response_model=List[ChatMessageResponse],
    summary="Get chat messages",
    description="Retrieve all chat messages for a booking conversation between patient and caregiver.",
    tags=["Chat & Communication"]
)
def get_chat_messages(
    booking_id: UUID,
    current_user: User = Depends(get_current_user),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get chat messages for a booking conversation.
    
    **Access Control:**
    - Only patients and caregivers involved in the booking can view messages
    
    **Authentication:** Requires user authentication token.
    """
    # Verify access (same logic as send_chat_message)
    booking = booking_service.db.query(Booking).filter(Booking.id == booking_id).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found"
        )
    
    # Check access permissions
    has_access = False
    if current_user.user_type == "patient":
        patient = booking_service.db.query(Patient).filter(
            Patient.user_id == current_user.id
        ).first()
        has_access = patient and booking.patient_id == patient.id
    elif current_user.user_type == "caregiver":
        caregiver = booking_service.db.query(Caregiver).filter(
            Caregiver.user_id == current_user.id
        ).first()
        has_access = caregiver and booking.caregiver_id == caregiver.id
    
    if not has_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    messages = booking_service.get_chat_messages(booking_id)
    return messages


# Notes Endpoints
@router.post(
    "/notes/{booking_id}/create", 
    response_model=BookingNoteResponse,
    summary="Create booking note with AI analysis",
    description="Create a detailed note for a booking with optional AI-powered analysis of audio transcripts and content.",
    tags=["Notes & Documentation"]
)
async def create_booking_note(
    booking_id: UUID,
    note_data: BookingNoteCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_caregiver),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Create a booking note with AI analysis.
    
    **Features:**
    - Rich text notes with title and content
    - Audio transcript support
    - AI-powered analysis including summary, keywords, and recommendations
    
    **Access:** Only caregivers assigned to the booking can create notes, while the visit is in progress and for 2 hours
    after it was completed (`VOICE_NOTE_POST_VISIT_GRACE_MINUTES`, the same window as voice notes). Otherwise **409**
    `{"detail": {"code": "visit_not_active", "message": "..."}}`. The caregiver's booking payloads carry `notes_open`,
    `notes_closes_at` and `notes_readable_until`.

    **Offline:** `client_entry_id` (or the `Idempotency-Key` header) makes a retry return the stored note (200) instead of a
    second one; a note the phone wrote inside the window (`client_created_at`, no older than 72 h) is accepted when it
    syncs after the window closed. **A saved note is final**: it cannot be edited or deleted (`409 entry_is_final`); a
    follow-up is a new note with `addendum_to_id`.
    
    **Authentication:** Requires caregiver authentication token.
    """
    caregiver = booking_service.db.query(Caregiver).filter(
        Caregiver.user_id == current_user.id
    ).first()
    
    if not caregiver:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Caregiver profile not found"
        )
    
    # Verify caregiver has access to this booking
    booking = booking_service.db.query(Booking).filter(
        and_(Booking.id == booking_id, Booking.caregiver_id == caregiver.id)
    ).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found or access denied"
        )

    entry_id = offline_entries.resolve_entry_id(note_data.client_entry_id, idempotency_key)
    if entry_id is not None:
        existing = booking_service.db.query(BookingNote).filter(
            BookingNote.caregiver_id == caregiver.id, BookingNote.client_entry_id == entry_id).first()
        if existing is not None:
            same = (existing.booking_id == booking.id and existing.title == note_data.title
                    and (existing.content or None) == (note_data.content or None)
                    and existing.addendum_to_id == note_data.addendum_to_id)
            if not same:
                raise offline_entries.id_reused()
            response.status_code = status.HTTP_200_OK  # a retry: the stored note, nothing new written
            return existing

    # The voice-note window (app/services/visit_windows.py): while the visit is in progress and for
    # VOICE_NOTE_POST_VISIT_GRACE_MINUTES after it was completed. A caregiver who is no longer approved keeps only a visit in progress.
    # A note the phone wrote inside that window is also accepted when it syncs late (offline_entries.late_entry_allowed).
    now = datetime.utcnow()
    if not visit_windows.can_start_note(caregiver, booking, now):
        if booking.status != BookingStatus.IN_PROGRESS and caregiver.profile_status != "approved":
            raise voice_not_found()
        if not offline_entries.late_entry_allowed(caregiver, booking, note_data.client_created_at, now):
            raise HTTPException(status_code=status.HTTP_409_CONFLICT,
                                detail={"code": "visit_not_active", "message": visit_windows.NOTES_CLOSED_MESSAGE})

    if note_data.addendum_to_id is not None:
        target = booking_service.db.get(BookingNote, note_data.addendum_to_id)
        if target is None or target.caregiver_id != caregiver.id or target.booking_id != booking.id:
            raise offline_entries.addendum_invalid()

    try:
        note = await booking_service.create_booking_note(
            booking_id,
            caregiver.id,
            note_data.title,
            note_data.content,
            note_data.audio_transcript,
            client_entry_id=entry_id,
            client_created_at=offline_entries.plausible_client_time(booking, note_data.client_created_at, now),
            addendum_to_id=note_data.addendum_to_id,
        )
    except IntegrityError:
        # Two requests with the same client_entry_id raced: the unique index let one in. The loser returns the winner's note.
        booking_service.db.rollback()
        winner = booking_service.db.query(BookingNote).filter(
            BookingNote.caregiver_id == caregiver.id, BookingNote.client_entry_id == entry_id).first() if entry_id else None
        if winner is None:
            raise
        response.status_code = status.HTTP_200_OK
        return winner

    return note


@router.api_route("/notes/{booking_id}/{note_id}", methods=["PUT", "PATCH", "DELETE"], include_in_schema=False)
def refuse_booking_note_change(booking_id: UUID, note_id: UUID, current_user: User = Depends(get_current_caregiver),
                               db: Session = Depends(get_db)) -> Any:
    """A saved note is final: any edit or delete answers `409 entry_is_final`. **Access comes first**: only the caregiver
    assigned to the visit, and only while they may still read its notes (live, or 24 h after), gets the 409; anyone else gets the
    404 every notes route gives. The note itself is never looked up."""
    caregiver = db.query(Caregiver).filter(Caregiver.user_id == current_user.id).first()
    booking = db.query(Booking).filter(Booking.id == booking_id, Booking.caregiver_id == caregiver.id).first() if caregiver else None
    if booking is None or not visit_windows.can_read_notes(caregiver, booking, datetime.utcnow()):
        raise voice_not_found()
    raise offline_entries.entry_is_final()


@router.get(
    "/notes/{booking_id}", 
    response_model=List[BookingNoteResponse],
    summary="Get booking notes",
    description="Retrieve all notes for a booking including AI-generated insights and caregiver observations.",
    tags=["Notes & Documentation"]
)
def get_booking_notes(
    booking_id: UUID,
    current_user: User = Depends(get_current_user),
    booking_service: BookingService = Depends(get_booking_service),
) -> Any:
    """
    Get all notes for a booking.
    
    **Access Control:**
    - Patients can view notes for their bookings
    - Caregivers can view notes for their assigned bookings while the visit is live and for 24 hours after it was completed
      (`VOICE_NOTE_EDIT_WINDOW_HOURS`, the voice-note rule); later: **404** `{"detail": {"code": "not_found", ...}}`
    
    **Authentication:** Requires user authentication token.
    """
    # Verify access to booking
    booking = booking_service.db.query(Booking).filter(Booking.id == booking_id).first()
    
    if not booking:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Booking not found"
        )
    
    # Check access permissions
    has_access = False
    if current_user.user_type == "patient":
        patient = booking_service.db.query(Patient).filter(
            Patient.user_id == current_user.id
        ).first()
        has_access = patient and booking.patient_id == patient.id
    elif current_user.user_type == "caregiver":
        caregiver = booking_service.db.query(Caregiver).filter(
            Caregiver.user_id == current_user.id
        ).first()
        has_access = caregiver and booking.caregiver_id == caregiver.id
    
    if not has_access:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Access denied"
        )
    
    if current_user.user_type == "caregiver" and not visit_windows.can_read_notes(caregiver, booking, datetime.utcnow()):
        raise voice_not_found()

    notes = booking_service.get_booking_notes(booking_id)
    return notes
