"""Admin read of care package orders (slice 3). Reading needs ``bookings.read`` (the same people who read bookings). No action here:
staffing, cancelling and refunding are later slices."""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from app.schemas.care_package import AdminOrderDetail, AdminOrderList
from app.services import care_package_orders as orders

router = APIRouter()


@router.get("", response_model=AdminOrderList, summary="Care package orders")
def list_orders(
    status: Optional[str] = Query(None, pattern="^(pending_payment|active|completed|cancelled|expired)$"),
    payment_status: Optional[str] = Query(None, pattern="^(pending|paid|failed)$"),
    refund_required: Optional[bool] = Query(None, description="true: money arrived for an order that could not take it"),
    patient_id: Optional[UUID] = None,
    is_renewal: Optional[bool] = Query(None, description="true: only renewals; false: only first orders"),
    ends_within_days: Optional[int] = Query(None, ge=0, le=60, description="running orders whose term ends within this many days"),
    q: Optional[str] = Query(None, max_length=20, description="the start of an order code"),
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0),
    admin: AdminUser = Depends(require_permission("bookings.read")),
    db: Session = Depends(get_db),
) -> Any:
    return orders.admin_list(db, admin, status=status, payment_status=payment_status, refund_required=refund_required,
                             patient_id=patient_id, q=q, limit=limit, offset=offset, is_renewal=is_renewal,
                             ends_within_days=ends_within_days)


@router.get("/{order_id}", response_model=AdminOrderDetail, summary="One care package order, with its pay terms")
def get_order(order_id: UUID, admin: AdminUser = Depends(require_permission("bookings.read")), db: Session = Depends(get_db)) -> Any:
    try:
        return orders.admin_detail(db, order_id, admin)
    except orders.OrderError as exc:
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message})
