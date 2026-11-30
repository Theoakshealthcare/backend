"""Care plans: a nurse's plan for one client, shared with every caregiver assigned to that client.

Whose plan it is (the subject) is one of two keys, never both: ``patient_id`` for a visit booked for oneself,
``care_recipient_id`` for a visit a booker made for somebody else (docs/plans/2026-10-27-caregiver-care-plans-design.md
section 3.2). Every free-text column that describes a person is ``*_encrypted`` (Fernet, ``app.core.security``);
enums, dates, times and ids stay plaintext so they can be filtered and indexed. The ``*_encrypted`` columns are
nullable only so that account erasure can wipe them; the service refuses to write a plan without them.
"""

import uuid

from sqlalchemy import (
    Boolean, CheckConstraint, Column, Date, DateTime, ForeignKey, Index, Integer, SmallInteger, String, Text, Time,
    UniqueConstraint, text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSON, JSONB, UUID

from app.core.clock import utcnow
from app.db.base import Base

RISK_LEVELS = ("low", "medium", "high")
PLAN_STATUSES = ("active", "completed", "archived")
GOAL_FREQUENCIES = ("daily", "weekly", "ongoing", "one_time")
GOAL_STATUSES = ("active", "achieved", "discontinued")
TIME_SLOTS = ("morning", "afternoon", "evening", "night")
REVIEW_STATUSES = ("pending", "approved")
ACTOR_TYPES = ("caregiver", "admin", "system")
OBSERVATION_CATEGORIES = ("observation", "special_note")
MEDICATION_FREQUENCIES = ("once_daily", "twice_daily", "three_times_daily", "four_times_daily", "weekly", "as_needed", "other")
MEDICATION_STATUSES = ("active", "stopped")
MEDICATION_REVISION_ACTIONS = ("add", "update", "stop")
MEDICATION_CHECK_STATUSES = ("clear", "flagged")


def _in(column: str, values) -> str:
    return f"{column} IN (" + ", ".join(f"'{v}'" for v in values) + ")"


class CarePlanTemplate(Base):
    """A starting point a nurse copies into a plan. Not about a person, so nothing here is encrypted. No medicines,
    no doses and no numeric clinical thresholds (those are the nurse's and the prescriber's)."""
    __tablename__ = "care_plan_templates"
    __table_args__ = (
        CheckConstraint(_in("default_risk_level", RISK_LEVELS), name="ck_care_plan_templates_risk"),
        CheckConstraint(_in("clinical_review_status", REVIEW_STATUSES), name="ck_care_plan_templates_review"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    key = Column(String, nullable=False, unique=True)
    name = Column(String, nullable=False)
    summary = Column(Text, nullable=False)
    duration_days = Column(Integer, nullable=False)
    review_every_days = Column(Integer, nullable=True)
    default_risk_level = Column(String, nullable=False)
    # {"goals": [{"title", "target", "frequency"}], "tasks": [{"title", "time_slot", "time_of_day", "days_of_week"}],
    #  "special_instructions": [text]}
    body = Column(JSONB, nullable=False)
    version = Column(Integer, nullable=False, default=1, server_default=text("1"))
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    clinical_review_status = Column(String, nullable=False, default="pending", server_default=text("'pending'"))
    # true: a caregiver who is not a nurse may start and edit a plan from this template (the Elderly template, 0031)
    caregiver_can_use = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    reviewed_by_admin_id = Column(UUID(as_uuid=True), ForeignKey("admin_users.id"), nullable=True)
    reviewed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class CarePlan(Base):
    __tablename__ = "care_plans"
    __table_args__ = (
        CheckConstraint("num_nonnulls(patient_id, care_recipient_id) = 1", name="ck_care_plans_one_subject"),
        CheckConstraint("num_nonnulls(created_by_caregiver_id, created_by_admin_id) = 1",
                        name="ck_care_plans_one_author"),
        CheckConstraint(_in("status", PLAN_STATUSES), name="ck_care_plans_status"),
        CheckConstraint(_in("risk_level", RISK_LEVELS), name="ck_care_plans_risk"),
        CheckConstraint("duration_days BETWEEN 1 AND 365", name="ck_care_plans_duration"),
        CheckConstraint("review_every_days IS NULL OR review_every_days BETWEEN 7 AND 90", name="ck_care_plans_review"),
        # One active plan per client; a race between two creates is an IntegrityError the service maps to 409.
        Index("uq_care_plans_active_patient", "patient_id", unique=True,
              postgresql_where=text("status = 'active' AND patient_id IS NOT NULL")),
        Index("uq_care_plans_active_recipient", "care_recipient_id", unique=True,
              postgresql_where=text("status = 'active' AND care_recipient_id IS NOT NULL")),
        Index("ix_care_plans_created_by_caregiver", "created_by_caregiver_id"),
        Index("ix_care_plans_status_updated", "status", text("updated_at DESC")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    patient_id = Column(UUID(as_uuid=True), ForeignKey("patients.id"), nullable=True)
    care_recipient_id = Column(UUID(as_uuid=True), ForeignKey("care_recipients.id"), nullable=True)
    # Provenance only: the plan is a copy, later template edits never change it.
    template_id = Column(UUID(as_uuid=True), ForeignKey("care_plan_templates.id"), nullable=True)
    template_version = Column(Integer, nullable=True)
    status = Column(String, nullable=False, default="active", server_default=text("'active'"))
    risk_level = Column(String, nullable=False)  # recorded by the author, never computed
    diagnosis_encrypted = Column(Text, nullable=True)  # NOT NULL is enforced by the service; erasure nulls it
    allergies_encrypted = Column(Text, nullable=True)  # encrypted JSON array of strings
    special_instructions_encrypted = Column(Text, nullable=True)  # encrypted JSON array of strings
    start_date = Column(Date, nullable=False)
    duration_days = Column(Integer, nullable=False)
    review_every_days = Column(Integer, nullable=True)
    created_by_caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)
    created_by_admin_id = Column(UUID(as_uuid=True), ForeignKey("admin_users.id"), nullable=True)
    created_from_booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=True)
    # Optimistic concurrency: bumped on every plan or child write.
    version = Column(Integer, nullable=False, default=1, server_default=text("1"))
    completed_at = Column(DateTime, nullable=True)
    archived_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class CarePlanGoal(Base):
    __tablename__ = "care_plan_goals"
    __table_args__ = (
        CheckConstraint(_in("frequency", GOAL_FREQUENCIES), name="ck_care_plan_goals_frequency"),
        CheckConstraint(_in("status", GOAL_STATUSES), name="ck_care_plan_goals_status"),
        Index("ix_care_plan_goals_plan_sort", "plan_id", "sort_order"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    title_encrypted = Column(Text, nullable=True)  # required on write; erasure nulls it
    target_encrypted = Column(Text, nullable=True)
    frequency = Column(String, nullable=False)
    status = Column(String, nullable=False, default="active", server_default=text("'active'"))
    sort_order = Column(Integer, nullable=False, default=0, server_default=text("0"))
    # Family-view groundwork: nothing in v1 sets or reads this, and it defaults to private.
    family_visible = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class CarePlanTask(Base):
    """A task definition ("Check blood pressure", morning, Mon-Fri). The ticks that complete it per day are
    ``CarePlanTaskCompletion``."""
    __tablename__ = "care_plan_tasks"
    __table_args__ = (
        CheckConstraint(_in("time_slot", TIME_SLOTS), name="ck_care_plan_tasks_slot"),
        CheckConstraint("cardinality(days_of_week) BETWEEN 1 AND 7", name="ck_care_plan_tasks_days"),
        Index("ix_care_plan_tasks_plan_active", "plan_id", "is_active"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    title_encrypted = Column(Text, nullable=True)  # required on write; erasure nulls it
    time_slot = Column(String, nullable=False)
    time_of_day = Column(Time, nullable=True)  # display only
    days_of_week = Column(ARRAY(SmallInteger), nullable=False)  # 1 = Monday .. 7 = Sunday
    is_active = Column(Boolean, nullable=False, default=True, server_default=text("true"))
    sort_order = Column(Integer, nullable=False, default=0, server_default=text("0"))
    family_visible = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class CarePlanEvent(Base):
    """Who changed a plan and when. ``detail`` holds field names, ids and counts, never health text."""
    __tablename__ = "care_plan_events"
    __table_args__ = (
        CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_care_plan_events_actor"),
        Index("ix_care_plan_events_plan_created", "plan_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    actor_type = Column(String, nullable=False)
    actor_id = Column(UUID(as_uuid=True), nullable=True)  # null for the system (erasure)
    action = Column(String, nullable=False)
    detail = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class CarePlanTaskCompletion(Base):
    """One tick: this task was done on this day, by this caregiver, during this visit. Unticking deletes the row and writes
    a ``task.untick`` event. ``UNIQUE (task_id, for_date)`` makes two callers racing on the same tick one row."""
    __tablename__ = "care_plan_task_completions"
    __table_args__ = (
        UniqueConstraint("task_id", "for_date", name="uq_care_plan_task_completions_task_date"),
        Index("ix_care_plan_task_completions_booking", "booking_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    task_id = Column(UUID(as_uuid=True), ForeignKey("care_plan_tasks.id"), nullable=False)
    for_date = Column(Date, nullable=False)  # the day in HOME_TIMEZONE; only today can be ticked
    completed_by_caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=False)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=False)
    completed_at = Column(DateTime, nullable=False, default=utcnow)


class CarePlanObservation(Base):
    """A visit note. Append-only: no edit and no delete (a correction is a new note), enforced in the service layer, not by
    a trigger, because erasure must blank ``body_encrypted``. ``family_visible`` is groundwork: no v1 request sets it."""
    __tablename__ = "care_plan_observations"
    __table_args__ = (
        CheckConstraint("num_nonnulls(author_caregiver_id, author_admin_id) = 1", name="ck_care_plan_observations_one_author"),
        CheckConstraint(_in("category", OBSERVATION_CATEGORIES), name="ck_care_plan_observations_category"),
        Index("ix_care_plan_observations_plan_created", "plan_id", text("created_at DESC")),
        # An offline retry carries the same client_entry_id: one row per (author, id), so a replay can never duplicate a note.
        Index("uq_care_plan_observations_client_entry", "author_caregiver_id", "client_entry_id", unique=True,
              postgresql_where=text("client_entry_id IS NOT NULL")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=True)
    author_caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=True)
    author_admin_id = Column(UUID(as_uuid=True), ForeignKey("admin_users.id"), nullable=True)
    category = Column(String, nullable=False, default="observation", server_default=text("'observation'"))
    body_encrypted = Column(Text, nullable=True)  # required on write; null only after erasure
    family_visible = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    created_at = Column(DateTime, nullable=False, default=utcnow)  # the server's clock: the authoritative time of the entry
    # Offline support (care notes append-only + offline slice): the phone's idempotency key and the phone's clock at the moment
    # the note was written, kept for audit. ``addendum_to_id`` links a follow-up to the note it continues.
    client_entry_id = Column(UUID(as_uuid=True), nullable=True)
    client_created_at = Column(DateTime, nullable=True)
    addendum_to_id = Column(UUID(as_uuid=True), ForeignKey("care_plan_observations.id"), nullable=True)


class CarePlanMedication(Base):
    """A medicine the prescriber ordered, as the nurse recorded it. Record only (decision D4): nothing checks a dose or an
    interaction and nothing reminds anyone. Name, strength, dose, route, reason, prescriber and note are one encrypted JSON
    document (``detail_encrypted``); the enums, times and dates stay plaintext. A medication is stopped, never deleted: what a
    client was on matters more than a tidy list. ``detail_encrypted`` is nullable only so that erasure can wipe it."""
    __tablename__ = "care_plan_medications"
    __table_args__ = (
        CheckConstraint(_in("frequency", MEDICATION_FREQUENCIES), name="ck_care_plan_medications_frequency"),
        CheckConstraint(_in("status", MEDICATION_STATUSES), name="ck_care_plan_medications_status"),
        CheckConstraint("end_date IS NULL OR end_date >= start_date", name="ck_care_plan_medications_dates"),
        CheckConstraint("(status = 'stopped') = (stopped_at IS NOT NULL)", name="ck_care_plan_medications_stopped"),
        CheckConstraint("cardinality(times_of_day) <= 12", name="ck_care_plan_medications_times"),
        Index("ix_care_plan_medications_plan_status", "plan_id", "status"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    # Encrypted JSON: name, strength, dose_amount, dose_unit, route, reason, prescribed_by, note. Required on write.
    detail_encrypted = Column(Text, nullable=True)
    frequency = Column(String, nullable=False)
    times_of_day = Column(ARRAY(String), nullable=False, default=list, server_default=text("'{}'"))  # "08:00", display only
    start_date = Column(Date, nullable=False)
    end_date = Column(Date, nullable=True)
    status = Column(String, nullable=False, default="active", server_default=text("'active'"))
    stopped_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)
    updated_at = Column(DateTime, nullable=False, default=utcnow, onupdate=utcnow)


class CarePlanMedicationRevision(Base):
    """One medication write, kept whole: who, when, and the medicine before and after (clinician pack s2: a caregiver may add
    and edit, so every change must be traceable). ``before_encrypted`` is null on an add; ``after_encrypted`` is the medicine
    as it stands after the write. Both are Fernet-sealed JSON snapshots (name, dose and so on are health text, so nothing here
    is plaintext). Append-only: a revision is never edited or deleted. ``supervisor_confirmed`` is the caregiver's own
    statement that they liaised with the Clinical/Nursing Supervisor (null for a nurse or an admin, who are not asked)."""
    __tablename__ = "care_plan_medication_revisions"
    __table_args__ = (
        CheckConstraint(_in("action", MEDICATION_REVISION_ACTIONS), name="ck_care_plan_medication_revisions_action"),
        CheckConstraint(_in("actor_type", ACTOR_TYPES), name="ck_care_plan_medication_revisions_actor"),
        Index("ix_care_plan_medication_revisions_plan_created", "plan_id", "created_at"),
        Index("ix_care_plan_medication_revisions_medication", "medication_id"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    medication_id = Column(UUID(as_uuid=True), ForeignKey("care_plan_medications.id"), nullable=False)
    action = Column(String, nullable=False)
    actor_type = Column(String, nullable=False)
    actor_id = Column(UUID(as_uuid=True), nullable=True)
    supervisor_confirmed = Column(Boolean, nullable=True)
    changed_fields = Column(ARRAY(String), nullable=False, default=list, server_default=text("'{}'"))  # names only
    before_encrypted = Column(Text, nullable=True)
    after_encrypted = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class CarePlanMedicationCheck(Base):
    """The result of one background AI check of a plan's medicines (``MEDICATION_AI_CHECK_ENABLED``, off by default). Advisory
    text for a clinician to review: it never blocks or changes a medication. ``findings_encrypted`` is sealed JSON, a list of
    ``{kind: "interaction" | "dose", medications: [names], text}``; ``status`` is ``clear`` when the service found nothing.
    The row says which provider answered and for how many medicines, nothing else."""
    __tablename__ = "care_plan_medication_checks"
    __table_args__ = (
        CheckConstraint(_in("status", MEDICATION_CHECK_STATUSES), name="ck_care_plan_medication_checks_status"),
        Index("ix_care_plan_medication_checks_plan_created", "plan_id", "created_at"),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=False)
    status = Column(String, nullable=False)
    provider = Column(String, nullable=False)
    medication_count = Column(Integer, nullable=False)
    findings_encrypted = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)


class VisitDocumentation(Base):
    """A caregiver's own documentation for a visit (clinician pack, section 1: "a space for the caregiver to make own
    documentation"). Private to its author and the admin console: it is never sent to the patient or the family. Append-only,
    like the visit notes (a correction is a new entry). ``body_encrypted`` is Fernet ciphertext, nullable only so that
    account erasure can blank it. ``plan_id`` is the client's active plan when there was one at the time of writing."""
    __tablename__ = "visit_documentation"
    __table_args__ = (
        Index("ix_visit_documentation_booking_created", "booking_id", "created_at"),
        Index("ix_visit_documentation_caregiver_created", "caregiver_id", text("created_at DESC")),
        Index("uq_visit_documentation_client_entry", "caregiver_id", "client_entry_id", unique=True,
              postgresql_where=text("client_entry_id IS NOT NULL")),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    caregiver_id = Column(UUID(as_uuid=True), ForeignKey("caregivers.id"), nullable=False)
    booking_id = Column(UUID(as_uuid=True), ForeignKey("bookings.id"), nullable=False)
    plan_id = Column(UUID(as_uuid=True), ForeignKey("care_plans.id"), nullable=True)
    body_encrypted = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=utcnow)  # the server's clock: the authoritative time of the entry
    client_entry_id = Column(UUID(as_uuid=True), nullable=True)  # the phone's idempotency key (offline retries)
    client_created_at = Column(DateTime, nullable=True)  # the phone's clock when the entry was written (audit only)
    addendum_to_id = Column(UUID(as_uuid=True), ForeignKey("visit_documentation.id"), nullable=True)
