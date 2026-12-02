"""Care package renewal (slice 7): the renewal order is made, priced and offered a week before the term ends.

Design: ``docs/plans/2026-11-30-care-packages.md`` section 6 "Renewal", 7 step 5, 11. Owner decisions of 2026-12-01 (final):

* **When.** ``CARE_PACKAGE_RENEWAL_LEAD_DAYS`` (7) before the order's last Lagos day, until that day: a running, paid order that has no
  renewal order yet. An order that HAS one, of any status, is left alone, so a renewal that expired unpaid is never made again (the
  package simply ends with its last month); the patient may still renew through the checkout (``renews_order_id``).
* **What.** The same selection, tier, term, add-ons, either/or picks and address, priced at the THEN-CURRENT catalogue (the patient sees the
  new price, and how it moved, before paying). It is an ordinary order made by ``care_package_orders._create``: the server prices it, it
  snapshots, it has its own Paystack reference. A plan or add-on that is no longer sold means no renewal is made (a person decides what to
  offer): logged, nothing created.
* **No charge without the patient.** Nothing is ever debited: the renewal is a pay link. Unpaid, it expires at the moment the old term
  ends (``renewal_expiry``) through the ordinary expiry sweep.
* **No gap, no overlap.** It starts the day after the old order's last day, whenever it is paid.
* **Same carers first.** Month 1 of a paid renewal pre-assigns each position to the carer who held it last term (see
  ``care_package_staffing.continuing_caregiver``).
* **Told once.** After a payment link exists the patient gets a push, an in-app notice and (verified address only) an e-mail. The claim is
  ``renewal_notified_at``, taken under the order's row lock before sending: a cron that runs twice, or two workers, send one set.
* **Idempotent and race-safe.** Each order is locked ``FOR UPDATE SKIP LOCKED`` and re-checked; the key ``renewal-<order id>`` and the
  database's one-live-renewal index are the backstops.
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import exists, text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.notification import Notification
from app.db.models.patient import Patient
from app.db.models.user import User
from app.services import care_package_orders as orders
from app.services import care_package_payment as payment
from app.services import email as email_service
from app.services import push as push_service

logger = logging.getLogger(__name__)

RENEWAL_NOTICE_TYPE = "package_renewal"
TARGET_PACKAGE_ORDER = "package_order"  # the screen the app opens from the notice


def _renewal_exists(order_id: uuid.UUID):
    sibling = CarePackageOrder.__table__.alias("renewal")
    return exists().where(sibling.c.renews_order_id == order_id)


def renew_due_orders(db: Session, now: Optional[datetime] = None) -> int:
    """Cron: make the renewal of every running, paid order inside its window that has none, then finish the automatic renewals still owed
    a payment link or a notice. Returns how many renewals were made now. Running it twice, or from two workers, makes nothing twice."""
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    lead = timedelta(days=settings.CARE_PACKAGE_RENEWAL_LEAD_DAYS)
    candidates = [row.id for row in db.query(CarePackageOrder.id).filter(
        CarePackageOrder.status == orders.STATUS_ACTIVE, CarePackageOrder.payment_status == orders.PAYMENT_PAID,
        CarePackageOrder.ends_on >= today, CarePackageOrder.ends_on <= today + lead, ~_renewal_exists(CarePackageOrder.id))]
    db.rollback()
    made = 0
    for order_id in candidates:
        try:
            old = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id, CarePackageOrder.status == orders.STATUS_ACTIVE)
                   .with_for_update(skip_locked=True).populate_existing().first())
            if old is None or db.query(CarePackageOrder.id).filter(CarePackageOrder.renews_order_id == old.id).first() is not None:
                db.rollback()  # locked by someone else, or a renewal appeared since the candidate query
                continue
            if not db.query(User.is_active).join(Patient, Patient.user_id == User.id).filter(Patient.id == old.patient_id).scalar():
                db.rollback()  # a closed account is not offered a renewal
                continue
            _, created = orders.create_renewal(db, old, now)  # commits (which releases the lock)
            made += 1 if created else 0
        except orders.OrderError as exc:
            db.rollback()
            logger.warning("Care package order %s was not renewed automatically (%s): a person decides what to offer the patient",
                           order_id, exc.code)
        except Exception:
            db.rollback()
            logger.exception("renewal failed for order %s", order_id)
    finish_renewals(db, now)
    return made


# --- the payment link and the notice ----------------------------------------------------------------------------------------------------
def _unfinished(db: Session, now: datetime) -> List[uuid.UUID]:
    rows = db.query(CarePackageOrder.id).filter(
        CarePackageOrder.renews_order_id.isnot(None), CarePackageOrder.idempotency_key.like(orders.AUTO_RENEWAL_KEY_PREFIX + "%"),
        CarePackageOrder.status == orders.STATUS_PENDING_PAYMENT, CarePackageOrder.payment_status == orders.PAYMENT_PENDING,
        CarePackageOrder.renewal_notified_at.is_(None), CarePackageOrder.payment_expires_at > now).all()
    db.rollback()
    return [r.id for r in rows]


def finish_renewals(db: Session, now: Optional[datetime] = None) -> int:
    """Give every automatic renewal that has no link its payment link (Paystack is asked outside any row lock, one reference per order), and
    tell the patient about every one that has a link and has not been told. Returns how many patients were told now."""
    now = now or datetime.utcnow()
    told = 0
    for order_id in _unfinished(db, now):
        try:
            if _ensure_link(db, order_id, now) and notify_patient(db, order_id, now):
                told += 1
        except Exception:
            db.rollback()
            logger.exception("finishing renewal %s failed", order_id)
    return told


def _ensure_link(db: Session, order_id: uuid.UUID, now: datetime) -> bool:
    """True when the renewal has a payment link (made now or before). An advisory lock keeps two workers from asking Paystack for the same
    reference at once; Paystack not answering leaves the renewal as it is for the next run."""
    got = db.execute(text("SELECT pg_try_advisory_xact_lock(:key)"), {"key": payment._lock_key(order_id)}).scalar()
    try:
        if not got:
            return False
        order = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).populate_existing().first()
        if order is None or not orders.is_payable(order, now):
            return False
        if order.paystack_authorization_url:
            return True
        return payment.start_payment(db, order) is None  # commits on success
    finally:
        db.rollback()


def _facts(db: Session, order: CarePackageOrder) -> Dict[str, Any]:
    old = db.get(CarePackageOrder, order.renews_order_id)
    return {"old": old, "change": orders._monthly_total(order) - orders._monthly_total(old) if old is not None else 0}


def _naira(kobo: int) -> str:
    whole, rest = divmod(abs(int(kobo)), 100)
    return f"N{whole:,}" + (f".{rest:02d}" if rest else "")


def notice_text(db: Session, order: CarePackageOrder) -> Dict[str, Any]:
    """The words of the push and the e-mail. The push is lock-screen safe (no amount, no address, no health data); the e-mail carries the
    price, how it moved and the link."""
    facts = _facts(db, order)
    old, change = facts["old"], facts["change"]
    ends = old.ends_on if old is not None else order.starts_on - timedelta(days=1)
    push_body = f"Your care package ends on {ends:%d %b}. Renew now to keep your care going without a gap."
    move = ("The monthly price is the same as before." if change == 0 else
            f"The monthly price has {'gone up' if change > 0 else 'come down'} by {_naira(change)} since you last paid.")
    paragraphs = [
        f"Your care package {old.order_code if old is not None else ''} ends on {ends:%a %d %b %Y}. Renew it to carry on from "
        f"{order.starts_on:%a %d %b %Y} with no gap, and your carers will be offered the next term first.",
        f"{order.term_months} month{'s' if order.term_months != 1 else ''}, {order.plan_snapshot['display_name']}: {_naira(order.total_kobo)}. {move}",
        "Nothing is charged unless you pay the link. If you do not, your package simply ends on its last day.",
    ]
    return {"push_title": "Time to renew your care package", "push_body": push_body, "heading": "Renew your care package",
            "subject": "Renew your care package", "paragraphs": paragraphs,
            "facts": [("Renewal", order.order_code), ("Term", f"{order.term_months} month(s), from {order.starts_on:%d %b %Y} to {order.ends_on:%d %b %Y}"),
                      ("Total", _naira(order.total_kobo)), ("Previous total", _naira(old.total_kobo) if old is not None else "-"),
                      ("Pay by", f"{ends:%d %b %Y}")]}


def notify_patient(db: Session, order_id: uuid.UUID, now: Optional[datetime] = None) -> bool:
    """Tell the patient their renewal is ready, ONCE. The claim (``renewal_notified_at``) is committed before anything is sent, so a crash
    loses a notice rather than sending two. Push, feed row and e-mail are each best effort. Returns True when this call made the claim."""
    now = now or datetime.utcnow()
    order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id).with_for_update(skip_locked=True)
             .populate_existing().first())
    if (order is None or order.renewal_notified_at is not None or not order.paystack_authorization_url
            or not orders.is_payable(order, now)):
        db.rollback()
        return False
    patient = db.get(Patient, order.patient_id)
    user = db.query(User).filter(User.id == patient.user_id, User.is_active.is_(True)).first() if patient is not None else None
    url, code, oid = order.paystack_authorization_url, order.order_code, str(order.id)
    words = notice_text(db, order)
    order.renewal_notified_at = now
    db.commit()  # the claim
    if user is None:
        return True
    user_id, email, full_name, verified = user.id, user.email, user.full_name, user.is_verified
    try:
        db.add(Notification(user_id=user_id, type=RENEWAL_NOTICE_TYPE, title=words["push_title"], body=words["push_body"],
                            data={"order_id": oid, "target": TARGET_PACKAGE_ORDER}, created_at=now))
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("renewal feed row for order %s failed", code, exc_info=True)
    push_service.get_push_service().send_to_users(db, [user_id], title=words["push_title"], body=words["push_body"],
                                                  data={"type": RENEWAL_NOTICE_TYPE, "order_id": oid})  # never raises
    if verified and (email or "").strip():  # only a verified address, like every patient e-mail
        try:
            first = (full_name or "").split()[0] if (full_name or "").split() else "there"
            html = email_service.render_template("patient_booking", {
                "project_name": settings.PROJECT_NAME, "heading": words["heading"], "first_name": first,
                "paragraphs": tuple(words["paragraphs"]) + (f"Pay here: {url}",), "facts": tuple(words["facts"]), "booking_code": code})
            email_service.send_email(email.strip(), f"{settings.PROJECT_NAME} - {words['subject']}", html)
        except Exception:
            logger.warning("renewal e-mail for order %s failed", code, exc_info=True)
    return True
