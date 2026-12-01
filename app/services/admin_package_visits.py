"""The admin visits queue of care packages (slice 5): the specialist and add-on visits across orders, those that need an admin first.

Reading needs ``bookings.read``. Dating a visit is ``PUT /admin/packages/visits/{id}`` (``bookings.dispatch``: it starts dispatch),
skipping one is ``POST .../skip`` (``bookings.cancel``), and assigning a provider is the existing booking assign action on the visit's
``booking_id`` (it refuses a caregiver without the visit's skill). This module only lists.
"""

from typing import Any, Dict, Optional
from uuid import UUID

from sqlalchemy import case, func
from sqlalchemy.orm import Session

from app.db.models.admin import AdminUser
from app.db.models.booking import Booking
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_visit import NEEDS_ACTION, VISIT_KINDS, VISIT_STATUSES, CarePackageVisit
from app.db.models.caregiver import Caregiver
from app.db.models.patient import Patient
from app.db.models.user import User
from app.services import care_package_visits as visits
from app.services.admin_bookings import _party, mask_name

# Most urgent first: nobody took it, nobody has dated it, then still being offered; the rest follow.
_URGENCY = {"unfilled": 0, "pending_schedule": 1, "dispatching": 2, "lapsed": 3, "scheduled": 4, "done": 5, "skipped": 6}


def item_of(visit: CarePackageVisit, order: CarePackageOrder, patient: Patient, phone: Optional[str], booking: Optional[Booking],
            caregiver_name: Optional[str], pii: bool) -> Dict[str, Any]:
    start, end = visits.month_window(order, visit.month_index)
    return {
        "id": str(visit.id), "order_id": str(order.id), "order_code": order.order_code, "month_index": visit.month_index,
        "months_total": order.term_months, "month_starts_on": start, "month_ends_on": end, "kind": visit.kind,
        "source": visit.source, "status": visit.status, "needs_date": visit.status == "pending_schedule",
        "required_skill": visit.kind, "scheduled_for": visit.scheduled_for, "duration_minutes": visit.duration_minutes,
        "provider_pay_kobo": visit.provider_pay_kobo,
        "patient": _party(patient.id, patient.full_name, patient.phone_number or phone, pii).model_dump(mode="json"),
        "city": order.patient_city, "state": order.patient_state,
        "booking_id": str(visit.booking_id) if visit.booking_id else None, "booking_code": booking.booking_code if booking else None,
        "dispatch_state": booking.dispatch_state if booking else None,
        "caregiver_id": str(visit.caregiver_id) if visit.caregiver_id else None,
        "caregiver_name": (caregiver_name if pii or caregiver_name is None else mask_name(caregiver_name)),
        "skipped_reason": visit.skipped_reason, "lapsed_at": visit.lapsed_at,
        "label": f"{order.order_code}: {visit.kind.capitalize()} visit ({visit.source}), month {visit.month_index} of {order.term_months}"}


def _query(db: Session):
    return (db.query(CarePackageVisit, CarePackageOrder, Patient, User.phone_number, Booking)
            .join(CarePackageOrder, CarePackageOrder.id == CarePackageVisit.order_id)
            .join(Patient, Patient.id == CarePackageOrder.patient_id)
            .join(User, User.id == Patient.user_id)
            .outerjoin(Booking, Booking.id == CarePackageVisit.booking_id))


def _names(db: Session, rows) -> Dict[UUID, str]:
    ids = [v.caregiver_id for v, *_ in rows if v.caregiver_id]
    return {c.id: c.full_name for c in db.query(Caregiver.id, Caregiver.full_name).filter(Caregiver.id.in_(ids))} if ids else {}


def visit_item(db: Session, visit_id: UUID, admin: AdminUser) -> Dict[str, Any]:
    """One visit in the queue's shape (the answer of the date and skip actions)."""
    rows = _query(db).filter(CarePackageVisit.id == visit_id).all()
    v, order, patient, phone, booking = rows[0]
    return item_of(v, order, patient, phone, booking, _names(db, rows).get(v.caregiver_id), "people.pii" in admin.permissions)


def queue(db: Session, admin: AdminUser, *, status: Optional[str], order_id: Optional[UUID], kind: Optional[str], limit: int,
          offset: int) -> Dict[str, Any]:
    wanted = [status] if status else list(NEEDS_ACTION)
    query = _query(db).filter(CarePackageVisit.status.in_(wanted), CarePackageOrder.payment_status == "paid")
    if order_id is not None:
        query = query.filter(CarePackageVisit.order_id == order_id)
    if kind is not None:
        query = query.filter(CarePackageVisit.kind == kind)
    total = query.count()
    urgency = case(*[(CarePackageVisit.status == name, rank) for name, rank in _URGENCY.items()], else_=9)
    month_end = CarePackageOrder.starts_on + func.make_interval(0, CarePackageVisit.month_index)  # ordering only, soonest month end first
    rows = (query.order_by(urgency, month_end, CarePackageVisit.scheduled_for.asc().nullslast(), CarePackageVisit.order_id,
                           CarePackageVisit.month_index, CarePackageVisit.kind, CarePackageVisit.source, CarePackageVisit.ordinal)
            .limit(limit).offset(offset).all())
    names, pii = _names(db, rows), "people.pii" in admin.permissions
    return {"items": [item_of(v, o, p, ph, b, names.get(v.caregiver_id), pii) for v, o, p, ph, b in rows],
            "total": total, "limit": limit, "offset": offset}


STATUS_PATTERN = "^(" + "|".join(VISIT_STATUSES) + ")$"
KIND_PATTERN = "^(" + "|".join(VISIT_KINDS) + ")$"
