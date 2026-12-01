"""The patient moves one visit day of a recurring booking (owner decision 2026-12-01). Service: ``series_reschedule``."""
from datetime import datetime
from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_patient, get_db
from app.db.models.user import User
from app.schemas.series_reschedule import (
    SeriesDaysResponse, VisitDayRescheduleRequest, VisitDayRescheduleResponse, VisitDayTermsResponse,
)
from app.services import patient_booking_cancel, series_reschedule

router = APIRouter()

_ERRORS = {
    403: {"description": "Not the booker. detail = {code: not_your_booking, message}"},
    404: {"description": "detail.code is booking_not_found or visit_day_not_found"},
}
_RESCHEDULE_ERRORS = {
    **_ERRORS,
    409: {"description": "detail.code is one of not_a_series, booking_already_cancelled, booking_not_reschedulable, booking_unpaid, "
                         "series_not_staffed, visit_day_not_reschedulable, reschedule_window_closed, reschedule_limit_reached, "
                         "caregiver_unavailable, visit_under_way, request_id_reused or price_changed (detail.price holds the quote)"},
    422: {"description": "detail.code is one of same_time, new_time_too_soon, new_time_too_far, new_time_outside_series, "
                         "another_visit_that_day or request_id_too_long"},
}


def _http_error(exc: patient_booking_cancel.PatientCancelError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.extra})


@router.get(
    "/{booking_id}/visit-days",
    response_model=SeriesDaysResponse,
    summary="The visit days of a recurring booking and which can be moved (booker only)",
    responses={**_ERRORS, 409: {"description": "detail.code not_a_series: the booking is a single visit"}},
    tags=["Patient Bookings"],
)
def list_visit_days(
    booking_id: UUID,
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """Every visit day (oldest first) with ``can_reschedule`` and the reason when not. Only ONE day moves at a time; moving the
    whole booking and cancelling it stay with support. Each day has its own free reschedules."""
    try:
        return series_reschedule.days_view(db, current_user, booking_id)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _http_error(exc)


@router.get(
    "/{booking_id}/visit-days/{day_id}/reschedule-terms",
    response_model=VisitDayTermsResponse,
    summary="Can this visit day be moved, and to when? (booker only)",
    responses={**_ERRORS, 409: {"description": "detail.code not_a_series"}},
    tags=["Patient Bookings"],
)
def get_visit_day_terms(
    booking_id: UUID,
    day_id: UUID,
    new_scheduled_date: Optional[datetime] = Query(
        None, description="Optional: the time the person picked, to check it before confirming"),
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """Always 200 for the booker: ``can_reschedule`` is false with a ``reason`` when it cannot be done. The new time must be more
    than ``free_hours`` from now, at most 28 days ahead, inside ``term_start`` to ``term_end``, on a day without another visit of
    this booking, and a time the assigned caregiver can make. ``price`` never changes for a series. A preview only."""
    try:
        return series_reschedule.terms_view(db, current_user, booking_id, day_id, new_scheduled_date)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _http_error(exc)


@router.post(
    "/{booking_id}/visit-days/{day_id}/reschedule",
    response_model=VisitDayRescheduleResponse,
    summary="Move ONE visit day of a recurring booking (booker only)",
    responses=_RESCHEDULE_ERRORS,
    tags=["Patient Bookings"],
)
def reschedule_visit_day(
    booking_id: UUID,
    day_id: UUID,
    body: VisitDayRescheduleRequest,
    current_user: User = Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Any:
    """Move one visit day to a new time, free of charge. Only that day moves; the caregiver stays on the booking and is told, their
    earnings are unchanged, and no money moves. Idempotent: send a ``request_id``; repeating it (or the same target time) returns
    the first result with ``already_rescheduled`` true and uses no second free reschedule."""
    try:
        result = series_reschedule.reschedule(
            db, current_user, booking_id, day_id, body.new_scheduled_date, request_id=body.request_id,
            accepted_total_kobo=body.accepted_total_kobo)
    except patient_booking_cancel.PatientCancelError as exc:
        raise _http_error(exc)
    return result.as_dict()
