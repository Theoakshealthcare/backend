"""Admin side of care package visits (slice 5): the queue, dating a visit, skipping one. Assigning a provider is the existing booking assign action."""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from app.schemas.care_package import AdminVisitItem, AdminVisitQueueOut, VisitScheduleIn, VisitSkipIn
from app.services import admin_package_visits as admin_visits
from app.services import care_package_visits as visits

router = APIRouter()

_ERRORS = {404: {"description": "detail.code visit_not_found"},
           409: {"description": "detail.code: visit_not_schedulable, order_not_active, order_has_no_address, visit_already_closed, visit_in_progress"},
           422: {"description": "detail.code: date_in_past, date_outside_month"}}


def _http(exc: visits.VisitError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message})


@router.get("", response_model=AdminVisitQueueOut, summary="Specialist and add-on visits of care packages, those that need an admin first")
def visit_queue(
    status: Optional[str] = Query(None, pattern=admin_visits.STATUS_PATTERN, description="default: pending_schedule, unfilled and dispatching"),
    order_id: Optional[UUID] = None,
    kind: Optional[str] = Query(None, pattern=admin_visits.KIND_PATTERN),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: AdminUser = Depends(require_permission("bookings.read")),
    db: Session = Depends(get_db),
) -> Any:
    return admin_visits.queue(db, admin, status=status, order_id=order_id, kind=kind, limit=limit, offset=offset)


@router.put("/{visit_id}", response_model=AdminVisitItem, responses=_ERRORS,
            summary="Set the date of a visit: creates its booking and starts finding a provider")
def set_visit_date(visit_id: UUID, body: VisitScheduleIn, request: Request,
                   admin: AdminUser = Depends(require_permission("bookings.dispatch")), db: Session = Depends(get_db)) -> Any:
    """Only a `pending_schedule` visit can be dated. The date must be at least 30 minutes ahead and inside the visit's own month.
    A booking of the visit's service type is created and offered to approved providers with the skill, like any paid booking."""
    try:
        visits.set_date(db, visit_id, body.scheduled_for, admin, request)
    except visits.VisitError as exc:
        raise _http(exc)
    return admin_visits.visit_item(db, visit_id, admin)


@router.post("/{visit_id}/skip", response_model=AdminVisitItem, responses=_ERRORS,
             summary="Record that a visit will not happen (the patient declined or was away)")
def skip_visit(visit_id: UUID, body: VisitSkipIn, request: Request,
               admin: AdminUser = Depends(require_permission("bookings.cancel")), db: Session = Depends(get_db)) -> Any:
    """Final. The visit's booking, if any, is cancelled with no charge to anyone and no refund. Nothing is credited or refunded."""
    try:
        visits.skip(db, visit_id, body.reason, admin, request)
    except visits.VisitError as exc:
        raise _http(exc)
    return admin_visits.visit_item(db, visit_id, admin)
