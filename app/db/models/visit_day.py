"""One scheduled visit day of a recurring booking (see ``docs/plans/2026-11-30-recurring-visits.md``).

A booking without ``bookings.recurrence`` has no rows here. For a series the booking row *mirrors the current day* (the first day
that is not finished), so every reader of the booking sees an ordinary single visit; these rows are the durable record of every day.
All timestamps are naive UTC like the rest of the schema; ``day_date`` is the local (HOME_TIMEZONE) calendar date.
"""
import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base

DAY_SCHEDULED = "scheduled"
DAY_IN_PROGRESS = "in_progress"
DAY_COMPLETED = "completed"
DAY_MISSED = "missed"
DAY_CANCELLED = "cancelled"
DAY_STATUSES = (DAY_SCHEDULED, DAY_IN_PROGRESS, DAY_COMPLETED, DAY_MISSED, DAY_CANCELLED)
OPEN_DAY_STATUSES = (DAY_SCHEDULED, DAY_IN_PROGRESS)  # a day that still has to happen


class BookingVisitDay(Base):
    __tablename__ = "booking_visit_days"
    __table_args__ = (
        UniqueConstraint("booking_id", "day_index", name="uq_booking_visit_days_booking_index"),
        CheckConstraint("status IN (" + ", ".join(f"'{s}'" for s in DAY_STATUSES) + ")", name="ck_booking_visit_days_status"),
        CheckConstraint("day_index >= 1", name="ck_booking_visit_days_index"),
        CheckConstraint("ends_at > starts_at", name="ck_booking_visit_days_window"),
        Index("ix_booking_visit_days_booking_status", "booking_id", "status"),
        Index("ix_booking_visit_days_open_end", "ends_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False)
    day_index = Column(Integer, nullable=False)  # 1-based, in date order
    day_date = Column(Date, nullable=False)  # the local calendar date of the visit
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False)
    status = Column(String, nullable=False, default=DAY_SCHEDULED, server_default=DAY_SCHEDULED)
    # Who started the day (set by ``start``): a series can change hands, and Finance needs the split.
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)
    # The day's visit code (Fernet), issued when the day becomes the current one and copied onto the booking's own code columns.
    visit_code_enc = Column(String, nullable=True)
    on_my_way_at = Column(DateTime, nullable=True)
    on_my_way_distance_m = Column(Integer, nullable=True)
    arrived_at = Column(DateTime, nullable=True)
    actual_start_time = Column(DateTime, nullable=True)
    actual_end_time = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
