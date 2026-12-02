"""Care package slots (slice 4a): one provider position in one month of an order, matched by ONE child booking.

Design: ``docs/plans/2026-11-30-care-packages.md`` 3.3, 4, 7. A slot is the order's view of "carer 1 of 2, month 3 of 6"; the child
booking (an ordinary ``bookings`` row with a recurrence, ``bookings.package_slot_id`` pointing back here) does the work, dispatch,
accept, visits, drop-out and completion. **The slot never decides anything**: its ``status`` and ``caregiver_id`` are COPIED from the
child booking by ``sync_from_booking``, which a ``before_flush`` listener applies to every changed child booking, so no code path that
moves a booking (accept, admin assign, drop-out, a dispatch that ends unmatched, completion, cancel) can forget to update its slot.

``(order, month, caregiver)`` is unique: one provider never holds two slots of the same order in the same month (the candidate filter
and the accept guard in ``care_package_staffing`` give the clean error; this index is the backstop).
"""

import uuid
from datetime import datetime
from typing import Optional, Tuple

from sqlalchemy import BigInteger, CheckConstraint, Column, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, event, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Session

from app.db.base import Base
from app.db.models.booking import Booking, BookingStatus
from app.db.models.dropout import CaregiverDropout

SLOT_OPEN, SLOT_FILLED, SLOT_DONE, SLOT_UNFILLED, SLOT_REPLACING, SLOT_VOID = "open", "filled", "done", "unfilled", "replacing", "void"
SLOT_STATUSES = (SLOT_OPEN, SLOT_FILLED, SLOT_DONE, SLOT_UNFILLED, SLOT_REPLACING, SLOT_VOID)
SLOT_KINDS = ("carer", "nurse")
# A slot a person still has to staff or that is being staffed: shown first in the admin queue.
NEEDS_STAFF = (SLOT_OPEN, SLOT_UNFILLED, SLOT_REPLACING)
_REPLACING_STATES = ("redispatching", "awaiting_choice", "waiting")  # bookings.dropout_state while a replacement is found
_HELD = (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS)


class CarePackageSlot(Base):
    __tablename__ = "care_package_slots"
    __table_args__ = (
        UniqueConstraint("order_id", "month_index", "provider_kind", "ordinal", name="uq_care_package_slots_unit"),
        UniqueConstraint("booking_id", name="uq_care_package_slots_booking"),
        CheckConstraint("month_index >= 1 AND ordinal >= 1", name="ck_care_package_slots_index"),
        CheckConstraint("provider_kind IN ('carer','nurse')", name="ck_care_package_slots_kind"),
        CheckConstraint("status IN ('open','filled','done','unfilled','replacing','void')", name="ck_care_package_slots_status"),
        CheckConstraint("provider_pay_kobo >= 0 AND visit_minutes > 0 AND visit_days > 0", name="ck_care_package_slots_amounts"),
        CheckConstraint("unstaffed_days >= 0 AND makeup_days >= 0 AND makeup_pay_kobo >= 0", name="ck_care_package_slots_unstaffed"),
        # one provider never FILLS two slots of one order in one month (a different month may be the same person). Only `filled`
        # counts: a slot whose caregiver dropped out part-way and whose series then closed is `done` under that caregiver, who may
        # by then hold another slot of the month, and the close must not fail on this index.
        Index("uq_care_package_slots_month_caregiver", "order_id", "month_index", "caregiver_id", unique=True,
              postgresql_where=text("caregiver_id IS NOT NULL AND status = 'filled'")),
        Index("ix_care_package_slots_status", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(UUID(as_uuid=True), ForeignKey("care_package_orders.id"), nullable=False)
    month_index = Column(Integer, nullable=False)  # 1..term_months
    provider_kind = Column(String, nullable=False)  # carer | nurse
    ordinal = Column(Integer, nullable=False)  # 1..count of that kind in the plan
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id", name="fk_care_package_slots_booking"), nullable=True)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)  # copied from the child booking
    provider_pay_kobo = Column(BigInteger, nullable=False)  # this slot's share of the month's pool (design section 8), snapshotted
    visit_minutes = Column(Integer, nullable=False)  # the schedule the child was created with (minutes of one visit)
    visit_days = Column(Integer, nullable=False)  # ... and how many visit days it has
    status = Column(String, nullable=False, default=SLOT_OPEN, server_default=SLOT_OPEN)
    filled_at = Column(DateTime, nullable=True)  # the LAST time a caregiver took it (a refill after a drop-out moves it)
    first_filled_at = Column(DateTime, nullable=True)  # the FIRST time; NULL = nobody ever took this slot (set once, never cleared)
    # The slot nobody fills (care_package_unfilled.py): month-1 lost days, the once-only claims of the two notices, the make-up care
    # added to a last-month slot's child, and the position cancelled by the patient because nobody ever filled it.
    unstaffed_days = Column(Integer, nullable=False, default=0, server_default="0")
    unstaffed_alerted_at = Column(DateTime, nullable=True)
    refund_option_notified_at = Column(DateTime, nullable=True)
    makeup_days = Column(Integer, nullable=False, default=0, server_default="0")
    makeup_pay_kobo = Column(BigInteger, nullable=False, default=0, server_default="0")
    position_cancelled_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


def derive(booking: Booking, dropped_out: bool = False) -> Tuple[str, Optional[uuid.UUID]]:
    """What the slot of this child booking shows: ``(status, caregiver_id)``. Pure. ``dropped_out`` says a caregiver has dropped out
    of this booking: a recurring child that lost its caregiver goes back to dispatch with ``dropout_state`` still NULL (the
    WhatsApp family-choice machine is not used for a series), so the drop-out row is what tells ``replacing`` from a first search."""
    if booking.status == BookingStatus.CANCELLED:
        return SLOT_VOID, None  # a cancelled child holds nobody, so its caregiver may take another slot
    if booking.status == BookingStatus.COMPLETED:
        return SLOT_DONE, booking.caregiver_id
    if booking.caregiver_id is not None and booking.status in _HELD:
        return SLOT_FILLED, booking.caregiver_id
    if booking.dropout_state in _REPLACING_STATES:
        return SLOT_REPLACING, None
    if booking.dispatch_state == "unmatched":
        return SLOT_UNFILLED, None
    return (SLOT_REPLACING if dropped_out else SLOT_OPEN), None


def sync_from_booking(slot: CarePackageSlot, booking: Booking, now: Optional[datetime] = None, dropped_out: bool = False) -> bool:
    """Copy the child booking's state onto its slot. True when anything changed. Idempotent."""
    status, caregiver_id = derive(booking, dropped_out)
    changed = False
    if slot.booking_id != booking.id:
        slot.booking_id, changed = booking.id, True
    if slot.caregiver_id != caregiver_id:
        slot.caregiver_id, changed = caregiver_id, True
    if slot.status != status:
        if status == SLOT_FILLED:
            slot.filled_at = now or datetime.utcnow()
            if slot.first_filled_at is None:
                slot.first_filled_at = slot.filled_at
        slot.status, changed = status, True
    return changed


@event.listens_for(Session, "before_flush")
def _sync_slots_of_changed_bookings(session: Session, flush_context, instances) -> None:  # noqa: ARG001
    """Every changed child booking updates its slot in the same flush (and so the same transaction): the slot cannot drift."""
    changed = [obj for obj in (*session.new, *session.dirty) if isinstance(obj, Booking) and obj.package_slot_id is not None]
    for booking in changed:
        slot = session.get(CarePackageSlot, booking.package_slot_id)
        if slot is None:
            continue
        dropped_out = False
        if booking.caregiver_id is None and booking.status == BookingStatus.PENDING:  # only then does the question matter
            dropped_out = any(isinstance(o, CaregiverDropout) and o.booking_id == booking.id for o in session.new) or (
                session.query(CaregiverDropout.id).filter(CaregiverDropout.booking_id == booking.id).first() is not None)
        sync_from_booking(slot, booking, dropped_out=dropped_out)
