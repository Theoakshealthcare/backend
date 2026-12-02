"""Care package orders (slice 3): what a patient bought and what they paid. Design: ``docs/plans/2026-11-30-care-packages.md`` 3.2, 4, 6, 8.

An order is a SNAPSHOT: the plan, price, add-ons, selection and the provider pay shares are copied when it is created, so a later
edit of the catalogue, the platform cut or a pay weight changes nothing about an order already sold. Every amount is integer kobo.
There are no slots, visits, bookings, renewals or refunds here (later slices): an order only records the sale and the payment.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger, Boolean, CheckConstraint, Column, Date, DateTime, Float, ForeignKey, Index, Integer, Numeric, String, Text,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.sql import expression

from app.db.base import Base

# Section 4. ``pending_payment`` -> ``active`` (paid) -> ``completed``; ``pending_payment`` -> ``expired``; ``cancelled`` is
# reserved for the cancel slice (nothing in this slice sets it).
ORDER_STATUSES = ("pending_payment", "active", "completed", "cancelled", "expired")
PAYMENT_STATUSES = ("pending", "paid", "failed")
PAY_WEIGHT_KINDS = ("carer", "nurse", "nutritionist", "physiotherapist", "doctor")


class CarePackageOrder(Base):
    __tablename__ = "care_package_orders"
    __table_args__ = (
        UniqueConstraint("order_code", name="uq_care_package_orders_code"),
        UniqueConstraint("paystack_reference", name="uq_care_package_orders_reference"),
        UniqueConstraint("patient_id", "idempotency_key", name="uq_care_package_orders_patient_key"),
        CheckConstraint("term_months BETWEEN 1 AND 12", name="ck_care_package_orders_term"),
        CheckConstraint("ends_on >= starts_on", name="ck_care_package_orders_dates"),
        CheckConstraint("monthly_package_kobo > 0 AND monthly_addons_kobo >= 0 AND subtotal_kobo > 0 AND discount_kobo >= 0",
                        name="ck_care_package_orders_amounts"),
        CheckConstraint("total_kobo = subtotal_kobo - discount_kobo", name="ck_care_package_orders_total"),
        CheckConstraint("discount_kobo <= subtotal_kobo", name="ck_care_package_orders_discount"),
        CheckConstraint("family IN ('carer','nurse','combo') AND tier IN ('basic','gold','premium')",
                        name="ck_care_package_orders_plan"),
        CheckConstraint("status IN ('pending_payment','active','completed','cancelled','expired')",
                        name="ck_care_package_orders_status"),
        CheckConstraint("payment_status IN ('pending','paid','failed')", name="ck_care_package_orders_payment_status"),
        # A paid order has a paid time and the amount that was paid; an active or completed order is a paid one.
        CheckConstraint("(payment_status = 'paid') = (paid_at IS NOT NULL AND paid_kobo IS NOT NULL)",
                        name="ck_care_package_orders_paid_fields"),
        CheckConstraint("status NOT IN ('active','completed') OR payment_status = 'paid'",
                        name="ck_care_package_orders_active_is_paid"),
        CheckConstraint("jsonb_typeof(addons) = 'array' AND jsonb_typeof(task_codes) = 'array' "
                        "AND jsonb_typeof(specialist_choices) = 'array'", name="ck_care_package_orders_json"),
        CheckConstraint("renews_order_id IS NULL OR renews_order_id <> id", name="ck_care_package_orders_not_self_renewal"),
        CheckConstraint("cancelled_by IS NULL OR cancelled_by IN ('patient','admin')", name="ck_care_package_orders_cancelled_by"),
        # (no upper bound on purpose: money that really left through Paystack must always be recordable, even if it exceeds what was paid)
        CheckConstraint("refund_kobo >= 0", name="ck_care_package_orders_refund_kobo"),
        CheckConstraint("extension_days >= 0", name="ck_care_package_orders_extension"),
        CheckConstraint("cancel_months_used IS NULL OR cancel_months_used BETWEEN 0 AND 12", name="ck_care_package_orders_months_used"),
        # ONE live renewal per order (an expired or cancelled one frees the slot).
        Index("uq_care_package_orders_one_live_renewal", "renews_order_id", unique=True,
              postgresql_where=text("renews_order_id IS NOT NULL AND status IN ('pending_payment','active','completed')")),
        Index("ix_care_package_orders_patient_created", "patient_id", "created_at"),
        Index("ix_care_package_orders_status_expiry", "status", "payment_expires_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_code = Column(String, nullable=False)  # PKG- + 8 characters
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=False)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_package_plans.id", ondelete="RESTRICT"), nullable=False)
    family = Column(String, nullable=False)  # copied from the plan: a later plan edit changes nothing
    tier = Column(String, nullable=False)
    plan_snapshot = Column(JSONB, nullable=False)  # {display_name, provider_slots, monthly_visits, slot_schedule} as sold
    term_months = Column(Integer, nullable=False)
    starts_on = Column(Date, nullable=False)
    ends_on = Column(Date, nullable=False)

    # price snapshot (kobo): total = subtotal - discount, subtotal = (monthly_package + monthly_addons) x term
    monthly_package_kobo = Column(BigInteger, nullable=False)
    addons = Column(JSONB, nullable=False)  # [{code, visit_kind, monthly_price_kobo}]
    monthly_addons_kobo = Column(BigInteger, nullable=False)
    subtotal_kobo = Column(BigInteger, nullable=False)
    discount_kobo = Column(BigInteger, nullable=False)
    total_kobo = Column(BigInteger, nullable=False)

    # selection snapshot. Conditions are health data: encrypted like ``bookings.condition_encrypted``.
    task_codes = Column(JSONB, nullable=False)
    condition_codes_encrypted = Column(Text, nullable=True)
    specialist_choices = Column(JSONB, nullable=False)  # [{kinds, kind}]: the either/or picks

    # where the care is: copied from the checkout payload
    patient_address = Column(Text, nullable=True)  # NULL once the patient erased their account (app/services/account_erasure.py)
    patient_latitude = Column(Float, nullable=True)  # NULL (like the address) once an erased patient's order is wiped
    patient_longitude = Column(Float, nullable=True)
    patient_city = Column(String, nullable=False)
    patient_state = Column(String, nullable=False)
    booking_for = Column(String, nullable=False)

    status = Column(String, nullable=False, default="pending_payment", server_default="pending_payment")
    payment_status = Column(String, nullable=False, default="pending", server_default="pending")
    paystack_reference = Column(String, nullable=False)
    paystack_authorization_url = Column(Text, nullable=True)
    paystack_access_code = Column(String, nullable=True)
    payment_expires_at = Column(DateTime, nullable=False)
    paid_at = Column(DateTime, nullable=True)
    paid_kobo = Column(BigInteger, nullable=True)
    paystack_fee_kobo = Column(BigInteger, nullable=True)
    payment_failure_reason = Column(Text, nullable=True)
    # Money received for an order that is not payable any more (expired, cancelled). Nothing refunds from here: a later slice's
    # admin queue reads this flag.
    refund_required = Column(Boolean, nullable=False, default=False, server_default=expression.false())
    refund_required_reason = Column(Text, nullable=True)

    # One order per checkout: the client's key and a hash of what it asked for (a replay with another body is refused).
    idempotency_key = Column(String, nullable=False)
    request_hash = Column(String, nullable=False)
    # The platform cut, the weights and each unit's computed provider pay at creation (design section 8). Internal.
    pay_terms = Column(JSONB, nullable=False)

    # Cancellation (slice 8). A cancelled paid order keeps serving the month that was already running: ``cancel_effective_on`` is its last day.
    cancelled_at = Column(DateTime, nullable=True)
    cancel_effective_on = Column(Date, nullable=True)
    cancel_reason = Column(Text, nullable=True)
    cancelled_by = Column(String, nullable=True)  # patient | admin
    cancelled_by_admin_id = Column(UUID(as_uuid=True), ForeignKey("admin_users.id", name="fk_care_package_orders_cancelled_by_admin", ondelete="SET NULL"), nullable=True)
    cancel_months_used = Column(Integer, nullable=True)  # the months that had started when it was cancelled: used, never refunded
    refund_kobo = Column(BigInteger, nullable=False, default=0, server_default="0")  # what has actually been refunded (succeeded refunds)
    # How many days ``ends_on`` was moved past the term as sold because a month-1 slot went unstaffed (care_package_unfilled.py).
    extension_days = Column(Integer, nullable=False, default=0, server_default="0")

    # Renewal (slice 7): the order this one continues, and when the patient was told about an automatically made renewal (claimed once).
    renews_order_id = Column(UUID(as_uuid=True), ForeignKey("care_package_orders.id", name="fk_care_package_orders_renews"), nullable=True)
    renewal_notified_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)


class CarePackagePayWeight(Base):
    """How heavily one kind of unit weighs when a package month's pool is split (default 1.0 for every kind, so an equal split).
    The owner may change a weight (an audited admin edit comes with the admin catalogue slice); an order copies the weights it
    was priced with, so an edit only reaches new orders."""
    __tablename__ = "care_package_pay_weights"
    __table_args__ = (
        CheckConstraint("kind IN ('carer','nurse','nutritionist','physiotherapist','doctor')", name="ck_care_package_pay_weights_kind"),
        CheckConstraint("weight > 0", name="ck_care_package_pay_weights_weight"),
    )

    kind = Column(String, primary_key=True)
    weight = Column(Numeric(8, 3), nullable=False, default=1)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True)
