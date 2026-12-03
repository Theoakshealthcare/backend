"""The offer an admin made by hand that is still waiting for the caregiver's answer (ADM-12, verification pass 2026-12-02).

"Offer to caregiver" (``POST /admin/bookings/{id}/assign`` without ``force``) offers a paid, unassigned booking to one caregiver, who
still has to accept. Until this module the console kept saying "Dispatch found nobody. Assign a caregiver by hand." after that offer,
so a second admin could offer it again. The staffing queue, the order detail slots and the unmatched queue now carry
``pending_offer``: to whom, when, and by which admin.

Read only, and nothing new is stored: the facts are already in two places. The audit row ``booking.assign`` says who offered it to
whom and when (``after.target_caregiver_id``); the caregiver's ``new_booking`` notification says whether they have answered
(``response`` is null while it waits). An offer is pending when the LATEST ``booking.assign`` of the booking targets a caregiver whose
offer row is still unanswered and the booking is still pending with nobody assigned. A decline, an accept by anyone, a cancel or a
force assignment ends it. A later dispatch wave does not: the admin's offer still stands until the caregiver answers it.
"""

import uuid
from datetime import datetime
from typing import Dict, Iterable, Optional, TypedDict

from sqlalchemy.orm import Session

from app.db.models.admin import AdminUser
from app.db.models.audit import AdminAuditLog
from app.db.models.booking import Booking, BookingNotification, BookingStatus
from app.db.models.caregiver import Caregiver

OFFER_ACTION = "booking.assign"  # a plain offer; ``booking.force_assign`` assigns outright, so it is never pending


class PendingOffer(TypedDict):
    caregiver_id: str
    caregiver_name: str
    offered_at: datetime
    offered_by: str


def pending_manual_offers(db: Session, booking_ids: Iterable[uuid.UUID], pii: bool = False) -> Dict[uuid.UUID, PendingOffer]:
    """{booking_id: pending offer} for those of ``booking_ids`` that have one. Three queries whatever the page size. The caregiver's
    name is shortened ("Ada O.") unless ``pii``, like every caregiver name on an admin list."""
    from app.services.admin_bookings import mask_name  # local: admin_bookings imports this module

    ids = {uuid.UUID(str(b)) for b in booking_ids if b is not None}
    if not ids:
        return {}
    latest: Dict[uuid.UUID, AdminAuditLog] = {}
    admins: Dict[uuid.UUID, str] = {}
    for row, admin_name in (db.query(AdminAuditLog, AdminUser.full_name)
                            .join(AdminUser, AdminUser.id == AdminAuditLog.admin_user_id)
                            .filter(AdminAuditLog.entity_type == "booking",
                                    AdminAuditLog.action.in_((OFFER_ACTION, "booking.force_assign")),
                                    AdminAuditLog.entity_id.in_([str(i) for i in ids]))
                            .order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id)):
        booking_id = uuid.UUID(row.entity_id)
        if booking_id not in latest:  # newest first: keep only the latest assign action of each booking
            latest[booking_id] = row
            admins[booking_id] = admin_name
    targets: Dict[uuid.UUID, uuid.UUID] = {}
    for booking_id, row in latest.items():
        target = (row.after or {}).get("target_caregiver_id")
        if row.action == OFFER_ACTION and target:
            targets[booking_id] = uuid.UUID(str(target))
    if not targets:
        return {}

    waiting = {(n.booking_id, n.caregiver_id) for n in db.query(BookingNotification.booking_id, BookingNotification.caregiver_id).filter(
        BookingNotification.booking_id.in_(list(targets)), BookingNotification.notification_type == "new_booking",
        BookingNotification.response.is_(None))}
    open_bookings = {b_id for (b_id,) in db.query(Booking.id).filter(
        Booking.id.in_(list(targets)), Booking.status == BookingStatus.PENDING, Booking.caregiver_id.is_(None))}
    names = {c_id: name for c_id, name in db.query(Caregiver.id, Caregiver.full_name).filter(Caregiver.id.in_(set(targets.values())))}

    out: Dict[uuid.UUID, PendingOffer] = {}
    for booking_id, caregiver_id in targets.items():
        if booking_id not in open_bookings or (booking_id, caregiver_id) not in waiting:
            continue
        name: Optional[str] = names.get(caregiver_id)
        out[booking_id] = PendingOffer(
            caregiver_id=str(caregiver_id), caregiver_name=(name if pii or not name else mask_name(name)) or "Caregiver",
            offered_at=latest[booking_id].created_at, offered_by=admins[booking_id])
    return out
