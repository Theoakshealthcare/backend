"""Care packages for the patient app: the catalogue, a quote (slice 1) and the order with its payment (slice 3).

The catalogue and the quote need a signed-in app user (like ``GET /booking/services``); the order endpoints need a patient. Every
amount is integer kobo, every plan price is per month. ``POST /packages/quote`` is a POST only because the selection is a list; it
changes nothing (like ``POST /booking/preview``). ``POST /packages/orders`` re-prices on the server and starts the Paystack payment.
"""

from typing import Any, Optional
from uuid import UUID

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_patient, get_current_user, get_db
from app.db.models.user import User
from app.schemas.care_package import (
    PackageCancelIn, CancelPreviewOut, CancelResultOut, CatalogueOut, OrderCreatedOut, OrderCreateIn, OrderListOut, OrderOut, OrderVerifyOut, PatientVisitsOut, PaymentLinkIn, QuoteIn, QuoteOut)
from app.services import care_package_cancel
from app.services import care_package_orders as orders
from app.services import care_package_payment as payment
from app.services import care_package_visits, care_packages

router = APIRouter()


@router.get("/catalogue", response_model=CatalogueOut, summary="Care packages on offer: plans, tasks, conditions, add-ons, discounts")
def get_catalogue(_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> Any:
    """The three package families with their tiers (monthly prices in kobo), the carer and nurse task lists, the common
    conditions, the monthly add-ons, the upfront-term discounts and the VIP WhatsApp contact. The app never sends a provider
    category: the server derives the family from the tasks and conditions (`POST /packages/quote`)."""
    return care_packages.catalogue(db)


@router.post(
    "/quote", response_model=QuoteOut, summary="Which package fits this selection, and what it costs",
    responses={422: {"description": "detail.code: no_tasks_selected, unknown_task, unknown_condition, unknown_addon, "
                                    "addon_not_available, tier_unavailable, package_unavailable, invalid_term"}})
def post_quote(body: QuoteIn, _user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> Any:
    """The server picks the family from the tasks and conditions, then prices every tier of it for the term and add-ons
    (and returns the one in `tier` as `selected`). The discount is a flat amount per order for paying 3, 6 or 9+ months upfront."""
    try:
        return care_packages.quote(
            db, task_codes=body.task_codes, condition_codes=body.condition_codes, term_months=body.term_months,
            addon_codes=body.addon_codes, tier=body.tier)
    except care_packages.QuoteError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": exc.code, "message": exc.message})


# --- orders (slice 3) -----------------------------------------------------------------------------------------------------------
def _http(exc: orders.OrderError) -> HTTPException:
    return HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message, **exc.extra})


_ORDER_ERRORS = {
    404: {"description": "detail.code order_not_found (also for another patient's order) or patient_profile_not_found"},
    409: {"description": "detail.code idempotency_key_reused, price_changed (detail.current_total_kobo), order_already_paid, "
                         "order_not_payable, payment_window_expired, payment_link_in_progress or payment_under_review; "
                         "renewing (`renews_order_id`): order_not_renewable, renewal_not_open (detail.opens_on), already_renewed (detail.renewal_order_id)"},
    422: {"description": "detail.code: the quote's codes (no_tasks_selected, unknown_task, unknown_condition, unknown_addon, "
                         "addon_not_available, tier_unavailable, package_unavailable, invalid_term) or choice_required, invalid_choice, "
                         "choice_not_needed, invalid_start_date; anything else in the body is a plain validation error"},
    503: {"description": "detail.code payment_check_unavailable, payment_link_unavailable or pay_terms_unavailable; nothing changed, retry"},
}


@router.post(
    "/orders", response_model=OrderCreatedOut, status_code=status.HTTP_201_CREATED, responses=_ORDER_ERRORS,
    summary="Buy a care package: the server prices it, then starts the Paystack payment")
def create_order(response: Response, body: OrderCreateIn, user: User = Depends(get_current_patient), db: Session = Depends(get_db)) -> Any:
    """Re-prices the selection with the live catalogue (the same function as the quote), snapshots the price, term, discount,
    add-ons, tasks, conditions, choices and the provider pay shares onto a new order, and returns it with `payment_url` (the
    Paystack checkout). The order is `pending_payment` until the payment is confirmed (webhook, or `verify-payment`); unpaid after
    `payment_expires_at` it expires. **201** for a new order, **200** when the same `idempotency_key` and request were already
    made (the first order comes back, never a second). The body has no price and no patient: anything unlisted is a 422. If
    `expected_total_kobo` is sent and is no longer the server's total: 409 `price_changed`, nothing created.

    **Renewing.** Send `renews_order_id` to renew a paid, running order with the tier, term, tasks and add-ons in this body (the patient may
    change them). The new term starts the day the old one ends and the link works until then; a renewal of that order that is not paid yet
    (the one made automatically a week before the end) is replaced; one that is paid is 409 `already_renewed`."""
    try:
        order, created = orders.create_order(db, user, body)
        payment_error = payment.start_payment(db, order, body.channels) if created else None
    except orders.OrderError as exc:
        raise _http(exc)
    if not created:
        response.status_code = status.HTTP_200_OK
    out = orders.view(order)
    out["payment_error"] = payment_error
    return out


@router.get("/orders", response_model=OrderListOut, summary="My package orders, newest first")
def list_orders(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0),
                user: User = Depends(get_current_patient), db: Session = Depends(get_db)) -> Any:
    try:
        items, total = orders.list_own(db, user, limit, offset)
    except orders.OrderError as exc:
        raise _http(exc)
    return {"items": [orders.view(o) for o in items], "total": total, "limit": limit, "offset": offset}


@router.get("/orders/{order_id}", response_model=OrderOut, responses={404: _ORDER_ERRORS[404]}, summary="One of my package orders")
def get_order(order_id: UUID, user: User = Depends(get_current_patient), db: Session = Depends(get_db)) -> Any:
    try:
        return orders.view(orders.get_own(db, user, order_id))
    except orders.OrderError as exc:
        raise _http(exc)


@router.get("/orders/{order_id}/visits", response_model=PatientVisitsOut, responses={404: _ORDER_ERRORS[404]},
            summary="The specialist and add-on visits of one of my package orders")
def get_order_visits(order_id: UUID, user: User = Depends(get_current_patient), db: Session = Depends(get_db)) -> Any:
    """Every visit the package includes (and the add-ons I bought), month by month, with its status and, once Oakly sets it, the date and
    the provider. A visit starts `pending_schedule`: Oakly contacts the patient to agree a date. Empty until the order is paid, and for a
    package with no visits. Never shows what a provider is paid."""
    try:
        return care_package_visits.patient_visits(db, orders.get_own(db, user, order_id))
    except orders.OrderError as exc:
        raise _http(exc)


@router.get("/orders/{order_id}/cancellation-preview", response_model=CancelPreviewOut, responses={404: _ORDER_ERRORS[404]},
            summary="What cancelling this order would do, before the patient confirms")
def get_cancellation_preview(order_id: UUID, user: User = Depends(get_current_patient), db: Session = Depends(get_db)) -> Any:
    """For the "Cancel package" confirmation screen. A paid order keeps serving the month that has started (`effective_on` is its last day);
    the months after it are cancelled; the unused months are refunded at the monthly price, less the upfront term discount that no longer
    applies (`unused_value_kobo`, `discount_clawed_back_kobo`, `refund_kobo`). **`refund_kobo` is a suggestion: a person at Oakly approves the
    refund and may approve less.** `can_cancel` false says why in `blocked_code`."""
    try:
        return care_package_cancel.preview(db, orders.get_own(db, user, order_id))
    except orders.OrderError as exc:
        raise _http(exc)


@router.post("/orders/{order_id}/cancel", response_model=CancelResultOut, responses={
    404: _ORDER_ERRORS[404],
    409: {"description": "detail.code order_not_cancellable, nothing_to_cancel (last month), renewal_paid (cancel the paid renewal first; detail.renewal_order_id)"},
    503: {"description": "detail.code payment_check_unavailable (an unpaid order: Paystack could not be asked whether it was paid); nothing changed"}},
    summary="Cancel a package: it ends with the month that has started; the unused months are refunded after approval")
def cancel_order(order_id: UUID, body: Optional[PackageCancelIn] = Body(None), user: User = Depends(get_current_patient),
                 db: Session = Depends(get_db)) -> Any:
    """Cancels the order. **A paid package keeps serving the month that has started; the later months are cancelled** (their carers
    released, their visits cancelled) and a refund REQUEST for the unused months is created: a person at Oakly approves it, nothing is
    refunded automatically. An unpaid order is just closed. Repeating the call changes nothing (`outcome: already_cancelled`). Read the
    result in `order.cancellation`."""
    try:
        patient = orders.patient_of(db, user)
        result = care_package_cancel.cancel(db, order_id, by="patient", reason=body.reason if body else None, patient_id=patient.id)
        db.expire_all()
        return {"outcome": result["outcome"], "order": orders.view(orders.get_own(db, user, order_id))}
    except orders.OrderError as exc:
        raise _http(exc)


@router.post("/orders/{order_id}/payment-link", response_model=OrderOut, responses=_ORDER_ERRORS,
             summary="Get the Pay now link of an order that is not paid yet")
def get_payment_link(order_id: UUID, body: Optional[PaymentLinkIn] = Body(None), user: User = Depends(get_current_patient),
                     db: Session = Depends(get_db)) -> Any:
    """The checkout link of an unpaid order, so it survives an app restart (read `payment_url`). Paystack is asked first whether
    the order was already paid (a late webhook): if so it is settled and the answer is 409 `order_already_paid`. The order keeps its
    one Paystack reference, so Paystack can charge it only once. `channels` only applies when the server has to make a new link."""
    try:
        order = payment.issue_link(db, user, order_id, channels=body.channels if body else None)
    except orders.OrderError as exc:
        raise _http(exc)
    db.refresh(order)
    return orders.view(order)


@router.post("/orders/{order_id}/verify-payment", response_model=OrderVerifyOut, responses=_ORDER_ERRORS,
             summary="Ask Paystack whether the order was paid, and settle it if so (the reconcile call)")
def verify_payment(order_id: UUID, user: User = Depends(get_current_patient), db: Session = Depends(get_db)) -> Any:
    """Call this when the patient returns from the checkout page. The same settlement the webhook runs, so calling it after the
    webhook, or twice, changes nothing. `outcome`: `paid` (settled now), `already_paid`, `pending` (not paid yet), `paid_after_expiry`
    (money arrived after the order expired: support will contact the patient) or `amount_mismatch` (a manual review)."""
    try:
        order = orders.get_own(db, user, order_id)
        was_paid = order.payment_status == orders.PAYMENT_PAID
        db.rollback()
        settled = None if was_paid else payment.verify_and_settle(db, order_id)
    except orders.OrderError as exc:
        raise _http(exc)
    if settled == payment.SettleOutcome.UNREACHABLE:
        raise _http(orders.OrderError(503, "payment_check_unavailable",
                                      "We could not check your payment with our payment provider. Please try again in a moment."))
    db.expire_all()
    order = orders.get_own(db, user, order_id)
    outcome = {None: "already_paid" if was_paid else "pending", payment.SettleOutcome.PAID: "paid",
               payment.SettleOutcome.ALREADY_PAID: "already_paid", payment.SettleOutcome.AMOUNT_MISMATCH: "amount_mismatch",
               payment.SettleOutcome.PAID_NOT_ACTIVATED: "paid_after_expiry", payment.SettleOutcome.NOT_FOUND: "pending"}[settled]
    return {"outcome": outcome, "order": orders.view(order)}
