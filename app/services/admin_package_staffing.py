"""The admin staffing queue of care packages (slice 4b): every slot of a paid, running order that still needs a caregiver, across orders,
soonest first. Reading needs ``bookings.read``. Assigning is the existing booking assign action on the slot's ``booking_id`` (it
refuses a caregiver who holds another slot of the order or lacks the slot's skill); this module only lists.

Which slots: ``unfilled`` (dispatch ended with nobody), ``replacing`` (the caregiver dropped out, a replacement is being found) and
``open`` (still being offered; ``waiting_minutes`` says for how long, so an admin can act before dispatch gives up). A month-1 slot that
nobody took within ``CARE_PACKAGE_STAFFING_GRACE_DAYS`` is ``overdue`` (the alert of ``care_package_unfilled`` fired) and is listed first.
"""

from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import case
from sqlalchemy.orm import Session

from app.db.models.admin import AdminUser
from app.db.models.booking import Booking
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_slot import NEEDS_STAFF, CarePackageSlot
from app.db.models.patient import Patient
from app.db.models.user import User
from app.services.admin_bookings import _minutes, _party
from app.services.admin_manual_offers import pending_manual_offers

# Most urgent first: nobody took it, then a caregiver left, then still being offered.
_URGENCY = {"unfilled": 0, "replacing": 1, "open": 2}


def staffing_queue(db: Session, admin: AdminUser, *, status: Optional[str], limit: int, offset: int,
                   overdue: Optional[bool] = None) -> Dict[str, Any]:
    now = datetime.utcnow()
    wanted = [status] if status else list(NEEDS_STAFF)
    query = (db.query(CarePackageSlot, CarePackageOrder, Booking, Patient, User.phone_number)
             .join(CarePackageOrder, CarePackageOrder.id == CarePackageSlot.order_id)
             .join(Booking, Booking.id == CarePackageSlot.booking_id)
             .join(Patient, Patient.id == CarePackageOrder.patient_id)
             .join(User, User.id == Patient.user_id)
             .filter(CarePackageSlot.status.in_(wanted), CarePackageOrder.status.in_(("active", "cancelled")),  # a cancelled order still serves its used months
                     CarePackageOrder.payment_status == "paid"))
    if overdue is not None:  # the unfilled alert fired: nobody ever took the slot within the grace days (care_package_unfilled)
        alerted = CarePackageSlot.unstaffed_alerted_at.isnot(None) & CarePackageSlot.first_filled_at.is_(None)
        query = query.filter(alerted if overdue else ~alerted)
    total = query.count()
    urgency = case(*[(CarePackageSlot.status == name, rank) for name, rank in _URGENCY.items()], else_=9)
    alert_first = case((CarePackageSlot.unstaffed_alerted_at.isnot(None) & CarePackageSlot.first_filled_at.is_(None), 0), else_=1)
    rows = query.order_by(alert_first, urgency, Booking.scheduled_date.asc(), CarePackageSlot.id).limit(limit).offset(offset).all()
    pii = "people.pii" in admin.permissions
    offers = pending_manual_offers(db, [booking.id for _, _, booking, _, _ in rows], pii)
    items = []
    for slot, order, booking, patient, phone in rows:
        since = booking.dispatch_started_at or booking.created_at
        items.append({
            "slot_id": str(slot.id), "status": slot.status, "month_index": slot.month_index, "months_total": order.term_months,
            "provider_kind": slot.provider_kind, "ordinal": slot.ordinal, "required_skill": booking.service_type,
            "provider_pay_kobo": slot.provider_pay_kobo, "order_id": str(order.id), "order_code": order.order_code,
            "patient": _party(patient.id, patient.full_name, patient.phone_number or phone, pii).model_dump(mode="json"),
            "city": booking.patient_city, "state": booking.patient_state, "booking_id": str(booking.id),
            "booking_code": booking.booking_code, "dispatch_state": booking.dispatch_state,
            "first_visit_at": booking.scheduled_date, "waiting_minutes": _minutes(now - since),
            "label": f"{order.order_code}: {slot.provider_kind.capitalize()} {slot.ordinal}, month {slot.month_index} of {order.term_months}",
            "pending_offer": offers.get(booking.id),
            "unstaffed_days": int(slot.unstaffed_days or 0),
            "overdue": slot.unstaffed_alerted_at is not None and slot.first_filled_at is None,
            "refund_option_open": slot.refund_option_notified_at is not None and slot.first_filled_at is None
                                  and slot.position_cancelled_at is None})
    return {"items": items, "total": total, "limit": limit, "offset": offset}
