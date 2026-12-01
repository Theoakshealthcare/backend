import uuid
from datetime import datetime
from typing import Optional
from enum import Enum

from sqlalchemy import (
    Boolean, Column, DateTime, String, Text, ForeignKey, 
    BigInteger, Float, Integer, JSON, Enum as SQLEnum, CheckConstraint, UniqueConstraint, Index, text
)
from sqlalchemy.dialects.postgresql import ARRAY, UUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import expression

from app.core.money import kobo_to_naira
from app.db.base import Base


class BookingStatus(str, Enum):
    PENDING = "pending"
    ACCEPTED = "accepted"
    EN_ROUTE = "en_route"  # accepted -> en_route -> in_progress; the caregiver pressed "on my way"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    CANCELLED = "cancelled"
    DECLINED = "declined"


class PaymentStatus(str, Enum):
    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"
    REFUNDED = "refunded"
    PARTIALLY_REFUNDED = "partially_refunded"


# A payment was received and has not been undone by a failure: the states in which a booking is "already paid" (a repeated
# charge.success, a verify or a charge.failed must not touch it). Refunds move PAID on to the other two.
PAID_STATES = (PaymentStatus.PAID, PaymentStatus.PARTIALLY_REFUNDED, PaymentStatus.REFUNDED)


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint(
            "dispatch_state IN ('dispatching','matched','unmatched')", name="ck_bookings_dispatch_state"
        ),
        CheckConstraint("channel IN ('app','whatsapp','admin')", name="ck_bookings_channel"),
        CheckConstraint("duration_minutes > 0", name="ck_bookings_duration_positive"),
        CheckConstraint("reschedule_count >= 0", name="ck_bookings_reschedule_count"),
        CheckConstraint("cancel_fee_tier IN ('none','standard','late')", name="ck_bookings_cancel_fee_tier"),
        CheckConstraint(
            "dropout_state IN ('redispatching','awaiting_choice','waiting','handed_over','closed')",
            name="ck_bookings_dropout_state"),
        Index("uq_bookings_package_slot_id", "package_slot_id", unique=True),  # one child booking per slot
        Index("ix_bookings_package_visit_id", "package_visit_id"),
        Index("ix_bookings_dropout_open", "scheduled_date",
              postgresql_where=text("dropout_state IN ('redispatching','awaiting_choice','waiting')")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_code = Column(String, unique=True, nullable=False)
    
    # Relationships
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)
    
    # Booking Details
    service_type = Column(String, nullable=False)  # 'nurse', 'doctor', 'physiotherapist', 'caregiver'
    assistance_type = Column(String, nullable=False)
    condition = Column(String, nullable=True)
    duration_minutes = Column(Integer, nullable=False)  # the booked length; ``duration_hours`` is derived from it
    
    # Scheduling
    scheduled_date = Column(DateTime, nullable=False)
    scheduled_end_date = Column(DateTime, nullable=False)
    actual_start_time = Column(DateTime, nullable=True)
    actual_end_time = Column(DateTime, nullable=True)
    
    # Where the booking was made, who made it, and who the visit is for (WhatsApp channel, PRD section 10).
    # For app bookings booked_by_user_id and care_recipient_id stay NULL: the patient is the booker.
    channel = Column(String, nullable=False, default="app", server_default="app")
    booked_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True, index=True)
    care_recipient_id = Column(UUID(as_uuid=True), ForeignKey("care_recipients.id"), nullable=True, index=True)
    # The condition typed in the WhatsApp booking Flow, Fernet-encrypted (WA-NFR-7). Never echoed in chat.
    # ``condition`` (plaintext, app bookings) stays NULL for these bookings.
    condition_encrypted = Column(Text, nullable=True)

    # Location
    patient_address = Column(Text, nullable=True)  # NULL once an erased patient's booking is finished
    patient_latitude = Column(Float, nullable=True)
    patient_longitude = Column(Float, nullable=True)
    patient_city = Column(String, nullable=False)
    patient_state = Column(String, nullable=False)
    # No map pin was shared, so the coordinates are a city-centre placeholder. Dispatch is held until an
    # operator confirms the address and clears this (WA-FR-14).
    needs_address_check = Column(Boolean, nullable=False, default=False, server_default=expression.false())
    
    # Status
    status = Column(SQLEnum(BookingStatus), default=BookingStatus.PENDING)
    payment_status = Column(SQLEnum(PaymentStatus), default=PaymentStatus.PENDING)
    
    # Unpaid expiry: the expire_unpaid_bookings job cancels a pending, unpaid booking past this time.
    payment_expires_at = Column(DateTime, nullable=True)
    cancel_reason = Column(String, nullable=True)  # e.g. 'unpaid_timeout'
    cancel_note = Column(Text, nullable=True)  # the free-text reason the booker typed when cancelling (max 500 characters)
    # Money received for a booking that stays cancelled. The admin refund queue consumes this; nothing
    # refunds automatically.
    refund_required = Column(Boolean, nullable=False, default=False, server_default=expression.false())
    refund_required_reason = Column(Text, nullable=True)  # paid_after_expiry | paid_after_cancellation | cancelled_by_booker | caregiver_cancelled ...
    # What is to be refunded, in kobo, when the policy keeps a cancellation fee (WA-FR-39). NULL = the refund module
    # decides (the full amount for the older reasons above).
    refund_amount_kobo = Column(BigInteger, nullable=True)

    # An admin flagged the assigned caregiver as a no-show (AD-FR-26). Cleared when the booking is reassigned.
    no_show_flagged_at = Column(DateTime, nullable=True)
    no_show_flagged_by = Column(UUID(as_uuid=True), ForeignKey("admin_users.id"), nullable=True)

    # --- the cancellation policy that applies to this booking (set when the quote is made) and what was applied ---
    # ``{"free_hours", "late_hours", "fee_percent", "late_fee_percent"}``, copied from the admin policy when the quote
    # is created, so a later edit never changes terms the family agreed to. NULL (app and admin bookings): the live
    # policy applies.
    cancel_policy = Column(JSON, nullable=True)
    # What the caregiver earns, copied from the admin policy when the booking is created (like ``cancel_policy``):
    # ``{"visit_share_percent", "hold_hours", "late_fee_share_percent", "short_visit_min_percent"}`` (the last one is
    # missing from older snapshots: those mean 50). NULL: the live policy applies.
    earnings_terms = Column(JSON, nullable=True)
    cancel_fee_tier = Column(String, nullable=True)  # none | standard | late: the tier a booker cancellation applied
    # For the late tier only: was it because the caregiver set out in good time and really moved toward the patient?
    # (The caregiver-compensation work, A3, reads this.) NULL when the late tier did not apply.
    late_cancel_compensable = Column(Boolean, nullable=True)
    on_my_way_at = Column(DateTime, nullable=True)
    # The assigned caregiver tapped "I've arrived" (status stays accepted / en_route: the visit starts with the visit code).
    # NULL until then; cleared when the booking goes to another caregiver.
    arrived_at = Column(DateTime, nullable=True)
    on_my_way_distance_m = Column(Integer, nullable=True)  # caregiver to patient when they tapped, if a fix existed

    # After a caregiver drops out of a WhatsApp booking: redispatching | awaiting_choice | waiting | handed_over |
    # closed. NULL = no drop-out in progress. See app/services/dropout.py.
    dropout_state = Column(String, nullable=True)

    # Dispatch to caregivers, separate from `status` so client enums don't change.
    # NULL = not dispatched (unpaid, or paid before dispatch waves existed).
    dispatch_state = Column(String, nullable=True)  # dispatching | matched | unmatched
    dispatch_started_at = Column(DateTime, nullable=True)

    # A recurring booking (one caregiver, many scheduled visit days; docs/plans/2026-11-30-recurring-visits.md): the recipe
    # ``{"pattern", "start_date", "end_date", "start_local", "minutes_per_day", "tz", ...}``. NULL for every ordinary booking, which
    # then has no ``booking_visit_days`` rows. The booking's status / scheduled_* / visit-flow columns mirror the CURRENT day.
    recurrence = Column(JSON, nullable=True)

    # The care package slot this booking staffs (``app/db/models/care_package_slot.py``): set only on the child bookings a paid care
    # package order creates, NULL for every ordinary booking. The order owns the money of a child, never the booking refund path.
    package_slot_id = Column(UUID(as_uuid=True), ForeignKey("care_package_slots.id", name="fk_bookings_package_slot", use_alter=True), nullable=True)
    # The care package visit this booking is the child of (``app/db/models/care_package_visit.py``): a specialist or add-on visit of a
    # paid order. Not unique: a visit whose child an admin cancelled can be given a new date, which makes a new child (the old one keeps
    # its link, so every guard that reads ``is_package_child`` still covers it). The visit's own ``booking_id`` names the current child.
    package_visit_id = Column(UUID(as_uuid=True), ForeignKey("care_package_visits.id", name="fk_bookings_package_visit", use_alter=True), nullable=True)

    # How many free reschedules the booker has used (``app/services/booking_reschedule.py``); the limit is a policy setting.
    reschedule_count = Column(Integer, nullable=False, default=0, server_default="0")

    # Visit code (WA-FR-35): 4 digits generated when the caregiver accepts. Encrypted (not hashed)
    # because the booking's patient must be able to read it back; `start` compares it in constant time.
    # Three wrong guesses lock it for VISIT_CODE_LOCK_MINUTES.
    visit_code_enc = Column(String, nullable=True)
    visit_code_failed_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    visit_code_locked_until = Column(DateTime, nullable=True)

    # Payment
    # Money is integer kobo (BIGINT). The naira properties below are read-only, for responses.
    total_amount_kobo = Column(BigInteger, nullable=False)
    service_fee_kobo = Column(BigInteger, nullable=False)
    platform_fee_kobo = Column(BigInteger, nullable=False)
    paystack_reference = Column(String, nullable=True)
    # The checkout link Paystack gave when the reference was initialised (handed back by POST /booking/{id}/payment-link).
    # Never copied into a response by column name: the view models' payment_url / payment_access_code are set explicitly.
    paystack_authorization_url = Column(String, nullable=True)
    paystack_access_code = Column(String, nullable=True)
    paystack_fee_kobo = Column(BigInteger, nullable=True)  # Paystack's fee, recorded at settlement; null for older bookings
    payment_failure_reason = Column(Text, nullable=True)  # Store payment failure details
    
    # Special Instructions
    special_instructions = Column(Text, nullable=True)
    
    # Metadata
    booking_for = Column(String, nullable=False)  # 'myself', 'mother', 'father', etc.
    created_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    
    # Relationships
    patient = relationship("Patient", back_populates="bookings")
    caregiver = relationship("Caregiver", back_populates="bookings")
    notifications = relationship("BookingNotification", back_populates="booking")
    messages = relationship("ChatMessage", back_populates="booking")
    notes = relationship("BookingNote", back_populates="booking")

    @property
    def is_package_child(self) -> bool:
        """True for a child booking of a care package order (a slot's month or a specialist or add-on visit): the ORDER owns the money, so
        no booking refund, fee or earnings path may treat its amounts as a price the family paid."""
        return self.package_slot_id is not None or self.package_visit_id is not None

    @property
    def duration_hours(self):
        """The booked length in hours, derived from ``duration_minutes``: an ``int`` when it is a whole number of hours
        (4, as the apps always saw), else a ``float`` (1.5). Writable for old callers: ``duration_hours = 2`` sets 120 minutes."""
        minutes = self.duration_minutes
        if minutes is None:
            return None
        return minutes // 60 if minutes % 60 == 0 else minutes / 60

    @duration_hours.setter
    def duration_hours(self, hours):
        self.duration_minutes = None if hours is None else int(round(float(hours) * 60))

    @property
    def total_amount(self):
        return kobo_to_naira(self.total_amount_kobo)

    @property
    def service_fee(self):
        return kobo_to_naira(self.service_fee_kobo)

    @property
    def platform_fee(self):
        return kobo_to_naira(self.platform_fee_kobo)


class BookingDispatchWave(Base):
    """One batch of caregivers notified about a booking. (booking_id, wave_no) is unique, so two
    workers can never both send the same wave."""
    __tablename__ = "booking_dispatch_waves"
    __table_args__ = (UniqueConstraint("booking_id", "wave_no", name="uq_booking_dispatch_waves_booking_wave"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False)
    wave_no = Column(Integer, nullable=False)
    notified_caregiver_ids = Column(ARRAY(UUID(as_uuid=True)), nullable=False, default=list)
    sent_at = Column(DateTime, nullable=False)
    expires_at = Column(DateTime, nullable=False)


class BookingReschedule(Base):
    """One applied reschedule: the audit row and the idempotency key (``request_id``). The booking keeps the price it was paid
    at; ``price_difference_kobo`` (new quote minus paid, never positive here: a higher price is refused) and ``price_handling``
    record what is owed back (``credit_due``: Finance refunds it once the visit is completed or cancelled)."""
    __tablename__ = "booking_reschedules"
    __table_args__ = (
        CheckConstraint("price_handling IN ('none','credit_due')", name="ck_booking_reschedules_price_handling"),
        Index("ix_booking_reschedules_booking", "booking_id", "created_at"),
        Index("uq_booking_reschedules_request", "booking_id", "request_id", unique=True,
              postgresql_where=text("request_id IS NOT NULL")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False)
    requested_by_user_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=True)
    request_id = Column(String(64), nullable=True)
    old_scheduled_date = Column(DateTime, nullable=False)
    new_scheduled_date = Column(DateTime, nullable=False)
    old_total_kobo = Column(BigInteger, nullable=False)
    new_total_kobo = Column(BigInteger, nullable=False)
    price_difference_kobo = Column(BigInteger, nullable=False)
    price_handling = Column(String, nullable=False)
    released_caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class BookingNotification(Base):
    __tablename__ = "booking_notifications"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=False)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=False)
    
    # Notification Details
    title = Column(String, nullable=False)
    message = Column(Text, nullable=False)
    notification_type = Column(String, nullable=False)  # 'new_booking', 'booking_update', etc.
    
    # Status
    is_read = Column(Boolean, default=False)
    is_sent = Column(Boolean, default=False)
    sent_at = Column(DateTime, nullable=True)
    read_at = Column(DateTime, nullable=True)
    
    # Response
    response = Column(String, nullable=True)  # 'accepted', 'declined'
    response_at = Column(DateTime, nullable=True)
    
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationships
    booking = relationship("Booking", back_populates="notifications")
    caregiver = relationship("Caregiver", back_populates="notifications")


class CaregiverLocation(Base):
    __tablename__ = "caregiver_locations"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=False)
    
    # Location Data
    latitude = Column(Float, nullable=False)
    longitude = Column(Float, nullable=False)
    accuracy = Column(Float, nullable=True)
    heading = Column(Float, nullable=True)
    speed = Column(Float, nullable=True)
    
    # Status
    is_active = Column(Boolean, default=True)
    is_available = Column(Boolean, default=True)
    
    # Timestamps
    recorded_at = Column(DateTime, default=datetime.utcnow)
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)  # the last fix: pinned when anything else changes
    # When the caregiver was last pushed "update your location" (naive UTC); null = never. Limits the nudge to one per window.
    location_nudged_at = Column(DateTime, nullable=True)
    
    # Relationship
    caregiver = relationship("Caregiver", back_populates="locations")


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=False)
    sender_id = Column(UUID(as_uuid=True), ForeignKey("users.id"), nullable=False)
    
    # Message Content
    message = Column(Text, nullable=False)
    message_type = Column(String, default="text")  # 'text', 'image', 'audio', 'location'
    attachment_url = Column(String, nullable=True)
    
    # Status
    is_read = Column(Boolean, default=False)
    read_at = Column(DateTime, nullable=True)
    
    created_at = Column(DateTime, default=datetime.utcnow)
    
    # Relationships
    booking = relationship("Booking", back_populates="messages")
    sender = relationship("User")


class BookingNote(Base):
    __tablename__ = "booking_notes"
    __table_args__ = (
        # An offline retry carries the same client_entry_id: one note per (author, id), so a replay never duplicates it.
        Index("uq_booking_notes_client_entry", "caregiver_id", "client_entry_id", unique=True,
              postgresql_where=text("client_entry_id IS NOT NULL")),
    )
    
    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=False)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=False)
    
    # Note Content
    title = Column(String, nullable=False)
    content = Column(Text, nullable=False)
    audio_transcript = Column(Text, nullable=True)
    audio_file_url = Column(String, nullable=True)
    
    # AI Processing
    ai_summary = Column(Text, nullable=True)
    ai_keywords = Column(JSON, nullable=True)
    ai_recommendations = Column(Text, nullable=True)
    
    created_at = Column(DateTime, default=datetime.utcnow)  # the server's clock: the authoritative time of the note
    updated_at = Column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)
    # Offline support: the phone's idempotency key and clock (audit), and the note a follow-up continues.
    client_entry_id = Column(UUID(as_uuid=True), nullable=True)
    client_created_at = Column(DateTime, nullable=True)
    addendum_to_id = Column(UUID(as_uuid=True), ForeignKey("booking_notes.id"), nullable=True)
    
    # Relationships
    booking = relationship("Booking", back_populates="notes")
    caregiver = relationship("Caregiver", back_populates="notes")
