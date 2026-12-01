"""Admin read of care package orders (slice 3). Reading needs ``bookings.read`` (the same people who read bookings). No action here:
staffing, cancelling and refunding are later slices."""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from fastapi import Request

from app.schemas.care_package import AdminCancelIn, AdminOrderDetail, AdminOrderList, CancelPreviewOut
from app.services import care_package_cancel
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


def _http(exc: orders.OrderError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.extra})


@router.get("/{order_id}/cancellation-preview", response_model=CancelPreviewOut, summary="What cancelling this order would do")
def cancellation_preview(order_id: UUID, admin: AdminUser = Depends(require_permission("bookings.read")), db: Session = Depends(get_db)) -> Any:
    from app.db.models.care_package_order import CarePackageOrder
    order = db.get(CarePackageOrder, order_id)
    if order is None:
        raise HTTPException(404, detail={"code": "order_not_found", "message": "We could not find that order."})
    return care_package_cancel.preview(db, order)


@router.post("/{order_id}/cancel", summary="Cancel an order on the patient's behalf (audited; the refund still needs a second admin to approve)")
def cancel_order(order_id: UUID, body: AdminCancelIn, request: Request, admin: AdminUser = Depends(require_permission("bookings.cancel")),
                 db: Session = Depends(get_db)) -> Any:
    """Same rules as the patient's cancel. The refund request is raised as STAFF, so a different admin must approve it (RF-D11); it still goes
    through the Finance limit like any refund. A reason is required and is audited (`package_order.cancel`)."""
    try:
        result = care_package_cancel.cancel(db, order_id, by="admin", reason=body.reason, admin=admin, request=request)
        db.expire_all()
        return {"outcome": result["outcome"], "order": orders.admin_detail(db, order_id, admin)}
    except orders.OrderError as exc:
        raise _http(exc)
