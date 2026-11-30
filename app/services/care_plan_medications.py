"""Care plan medications: add, edit and stop (slice B3). Record only (decision D4).

A medication is what the prescriber ordered, as the nurse wrote it down. Nothing in this module checks a dose, compares two
medicines, schedules a reminder or records that a dose was given; administration is a visit task, ticked like any other.

The descriptive fields (name, strength, dose, route, reason, prescriber, note) are one Fernet-sealed JSON document; the
frequency, times of day and dates stay plaintext. There is no plaintext fallback (see care_plans.py). A medication is stopped,
never deleted, and a stopped one is history: it cannot be edited, only a new one recorded. Every write holds the plan row
``FOR UPDATE`` like the goal and task writes, bumps the plan's ``version`` and appends an event that carries ids and field
names, never health text.

Clinician pack s2 widened who may write: any caregiver with a live visit for the client may add and edit (a nurse may also
stop). Because that is wider than "the person who knows the prescriber", every write also appends a revision row
(``care_plan_medication_revisions``): who, when, and the medicine before and after as sealed snapshots. A caregiver who is not
a nurse must state that they liaised with the Clinical/Nursing Supervisor (``supervisor_confirmed``); the statement is stored on
the revision, not verified (there is no supervisor account to verify it against).
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models.care_plan import CarePlanMedication, CarePlanMedicationRevision
from app.db.models.caregiver import Caregiver
from app.schemas.care_plan import MAX_MEDICATIONS, MedicationCreate, MedicationPatch
from app.services import care_plans as base
from app.services.care_plan_access import is_care_plan_author
from app.services.care_plans import (
    Actor, AdminActor, CarePlanError, InvalidPlan, actor_event, local_today, seal_json, unseal_json,
)

DETAIL_COLUMN = "care_plan_medications.detail_encrypted"


class MedicationStopped(CarePlanError):
    code, message = "medication_stopped", "This medication was stopped. Record a new one instead of editing it."


class SupervisorLiaisonRequired(CarePlanError):
    code = "supervisor_liaison_required"
    message = ("Medicines are recorded in liaison with the Clinical/Nursing Supervisor. Confirm you have spoken to them "
               "(supervisor_confirmed: true).")


def _liaison(db: Session, actor: Actor, confirmed: Optional[bool]) -> Optional[bool]:
    """A caregiver who is not a nurse must confirm the supervisor liaison; a nurse or an admin is not asked (None stored)."""
    if isinstance(actor, Caregiver) and not is_care_plan_author(db, actor):
        if confirmed is not True:
            raise SupervisorLiaisonRequired()
        return True
    return None


def _snapshot(medication: CarePlanMedication) -> Dict[str, Any]:
    """The medicine as one JSON-safe dict (the same fields a response carries), for a revision's before/after."""
    out = base._medication_out(medication)
    return {key: (value.isoformat() if isinstance(value, (date, datetime)) else str(value) if key == "id" else value)
            for key, value in out.items()}


def _revise(db: Session, actor: Actor, medication: CarePlanMedication, action: str, before: Optional[Dict[str, Any]],
            changed: List[str], liaison: Optional[bool]) -> None:
    """Append the revision in the caller's transaction: it commits or rolls back with the change."""
    by_admin = isinstance(actor, AdminActor)
    db.add(CarePlanMedicationRevision(
        plan_id=medication.plan_id, medication_id=medication.id, action=action,
        actor_type="admin" if by_admin else "caregiver", actor_id=actor.admin.id if by_admin else actor.id,
        supervisor_confirmed=liaison, changed_fields=changed,
        before_encrypted=seal_json(before) if before is not None else None,
        after_encrypted=seal_json(_snapshot(medication))))


def _active_count(db: Session, plan_id: UUID) -> int:
    return db.query(CarePlanMedication.id).filter(CarePlanMedication.plan_id == plan_id,
                                                  CarePlanMedication.status == "active").count()


def _locked(db: Session, medication_id: UUID) -> CarePlanMedication:
    return (db.query(CarePlanMedication).filter(CarePlanMedication.id == medication_id).populate_existing()
            .with_for_update().one())


def _check_dates(start, end) -> None:
    if end is not None and end < start:
        raise InvalidPlan("end_date cannot be before start_date")


def add_medication(db: Session, actor: Actor, plan_id: UUID, payload: MedicationCreate) -> Tuple[CarePlanMedication, int]:
    liaison = _liaison(db, actor, payload.supervisor_confirmed)
    try:
        plan = base._lock_editable(db, plan_id, payload.expected_version)
        if _active_count(db, plan.id) >= MAX_MEDICATIONS:
            raise InvalidPlan(f"a plan can have at most {MAX_MEDICATIONS} active medications")
        start = payload.start_date or local_today()
        _check_dates(start, payload.end_date)
        medication = CarePlanMedication(
            plan_id=plan.id, detail_encrypted=seal_json({f: getattr(payload, f) for f in base.MEDICATION_DETAIL_FIELDS}),
            frequency=payload.frequency, times_of_day=list(payload.times_of_day), start_date=start, end_date=payload.end_date)
        db.add(medication)
        db.flush()
        _revise(db, actor, medication, "add", None, list(base.MEDICATION_DETAIL_FIELDS) + ["frequency", "times_of_day", "start_date", "end_date"], liaison)
        actor_event(db, plan.id, actor, "med.add", {"medication_id": str(medication.id)})
        base._touch(plan)
        version = plan.version
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(medication)
    return medication, version


def update_medication(db: Session, actor: Actor, medication: CarePlanMedication,
                      payload: MedicationPatch) -> Tuple[CarePlanMedication, int]:
    sent = payload.model_fields_set - {"expected_version", "supervisor_confirmed"}
    liaison = _liaison(db, actor, payload.supervisor_confirmed)
    try:
        plan = base._lock_editable(db, medication.plan_id, payload.expected_version)
        medication = _locked(db, medication.id)
        if medication.status == "stopped":
            raise MedicationStopped()
        before = _snapshot(medication)
        changed: List[str] = []
        detail: Dict[str, Any] = unseal_json(medication.detail_encrypted, plan.id, DETAIL_COLUMN)
        for name in base.MEDICATION_DETAIL_FIELDS:
            if name in sent:
                detail[name] = getattr(payload, name)
                changed.append(name)
        if any(name in changed for name in base.MEDICATION_DETAIL_FIELDS):
            medication.detail_encrypted = seal_json(detail)
        for name in ("frequency", "start_date", "end_date"):
            if name in sent:
                setattr(medication, name, getattr(payload, name))
                changed.append(name)
        if "times_of_day" in sent:
            medication.times_of_day = list(payload.times_of_day)
            changed.append("times_of_day")
        _check_dates(medication.start_date, medication.end_date)
        if changed:
            medication.updated_at = utcnow()
            db.flush()
            _revise(db, actor, medication, "update", before, changed, liaison)
            actor_event(db, plan.id, actor, "med.update",
                         {"medication_id": str(medication.id), "fields": changed})
            base._touch(plan)
        version = plan.version
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(medication)
    return medication, version


def stop_medication(db: Session, actor: Actor, medication: CarePlanMedication,
                    expected_version: int) -> Tuple[CarePlanMedication, int]:
    """Stopping keeps the row, so the plan still shows what the client was on. Stopping a stopped one changes nothing."""
    try:
        plan = base._lock_editable(db, medication.plan_id, expected_version)
        medication = _locked(db, medication.id)
        if medication.status != "stopped":
            before = _snapshot(medication)
            now = utcnow()
            medication.status, medication.stopped_at, medication.updated_at = "stopped", now, now
            _revise(db, actor, medication, "stop", before, ["status"], None)
            actor_event(db, plan.id, actor, "med.stop", {"medication_id": str(medication.id)})
            base._touch(plan)
        version = plan.version
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(medication)
    return medication, version


def medication_out(medication: CarePlanMedication) -> Dict[str, Any]:
    return base._medication_out(medication)
