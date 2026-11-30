import uuid
from datetime import datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import declared_attr

from app.db.base import Base

FAMILIES = ("carer", "nurse", "combo")
TIERS = ("basic", "gold", "premium")
TASK_CATEGORIES = ("carer", "nurse")
# Who can be matched (a provider slot) and who can be booked for a visit (a specialist or add-on visit).
PROVIDER_KINDS = ("carer", "nurse")
# A visit kind IS a platform service type (``caregiver.SERVICE_TYPES``): a specialist visit is a child booking of that type.
# The PDF's dietitian and nutritionist are one type, ``nutritionist`` (label "Nutritionist / Dietitian").
VISIT_KINDS = ("nutritionist", "physiotherapist", "doctor", "nurse")


class _Audited:
    """created / updated / updated_by on every catalogue table (admin edits arrive in a later slice)."""
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    @declared_attr
    def updated_by(cls):  # a foreign-key column on a mixin must be a declared_attr
        return Column(UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True)


class CarePackagePlan(_Audited, Base):
    """One (family, tier) with its MONTHLY price and what it contains.

    ``provider_slots``: who is matched, ``[{"kind": "carer", "count": 2}]``. ``monthly_visits``: specialist visits per month,
    ``[{"kinds": ["nutritionist", "physiotherapist"], "count": 1}]``; an entry with two kinds means the patient chooses ONE of
    them, two entries mean both. The composition is data but changes with a migration (it drives staffing), the price and
    the enabled flag are what an admin edits.
    """
    __tablename__ = "care_package_plans"
    __table_args__ = (
        UniqueConstraint("family", "tier", name="uq_care_package_plans_family_tier"),
        CheckConstraint("family IN ('carer','nurse','combo')", name="ck_care_package_plans_family"),
        CheckConstraint("tier IN ('basic','gold','premium')", name="ck_care_package_plans_tier"),
        CheckConstraint("monthly_price_kobo > 0", name="ck_care_package_plans_price"),
        CheckConstraint("jsonb_typeof(provider_slots) = 'array'", name="ck_care_package_plans_slots"),
        CheckConstraint("jsonb_typeof(monthly_visits) = 'array'", name="ck_care_package_plans_visits"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    family = Column(String, nullable=False)
    tier = Column(String, nullable=False)
    display_name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    monthly_price_kobo = Column(BigInteger, nullable=False)
    provider_slots = Column(JSONB, nullable=False)
    monthly_visits = Column(JSONB, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    sort_order = Column(Integer, nullable=False, default=0, server_default="0")


class CarePackageAddon(_Audited, Base):
    """A monthly extra on top of a plan (a doctor visit, a nurse visit). ``families`` lists who may buy it."""
    __tablename__ = "care_package_addons"
    __table_args__ = (
        CheckConstraint("monthly_price_kobo > 0", name="ck_care_package_addons_price"),
        CheckConstraint("jsonb_typeof(families) = 'array'", name="ck_care_package_addons_families"),
        CheckConstraint("visit_kind IN ('nutritionist','physiotherapist','doctor','nurse')",
                        name="ck_care_package_addons_visit_kind"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String, nullable=False, unique=True)
    display_name = Column(String, nullable=False)
    description = Column(Text, nullable=True)
    visit_kind = Column(String, nullable=False)
    monthly_price_kobo = Column(BigInteger, nullable=False)
    families = Column(JSONB, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    sort_order = Column(Integer, nullable=False, default=0, server_default="0")


class CarePackageTermDiscount(_Audited, Base):
    """Upfront-payment discount: a flat amount off the whole order for terms of at least ``min_months`` (largest tier wins)."""
    __tablename__ = "care_package_term_discounts"
    __table_args__ = (
        CheckConstraint("min_months > 0", name="ck_care_package_term_discounts_months"),
        CheckConstraint("discount_kobo >= 0", name="ck_care_package_term_discounts_amount"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    min_months = Column(Integer, nullable=False, unique=True)
    discount_kobo = Column(BigInteger, nullable=False)


class CarePackageTask(_Audited, Base):
    """A task the patient can pick (the PDF's Carer and Nurse role lists). The category drives the package family."""
    __tablename__ = "care_package_tasks"
    __table_args__ = (CheckConstraint("category IN ('carer','nurse')", name="ck_care_package_tasks_category"),)

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String, nullable=False, unique=True)
    category = Column(String, nullable=False)
    label = Column(String, nullable=False)
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    sort_order = Column(Integer, nullable=False, default=0, server_default="0")


class CarePackageCondition(_Audited, Base):
    """A common condition (the PDF's chip list). ``triggers_combo`` marks the twelve that route a mixed selection to the Combo."""
    __tablename__ = "care_package_conditions"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code = Column(String, nullable=False, unique=True)
    label = Column(String, nullable=False)
    triggers_combo = Column(Boolean, nullable=False, default=False, server_default="false")
    enabled = Column(Boolean, nullable=False, default=True, server_default="true")
    sort_order = Column(Integer, nullable=False, default=0, server_default="0")
