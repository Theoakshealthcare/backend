"""Admin staffing queue of care packages (slice 4b). Reading needs ``bookings.read``; assigning is the existing booking assign action."""

from typing import Any, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from app.schemas.care_package import StaffingQueueOut
from app.services import admin_package_staffing

router = APIRouter()


@router.get("", response_model=StaffingQueueOut, summary="Care package slots that still need a caregiver, most urgent first")
def staffing_queue(
    status: Optional[str] = Query(None, pattern="^(unfilled|replacing|open)$"),
    overdue: Optional[bool] = Query(None, description="true: only month-1 slots nobody took within the grace days (the unfilled alert fired)"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: AdminUser = Depends(require_permission("bookings.read")),
    db: Session = Depends(get_db),
) -> Any:
    return admin_package_staffing.staffing_queue(db, admin, status=status, limit=limit, offset=offset, overdue=overdue)
