"""Background AI check of a care plan's medicines (clinician pack s2): drug-drug interactions and dose inconsistencies.

Off by default (``MEDICATION_AI_CHECK_ENABLED``). Sending medicine data to an outside AI service is the owner's privacy
decision, so while the setting is off this module does nothing at all: no call leaves the server and no row is written.

When on, a medication write commits first and the check runs afterwards in a FastAPI background task, so it can never slow
or block a save and a failure of the service never shows up as a failed save. What leaves the server is, per active medicine,
the name, strength, dose, unit, route and frequency: never the client's name or date of birth, the diagnosis, the reason,
the prescriber, the note or any id. The answer is stored sealed (``care_plan_medication_checks``) as advisory text, shown in
the admin console flagged "for clinician review". It never edits, stops or blocks a medication.

The provider is pluggable: ``PROVIDERS`` maps ``MEDICATION_AI_CHECK_PROVIDER`` to a class with an async ``check`` method.
A failure (no key, timeout, an answer that is not the expected JSON) stores nothing and logs the exception class only.
"""

import logging
from typing import Any, Dict, List, Optional, Protocol
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.care_plan import CarePlan, CarePlanMedication, CarePlanMedicationCheck
from app.services.care_plans import seal_json, unseal_json

log = logging.getLogger(__name__)

CHECK_LABEL = "For clinician review. Automated and advisory: not a medical instruction, and it does not change any medicine."
SENT_FIELDS = ("name", "strength", "dose_amount", "dose_unit", "route")  # plus frequency, which is plaintext on the row
KINDS = ("interaction", "dose")
MAX_FINDINGS, MAX_TEXT, MAX_NAMES = 20, 500, 6
FINDINGS_COLUMN = "care_plan_medication_checks.findings_encrypted"


class MedicationChecker(Protocol):
    provider: str

    async def check(self, medicines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Return raw findings; raise when the service could not answer."""


class GeminiMedicationChecker:
    provider = "gemini"

    async def check(self, medicines: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        from app.services.gemini import gemini_service  # imported late: the client needs a key, and off means off

        answer = await gemini_service.check_medications(medicines)
        findings = answer.get("findings") if isinstance(answer, dict) else None
        if not isinstance(findings, list):
            raise ValueError("unexpected answer shape")
        return findings


PROVIDERS = {"gemini": GeminiMedicationChecker}


def enabled() -> bool:
    return bool(settings.MEDICATION_AI_CHECK_ENABLED) and settings.MEDICATION_AI_CHECK_PROVIDER in PROVIDERS


def schedule(background_tasks: Any, plan_id: UUID) -> None:
    """Called by a write route after its change is committed. Does nothing unless the setting is on, so with it off no task
    is even queued."""
    if enabled():
        background_tasks.add_task(run_in_background, plan_id)


def outgoing(db: Session, plan_id: UUID) -> List[Dict[str, Any]]:
    """The only data a provider ever receives: active medicines, minimised (see the module docstring)."""
    rows = (db.query(CarePlanMedication).filter(CarePlanMedication.plan_id == plan_id, CarePlanMedication.status == "active")
            .order_by(CarePlanMedication.created_at, CarePlanMedication.id).all())
    medicines = []
    for row in rows:
        detail = unseal_json(row.detail_encrypted, plan_id, "care_plan_medications.detail_encrypted")
        medicine = {field: detail.get(field) for field in SENT_FIELDS}
        medicine["frequency"] = row.frequency
        medicines.append(medicine)
    return medicines


def clean(raw: List[Any]) -> List[Dict[str, Any]]:
    """Keep only well-formed findings, bounded in number and length: model text is untrusted and is only ever displayed."""
    findings: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict) or item.get("kind") not in KINDS or not isinstance(item.get("text"), str):
            continue
        text = " ".join(item["text"].split())[:MAX_TEXT]
        names = [" ".join(n.split())[:120] for n in item.get("medications", []) if isinstance(n, str) and n.strip()]
        if text:
            findings.append({"kind": item["kind"], "medications": names[:MAX_NAMES], "text": text})
        if len(findings) >= MAX_FINDINGS:
            break
    return findings


async def check_plan(db: Session, plan_id: UUID, checker: Optional[MedicationChecker] = None) -> Optional[CarePlanMedicationCheck]:
    """Run one check for a plan and store it. Returns None when the setting is off, there is nothing to check or the service
    failed. Never raises."""
    if not enabled():
        return None
    try:
        plan = db.get(CarePlan, plan_id)
        if plan is None or plan.status == "archived":
            return None
        version = plan.version
        medicines = outgoing(db, plan_id)
        if not medicines:
            return None
        checker = checker or PROVIDERS[settings.MEDICATION_AI_CHECK_PROVIDER]()
        findings = clean(await checker.check(medicines))
        # The call can take seconds. Look again, with the row locked, before storing anything: if the plan was archived or
        # erased meanwhile, or a newer write moved its version on (that write queued its own check), this answer is about
        # data that no longer stands and must not be stored (erasure nulls findings; a late insert would undo that).
        plan = db.query(CarePlan).filter(CarePlan.id == plan_id).populate_existing().with_for_update().one_or_none()
        if plan is None or plan.status == "archived" or plan.version != version:
            db.rollback()
            return None
        row = CarePlanMedicationCheck(plan_id=plan_id, status="flagged" if findings else "clear", provider=checker.provider,
                                      medication_count=len(medicines), findings_encrypted=seal_json({"findings": findings}))
        db.add(row)
        db.commit()
        return row
    except Exception as exc:
        db.rollback()
        log.warning("Medication AI check unavailable: %s", type(exc).__name__)
        return None


async def run_in_background(plan_id: UUID) -> None:
    """The background task the write routes schedule (only when ``enabled()``): its own session, closed when done."""
    from app.db.session import SessionLocal

    db = SessionLocal()
    try:
        await check_plan(db, plan_id)
    finally:
        db.close()


def latest(db: Session, plan_id: UUID) -> Optional[Dict[str, Any]]:
    row = (db.query(CarePlanMedicationCheck).filter(CarePlanMedicationCheck.plan_id == plan_id)
           .order_by(CarePlanMedicationCheck.created_at.desc(), CarePlanMedicationCheck.id.desc()).first())
    if row is None:
        return None
    findings = unseal_json(row.findings_encrypted, plan_id, FINDINGS_COLUMN).get("findings", [])
    return {"id": row.id, "status": row.status, "provider": row.provider, "medication_count": row.medication_count,
            "findings": findings, "label": CHECK_LABEL, "checked_at": row.created_at}
