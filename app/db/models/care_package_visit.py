"""Care package visits (slice 5): the monthly SCHEDULE of specialist and add-on visits of an order.

Design: ``docs/plans/2026-11-30-care-packages.md`` 3.4, 4, 7 step 8. One row per visit the order owes in one month (a doctor, a
physiotherapist, a nutritionist or a nurse; ``source`` says whether the plan includes it or the patient bought it as an add-on). A row
starts ``pending_schedule`` (no date). When an admin sets the date a CHILD BOOKING of the visit's service type is created for it and
dispatched like any paid booking (matching is by skill, nothing new); ``bookings.package_visit_id`` points back here.

**The visit never decides anything.** Its ``status`` and ``caregiver_id`` are COPIED from its current child booking by
``sync_from_booking``, which a ``before_flush`` listener applies to every changed child (the same shape as the slot of slice 4a), so no
path that moves a booking (accept, admin assign, drop-out, a dispatch that ends unmatched, completion, cancel) can forget its visit.
Three states are the exception and are set by a person or by the month-end sweep, never copied: ``skipped`` and ``lapsed`` are final, and
``done`` is final because a completed booking cannot un-complete.
"""

import uuid
from datetime import datetime
from typing import Optional, Tuple

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint, event
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models.booking import Booking, BookingStatus

VISIT_PENDING_SCHEDULE, VISIT_DISPATCHING, VISIT_SCHEDULED, VISIT_DONE = "pending_schedule", "dispatching", "scheduled", "done"
VISIT_SKIPPED, VISIT_LAPSED, VISIT_UNFILLED = "skipped", "lapsed", "unfilled"
VISIT_STATUSES = (VISIT_PENDING_SCHEDULE, VISIT_DISPATCHING, VISIT_SCHEDULED, VISIT_DONE, VISIT_SKIPPED, VISIT_LAPSED, VISIT_UNFILLED)
VISIT_KINDS = ("nutritionist", "physiotherapist", "doctor", "nurse")  # each is also a ``SERVICE_TYPES`` value: no mapping table
VISIT_SOURCES = ("plan", "addon")
# Final: nothing copied from a child booking moves the visit out of these.
FINAL = (VISIT_DONE, VISIT_SKIPPED, VISIT_LAPSED)
# A visit an admin still has to act on or that is being staffed (the admin queue lists these first).
NEEDS_ACTION = (VISIT_PENDING_SCHEDULE, VISIT_UNFILLED, VISIT_DISPATCHING)
_HELD = (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)


class CarePackageVisit(Base):
    __tablename__ = "care_package_visits"
    __table_args__ = (
        UniqueConstraint("order_id", "month_index", "kind", "source", "ordinal", name="uq_care_package_visits_unit"),
        UniqueConstraint("booking_id", name="uq_care_package_visits_booking"),
        CheckConstraint("month_index >= 1 AND ordinal >= 1", name="ck_care_package_visits_index"),
        CheckConstraint("kind IN ('nutritionist','physiotherapist','doctor','nurse')", name="ck_care_package_visits_kind"),
        CheckConstraint("source IN ('plan','addon')", name="ck_care_package_visits_source"),
        CheckConstraint("status IN ('pending_schedule','dispatching','scheduled','done','skipped','lapsed','unfilled')",
                        name="ck_care_package_visits_status"),
        CheckConstraint("provider_pay_kobo >= 0 AND duration_minutes > 0", name="ck_care_package_visits_amounts"),
        # a visit with no date has no child; a visit with a child has its date
        CheckConstraint("(booking_id IS NULL) = (scheduled_for IS NULL) OR status IN ('skipped','lapsed','done')",
                        name="ck_care_package_visits_dated"),
        Index("ix_care_package_visits_status", "status"),
        Index("ix_care_package_visits_order", "order_id", "month_index"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(UUID(as_uuid=True), ForeignKey("care_package_orders.id"), nullable=False)
    month_index = Column(Integer, nullable=False)  # 1..term_months
    kind = Column(String, nullable=False)  # nutritionist | physiotherapist | doctor | nurse = the service type
    source = Column(String, nullable=False)  # plan | addon
    ordinal = Column(Integer, nullable=False)
    status = Column(String, nullable=False, default=VISIT_PENDING_SCHEDULE, server_default=VISIT_PENDING_SCHEDULE)
    scheduled_for = Column(DateTime, nullable=True)  # naive UTC, like bookings.scheduled_date
    duration_minutes = Column(Integer, nullable=False, default=60, server_default="60")
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id", name="fk_care_package_visits_booking"), nullable=True)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)  # copied from the child booking
    provider_pay_kobo = Column(BigInteger, nullable=False)  # what the provider is paid (design section 8), snapshotted at payment
    filled_at = Column(DateTime, nullable=True)  # the first time a caregiver held it (kept through a drop-out)
    skipped_reason = Column(Text, nullable=True)
    recorded_by_admin_id = Column(UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True)
    lapsed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


def derive(booking: Booking) -> Tuple[str, Optional[uuid.UUID], bool]:
    """What the visit of this child booking shows: ``(status, caregiver_id, released)``. Pure. ``released`` is True when the child was
    cancelled by something other than the visit's own skip or lapse (an admin cancelled it in the booking console): the visit then goes
    back to ``pending_schedule`` with no date, so an admin can set a new one (which creates a fresh child)."""
    if booking.status in (BookingStatus.CANCELLED, BookingStatus.DECLINED):
        return VISIT_PENDING_SCHEDULE, None, True
    if booking.status == BookingStatus.COMPLETED:
        return VISIT_DONE, booking.caregiver_id, False
    if booking.caregiver_id is not None and booking.status in _HELD:
        return VISIT_SCHEDULED, booking.caregiver_id, False
    if booking.dispatch_state == "unmatched":
        return VISIT_UNFILLED, None, False
    return VISIT_DISPATCHING, None, False


def sync_from_booking(visit: CarePackageVisit, booking: Booking, now: Optional[datetime] = None) -> bool:
    """Copy the child booking's state onto its visit when it is the visit's CURRENT child. True when anything changed. Idempotent."""
    if visit.booking_id != booking.id or visit.status in FINAL:
        return False  # an old cancelled child, or a visit that is already closed (done, skipped, lapsed)
    status, caregiver_id, released = derive(booking)
    changed = False
    if released:
        visit.booking_id, visit.scheduled_for = None, None
        changed = True
    if visit.caregiver_id != caregiver_id:
        visit.caregiver_id, changed = caregiver_id, True
    if visit.status != status:
        if status == VISIT_SCHEDULED and visit.filled_at is None:
            visit.filled_at = now or datetime.utcnow()
        visit.status, changed = status, True
    return changed


@event.listens_for(Session, "before_flush")
def _sync_visits_of_changed_bookings(session: Session, flush_context, instances) -> None:  # noqa: ARG001
    """Every changed child booking updates its visit in the same flush (and so the same transaction): the visit cannot drift."""
    changed = [obj for obj in (*session.new, *session.dirty) if isinstance(obj, Booking) and obj.package_visit_id is not None]
    for booking in changed:
        visit = session.get(CarePackageVisit, booking.package_visit_id)
        if visit is not None:
            sync_from_booking(visit, booking)
