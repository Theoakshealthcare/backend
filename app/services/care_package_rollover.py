"""Care package monthly rollover (slice 6): month k+1's slots and child bookings, created about a week before month k ends.

Design: ``docs/plans/2026-11-30-care-packages.md`` 7 step 5 and 8, 11 (a caregiver who left for good), 14 question 7. Slice 4a staffs month 1
at payment; this slice staffs every later month of the term, so a 6-month order is not left with one month of care.

* **When.** Month ``m`` (2 to the term) is due ``CARE_PACKAGE_ROLLOVER_LEAD_DAYS`` (7) days before its first Lagos day, and until its last
  day. A month that has already ended is not created (nobody can work it); one with no day left to schedule is logged. Months are created in
  order, and only once month 1 has slots (an order whose month 1 failed to staff is left to ``staff_paid_orders``). A month the cron
  missed entirely does not block the later ones: they are created, without a previous holder to continue (ordinary dispatch).
* **Who.** For each position (kind and ordinal) of the new month, the caregiver who holds it in the previous month is **pre-assigned** when
  they are still approved, their account is open, they still hold the skill and they do not already hold another position of this order
  that month (``care_package_staffing.continuing_caregiver``): the child is created ``accepted`` with a fresh visit code and both sides
  are told. Anyone else (the position was unfilled, or the caregiver left, was suspended, lost the skill) goes through the ordinary
  dispatch, exactly like month 1. "Available" here means eligible to be assigned: matching has no calendar of a caregiver's other work
  (any booking is matched on skill, distance and a fresh location), so a clash with other work is not detected and is the caregiver's
  to raise through the ordinary drop-out.
* **Built from what was SOLD.** Pattern, minutes and pay come from the order's snapshots (``plan_snapshot.slot_schedule``, ``pay_terms``),
  never from today's settings or weights; the visits are capped to what is left of the month's own window from their first day (February,
  a month created late), so two months' visits never overlap for one caregiver.
* **Idempotent and race-safe.** Each order is locked ``FOR UPDATE SKIP LOCKED`` and re-checked; slots are get-or-create under
  ``(order, month, kind, ordinal)``. A second run, or two workers, create nothing twice.
* **Money.** Nothing here credits anyone. Each child carries ``service_fee_kobo`` = the position's ``provider_pay_kobo`` with
  ``visit_share_percent`` 100, so the existing earnings code credits exactly that share when the child closes (design 8).
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_slot import CarePackageSlot
from app.services import care_package_staffing as staffing
from app.services import care_package_visits as visits
from app.services import care_package_orders as orders

logger = logging.getLogger(__name__)


def months_due(order: CarePackageOrder, today) -> List[int]:
    """The later months (2 to the term) that are due today: inside the lead window and not yet over."""
    lead = timedelta(days=settings.CARE_PACKAGE_ROLLOVER_LEAD_DAYS)
    due = []
    for month in range(2, order.term_months + 1):
        start, end = visits.month_window(order, month)
        if start - lead <= today <= end:
            due.append(month)
    return due


def first_visit_day(order: CarePackageOrder, month_index: int, now: datetime):
    """The day month ``month_index``'s visits begin: its first day, but never earlier than tomorrow (Lagos)."""
    start, _ = visits.month_window(order, month_index)
    return max(start, orders.home_today(now) + timedelta(days=1))


def roll_order(db: Session, order: CarePackageOrder, now: datetime) -> Dict[str, Any]:
    """Create the due months of one locked order. Flushes; the caller commits and then sends ``dispatch_ids`` and ``notices``.
    Returns ``{"dispatch_ids": [...], "notices": [...], "months": [...]}``."""
    today = orders.home_today(now)
    result: Dict[str, Any] = {"dispatch_ids": [], "notices": [], "months": []}
    for month in months_due(order, today):
        if db.query(CarePackageSlot.id).filter(CarePackageSlot.order_id == order.id, CarePackageSlot.month_index == 1).first() is None:
            break  # month 1 is staff_paid_orders' to make; nothing after it until it exists
        _, end = visits.month_window(order, month)
        first = first_visit_day(order, month, now)
        if first > end:  # the month's last day is tomorrow or past: no visit can be scheduled in it
            logger.warning("Care package order %s: month %d has no day left to staff (first possible visit %s, month ends %s)",
                           order.order_code, month, first, end)
            continue
        made = staffing.create_month(db, order, month, now, start_date=first, continue_previous=True)
        if made.created:
            result["months"].append(month)
        result["dispatch_ids"] += [b.id for b in made.to_dispatch]
        result["notices"] += made.notices
    return result


def rollover_due_orders(db: Session, now: Optional[datetime] = None) -> int:
    """Cron: roll every active, paid, multi-month order whose next month is due. Returns how many orders got a new month. Running it
    twice, or from two workers, creates nothing twice."""
    now = now or datetime.utcnow()
    today = orders.home_today(now)
    candidates = [row.id for row in db.query(CarePackageOrder.id).filter(
        CarePackageOrder.status == orders.STATUS_ACTIVE, CarePackageOrder.payment_status == orders.PAYMENT_PAID,
        CarePackageOrder.term_months > 1, CarePackageOrder.ends_on >= today)]
    db.rollback()
    rolled = 0
    for order_id in candidates:
        result: Optional[Dict[str, Any]] = None
        try:
            order = (db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id, CarePackageOrder.status == orders.STATUS_ACTIVE)
                     .with_for_update(skip_locked=True).populate_existing().first())
            if order is None:
                db.rollback()
                continue
            result = roll_order(db, order, now)
            db.commit()
        except Exception:
            db.rollback()
            logger.exception("rollover failed for order %s", order_id)
            continue
        if result["months"]:
            rolled += 1
            logger.info("Care package order %s: month(s) %s staffed", order_id, result["months"])
        staffing.start_dispatch_of(db, result["dispatch_ids"])
        staffing.push_continuations(db, result["notices"])
    return rolled
