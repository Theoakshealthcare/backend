"""Admin read of care package orders (slice 3). Reading needs ``bookings.read`` (the same people who read bookings). No action here:
staffing, cancelling and refunding are later slices."""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from fastapi import Request

from app.schemas.care_package import AdminCancelIn, AdminOrderRefundIn, AdminOrderDetail, AdminOrderList, CancelPreviewOut, UnfilledOut
from app.services import care_package_cancel, care_package_unfilled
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


@router.post("/{order_id}/refund-request", status_code=201,
             summary="Raise a refund for an order that is not running (money that arrived after it expired or was cancelled)")
def raise_order_refund(order_id: UUID, body: AdminOrderRefundIn, request: Request,
                       admin: AdminUser = Depends(require_permission("refunds.request")), db: Session = Depends(get_db)) -> Any:
    """The way back for an order flagged `refund_required` (a payment that arrived after it expired or was cancelled) or a cancelled one
    whose request was never made. It waits in the refund queue for a DIFFERENT admin to approve (RF-D11). Amount in kobo, at most what is
    left to refund."""
    from app.services import refunds
    try:
        refund = refunds.request_order_refund(db, order_id=order_id, amount_kobo=body.amount_kobo, reason_code=body.reason_code,
                                              note=body.note, admin=admin, request=request)
    except refunds.RefundNotFound as exc:
        raise HTTPException(404, detail={"code": "order_not_found", "message": exc.message})
    except refunds.RefundConflict as exc:
        raise HTTPException(409, detail={"code": "refund_in_progress", "message": exc.message})
    except refunds.RefundInvalid as exc:
        raise HTTPException(422, detail={"code": "refund_invalid", "message": exc.message})
    return {"refund_id": str(refund.id), "status": refund.status, "suggested_kobo": refund.suggested_amount_kobo}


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


def _order_or_404(db: Session, order_id: UUID):
    from app.db.models.care_package_order import CarePackageOrder
    order = db.get(CarePackageOrder, order_id)
    if order is None:
        raise HTTPException(404, detail={"code": "order_not_found", "message": "We could not find that order."})
    return order


@router.get("/{order_id}/unfilled-slots", response_model=UnfilledOut, summary="Month-1 places nobody took, the extension, and the refund option")
def unfilled_slots(order_id: UUID, admin: AdminUser = Depends(require_permission("bookings.read")), db: Session = Depends(get_db)) -> Any:
    return care_package_unfilled.view(db, _order_or_404(db, order_id))


@router.post("/{order_id}/slots/{slot_id}/cancel",
             summary="Cancel a place nobody ever filled on the patient's behalf (audited; the refund needs a second admin to approve)")
def cancel_unfilled_slot(order_id: UUID, slot_id: UUID, body: AdminCancelIn, request: Request,
                         admin: AdminUser = Depends(require_permission("bookings.cancel")), db: Session = Depends(get_db)) -> Any:
    """Same rules as the patient's. The refund request is raised as STAFF, so a different admin approves it (RF-D11). Audited
    (`package_order.cancel_unfilled_slot`)."""
    try:
        result = care_package_unfilled.cancel_position(db, order_id, slot_id, by="admin", reason=body.reason, admin=admin, request=request)
        db.expire_all()
        return {"outcome": result["outcome"], "refund_id": result["refund_id"], "suggested_refund_kobo": result["suggested_refund_kobo"],
                "unfilled": care_package_unfilled.view(db, _order_or_404(db, order_id))}
    except orders.OrderError as exc:
        raise _http(exc)


@router.post("/{order_id}/cancel-unfilled",
             summary="Cancel the whole order because nobody ever filled any place, on the patient's behalf (audited; second admin approves the refund)")
def cancel_unfilled_order(order_id: UUID, body: AdminCancelIn, request: Request,
                          admin: AdminUser = Depends(require_permission("bookings.cancel")), db: Session = Depends(get_db)) -> Any:
    try:
        result = care_package_cancel.cancel(db, order_id, by="admin", reason=body.reason, admin=admin, request=request, unfilled=True)
        db.expire_all()
        return {"outcome": result["outcome"], "order": orders.admin_detail(db, order_id, admin)}
    except orders.OrderError as exc:
        raise _http(exc)
