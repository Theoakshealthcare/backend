"""Paying a care package order: the pay-link, the ONE settlement path, the reconcile (verify) path and the unpaid expiry.

It mirrors ``booking_payment`` and ``booking_payment_link`` (same Paystack service, same advisory-lock shape, same rule that
Paystack is asked before a link is handed out) with the order's own rules:

* **One settlement function.** ``settle_order_payment`` is called by the Paystack webhook and by ``verify_and_settle`` (the
  patient's reconcile call), so they cannot drift apart. It locks the order row, so concurrent callers serialise.
* **Idempotent.** An order whose payment is already ``paid`` is a no-op: a replayed webhook, a verify after the webhook, or two
  webhooks at once change nothing and move no state a second time.
* **The amount and currency are checked against the snapshot.** The kobo Paystack reports must equal ``total_kobo`` exactly (an
  integer, never a bool or None) and the currency must be NGN. Otherwise the order is NOT marked paid, the discrepancy is recorded in
  ``payment_failure_reason``, and the order is flagged ``refund_required`` (``payment_amount_mismatch``): Paystack holds money
  that matches nothing, and a person must see it. The flag survives expiry.
* **A payment for an order that can no longer take it** (``expired`` or ``cancelled``) is recorded as received and flagged
  ``refund_required`` for a person to handle; the order does not come back to life and nothing is refunded or credited here.
* **One reference per order** (``PKG_...``): Paystack charges a reference once, so two links can never charge twice.
"""

import logging
import uuid
from datetime import datetime
from enum import Enum
from typing import Any, Dict, Optional, Sequence

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.patient import Patient
from app.db.models.user import User
from app.services import care_package_orders as orders
from app.services import care_package_staffing as staffing
from app.services import care_package_visits as visits
from app.services.paystack import PaystackService, paystack_email_for

logger = logging.getLogger(__name__)

REASON_AFTER_EXPIRY, REASON_AFTER_CANCEL = "paid_after_expiry", "paid_after_cancellation"
REASON_MISMATCH = "payment_amount_mismatch"
CURRENCY = "NGN"


class SettleOutcome(str, Enum):
    NOT_FOUND = "not_found"
    ALREADY_PAID = "already_paid"
    AMOUNT_MISMATCH = "amount_mismatch"
    PAID = "paid"  # pending_payment -> active, now
    PAID_NOT_ACTIVATED = "paid_not_activated"  # money received for an expired or cancelled order: flagged, not reinstated
    UNREACHABLE = "unreachable"  # verification only: Paystack could not be asked, so "not paid" is NOT known


def _whole_kobo(value: Any) -> Optional[int]:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def settle_order_payment(db: Session, order_id: uuid.UUID, paid_kobo: Optional[int], now: Optional[datetime] = None,
                         fees_kobo: Optional[int] = None, *, currency: Optional[str]) -> SettleOutcome:
    now = now or datetime.utcnow()
    order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id)
             .with_for_update().populate_existing().first())
    if order is None:
        db.rollback()
        return SettleOutcome.NOT_FOUND

    if order.payment_status == orders.PAYMENT_PAID:
        db.rollback()
        return SettleOutcome.ALREADY_PAID

    paid = _whole_kobo(paid_kobo)
    if paid is None or paid != order.total_kobo or currency != CURRENCY:
        order.payment_failure_reason = (f"Amount mismatch: expected {order.total_kobo} kobo {CURRENCY}, "
                                        f"paystack reported {paid_kobo} {currency}")
        order.refund_required = True  # money is at Paystack that matches nothing: Finance must see it (and it survives expiry)
        order.refund_required_reason = REASON_MISMATCH
        db.commit()
        logger.error("Care package order %s payment mismatch: expected %s %s, got %s %s", order_id, order.total_kobo, CURRENCY,
                     paid_kobo, currency)
        return SettleOutcome.AMOUNT_MISMATCH

    order.payment_status = orders.PAYMENT_PAID
    order.paid_at, order.paid_kobo, order.payment_failure_reason = now, paid, None
    fee = _whole_kobo(fees_kobo)
    if fee is not None and fee >= 0:
        order.paystack_fee_kobo = fee
    # A renewal's deadline is the instant the old term ends: paid after it, the term it would start is gone (it would lose a day it paid for),
    # so it is not activated even if the expiry sweep has not run yet. Money is recorded and flagged below, like any payment after expiry.
    late_renewal = order.renews_order_id is not None and order.payment_expires_at <= now
    if late_renewal and order.status == orders.STATUS_PENDING_PAYMENT:
        order.status = orders.STATUS_EXPIRED
    activated = order.status == orders.STATUS_PENDING_PAYMENT
    made, dispatch_ids, created = staffing.MonthMade(), [], 0
    if activated:
        order.status = orders.STATUS_ACTIVE  # (an earlier unmatched payment's refund flag, if any, is left for a person to clear)
        # Staffing (slice 4a) is staged in a SAVEPOINT of this transaction: the first month's slots and child bookings are committed
        # with the payment, but a failure there is logged and never undoes the payment (``staff_paid_orders`` retries it).
        made = staffing.stage_first_month(db, order, now)
        visits.stage_rows(db, order)  # slice 5: the specialist and add-on visit rows of every month (no date, no booking yet)
        dispatch_ids, created = [b.id for b in made.to_dispatch], len(made.created)
    else:
        order.refund_required = True
        order.refund_required_reason = REASON_AFTER_EXPIRY if order.status == orders.STATUS_EXPIRED else REASON_AFTER_CANCEL
    db.commit()
    if not activated:
        logger.error("Care package order %s was %s but payment arrived; needs a manual review", order_id, order.status)
        return SettleOutcome.PAID_NOT_ACTIVATED
    logger.info("Care package order %s paid and active; %d child booking(s) created", order_id, created)
    staffing.start_dispatch_of(db, dispatch_ids)  # after the commit, like a paid booking: the tick retries a first wave that fails
    staffing.push_continuations(db, made.notices)  # a renewal's carers who continue (none for an ordinary order)
    return SettleOutcome.PAID


def record_payment_failed(db: Session, order_id: uuid.UUID, reason: Optional[str]) -> bool:
    """A failed charge on the order's reference. It only records why: the patient may try the same link again, and the order
    stays payable until its window closes. A paid order is never touched."""
    order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id)
             .with_for_update().populate_existing().first())
    if order is None or order.payment_status == orders.PAYMENT_PAID:
        db.rollback()
        return False
    order.payment_failure_reason = reason or "Payment failed"
    db.commit()
    return True


def verify_and_settle(db: Session, order_id: uuid.UUID) -> Optional[SettleOutcome]:
    """Ask Paystack whether this order was paid and, if so, settle it with the same function the webhook uses. ``UNREACHABLE``
    when Paystack could not be asked (callers must not treat that as "not paid"); None when there was nothing to settle (already
    paid, or Paystack says not paid). The HTTP call runs with no transaction open and no row lock held."""
    order = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).populate_existing().first()
    if order is None or order.payment_status == orders.PAYMENT_PAID:
        db.rollback()
        return None
    reference = order.paystack_reference
    db.rollback()
    verified = PaystackService().verify_transaction(reference)
    if verified.get("unreachable"):
        logger.warning("Care package order %s could not be verified: Paystack unreachable", order_id)
        return SettleOutcome.UNREACHABLE
    data = verified.get("data") or {}
    if not (verified.get("status") and data.get("status") == "success"):
        return None
    outcome = settle_order_payment(db, order_id, data.get("amount_kobo"), fees_kobo=data.get("fees_kobo"),
                                   currency=data.get("currency"))
    logger.info("Care package order %s verified with Paystack: %s", order_id, outcome.value)
    return outcome


# --- the pay-link -----------------------------------------------------------------------------------------------------------------
def _initialise(db: Session, order: CarePackageOrder, channels: Optional[Sequence[str]]) -> Dict[str, Any]:
    """Ask Paystack to start the transaction for the order's own reference and total. The amount, email and metadata always come
    from the order and its patient, never the client. No database writes."""
    patient = db.query(Patient).filter(Patient.id == order.patient_id).one()
    extra = {"channels": list(channels)} if channels else {}
    return PaystackService().initialize_transaction(
        email=paystack_email_for(patient), amount_kobo=order.total_kobo, reference=order.paystack_reference,
        callback_url=settings.PAYMENT_CALLBACK_URL,
        metadata={"order_id": str(order.id), "order_code": order.order_code, "patient_id": str(order.patient_id),
                  "kind": "care_package"},
        **extra)


def _store_link(db: Session, order: CarePackageOrder, payment: Dict[str, Any]) -> None:
    order.paystack_authorization_url = payment.get("authorization_url")
    order.paystack_access_code = payment.get("access_code")
    db.commit()
    db.refresh(order)


def start_payment(db: Session, order: CarePackageOrder, channels: Optional[Sequence[str]] = None) -> Optional[str]:
    """Start the payment of an order that was just created and keep the link. Returns None, or the reason Paystack gave when it
    would not start (the order stays as it is, payable: the patient asks for a link again)."""
    payment = _initialise(db, order, channels)
    if not payment.get("status") or not payment.get("authorization_url"):
        message = payment.get("message") or "Payment initialization failed"
        logger.warning("Care package order %s: Paystack would not start the payment: %s", order.order_code, message)
        return message
    _store_link(db, order, payment)
    return None


def _lock_key(order_id: uuid.UUID) -> int:
    """63 bits of the order id (a positive bigint) for the advisory lock; a collision only means a false "in progress"."""
    return int.from_bytes(order_id.bytes[:8], "big") >> 1


def _refuse_unpayable(order: CarePackageOrder, now: datetime) -> None:
    if order.payment_status == orders.PAYMENT_PAID:
        raise orders.OrderError(409, "order_already_paid", "This order is already paid.", payment_status=order.payment_status)
    if order.refund_required:  # a payment that matched nothing already came in on this reference
        raise orders.OrderError(409, "payment_under_review", "Your payment needs a manual check by our team. Please contact support.")
    if order.status != orders.STATUS_PENDING_PAYMENT:
        raise orders.OrderError(409, "order_not_payable", "This order can no longer be paid. Please make a new order.")
    if order.payment_expires_at <= now:
        raise orders.OrderError(409, "payment_window_expired",
                                "The time to pay for this order has run out. Please make a new order.")


def issue_link(db: Session, user: User, order_id: uuid.UUID, now: Optional[datetime] = None,
               channels: Optional[Sequence[str]] = None) -> CarePackageOrder:
    """The "Pay now" link of the patient's unpaid order, so it survives an app restart. Returns the order (read the link from
    its view) or raises ``OrderError``. Always ends its transaction, which releases the advisory lock.

    Paystack is asked first whether the order was already paid (a late webhook): if so it is settled and the answer is 409
    ``order_already_paid``; if Paystack cannot be asked nothing is issued (503), because not knowing is not "unpaid". The stored
    link is handed back when there is one (one reference per order: the first link wins, whatever ``channels`` says now); only an
    order with no stored link is initialised here."""
    now = now or datetime.utcnow()
    try:
        order = orders.get_own(db, user, order_id)
        _refuse_unpayable(order, now)  # cheap refusals first: no lock, no Paystack call
        got = db.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": _lock_key(order.id)}).scalar()
        if not got:
            raise orders.OrderError(409, "payment_link_in_progress",
                                    "We are already preparing your payment link. Please try again in a moment.")
        db.refresh(order)  # re-read under the lock: it may have been paid or expired while we waited
        _refuse_unpayable(order, now)

        verified = PaystackService().verify_transaction(order.paystack_reference)
        if verified.get("unreachable"):
            raise orders.OrderError(503, "payment_check_unavailable",
                                    "We could not check your payment with our payment provider. Please try again in a moment.")
        data = verified.get("data") or {}
        if verified.get("status") and data.get("status") == "success":
            _settle_and_refuse(db, order, data)

        if not order.paystack_authorization_url:
            payment = _initialise(db, order, channels)
            if not payment.get("status") or not payment.get("authorization_url"):
                logger.warning("Care package order %s: Paystack would not start a link: %s", order.order_code, payment.get("message"))
                raise orders.OrderError(503, "payment_link_unavailable",
                                        "We could not prepare your payment link right now. Please try again in a moment.")
            _store_link(db, order, payment)
        return order
    finally:
        db.rollback()  # no-op after a commit; releases the advisory lock on every other path


def _settle_and_refuse(db: Session, order: CarePackageOrder, data: Dict[str, Any]) -> None:
    """Paystack says it was paid: settle it the way the webhook would, then refuse (there is nothing left to pay). Always raises."""
    outcome = settle_order_payment(db, order.id, data.get("amount_kobo"), fees_kobo=data.get("fees_kobo"),
                                   currency=data.get("currency"))
    if outcome == SettleOutcome.AMOUNT_MISMATCH:
        raise orders.OrderError(409, "payment_under_review", "Your payment needs a manual check by our team. Please contact support.")
    raise orders.OrderError(409, "order_already_paid", "This order is already paid.", payment_status=orders.PAYMENT_PAID)


# --- expiry -----------------------------------------------------------------------------------------------------------------------
def _expired_filters(now: datetime):
    return (CarePackageOrder.status == orders.STATUS_PENDING_PAYMENT, CarePackageOrder.payment_status == orders.PAYMENT_PENDING,
            CarePackageOrder.payment_expires_at <= now)


def expire_unpaid_orders(db: Session, now: Optional[datetime] = None) -> int:
    """Expire the unpaid orders whose payment window closed. Each order is locked (SKIP LOCKED) and re-checked under the lock, so it
    cannot race a settlement: if the payment wins the order is paid and left alone; if the expiry wins, a late charge is still
    recorded by ``settle_order_payment`` (and flagged ``refund_required``). Running twice is a no-op."""
    now = now or datetime.utcnow()
    candidate_ids = [row.id for row in db.query(CarePackageOrder.id).filter(*_expired_filters(now))]
    db.rollback()  # end the read transaction; each order gets its own short one
    expired = 0
    for order_id in candidate_ids:
        try:
            order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id, *_expired_filters(now))
                     .with_for_update(skip_locked=True).populate_existing().first())
            if order is None:  # paid, expired already, or locked by someone else in the meantime
                db.rollback()
                continue
            order.status = orders.STATUS_EXPIRED
            db.commit()
            expired += 1
            logger.info("Care package order %s expired: payment not received in time", order.order_code)
        except Exception:
            db.rollback()
            logger.exception("expire_unpaid_orders failed for order %s", order_id)
    return expired
