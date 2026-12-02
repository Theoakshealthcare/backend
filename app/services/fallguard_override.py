"""A clinician's review of a FallGuard tier (handover PDF rule 14, SR-9, section 8 ``POST /assessments/{id}/override``).

The stored result is never edited (SR-8). A review is a separate append-only row (``fg_override``); the latest row of an assessment is
the tier shown, and a second review supersedes the first by being newer, deleting nothing. Rules (the owner's, 2026-12-01):

1. **Who.** An approved nurse, physiotherapist or doctor with a verified, unexpired licence for that role, who also has the admin-set
   ``fallguard_trained`` flag (``Caregiver.fallguard_trained``). ``clinician_state`` says which of those is missing.
2. **Which patient.** Only one the clinician has a current booking, or one starting within the next-booking horizon (48 h, the same
   setting as "Alert my carer"), with; AND the patient has an ACTIVE SHARING consent (``FallGuardConsentService.require``, SR-10). A
   patient id nobody may see and an unknown one get the identical 404, so a clinician cannot probe for who is a patient.
3. **Direction.** A clinician may raise the tier, or lower it only down to the floor the safety gate set (``gate_tier``); going under
   it is refused (422 ``fallguard_override_below_gate``). ``lowered_below_gate`` is therefore always false (the table checks it too).
4. **The note.** Required, at most ``NOTE_MAX_CHARS`` characters, free text about a person's health: sealed (Fernet) like the answers,
   shown to clinicians and admins, never to the patient, and part of key rotation and erasure.
5. **Audit.** Every review, and every clinician read of a result, writes a row of ``fg_audit_log`` (ids and an action word only).
6. **Rate limit.** Per clinician and per assessment per hour (settings), 429 ``fallguard_override_rate_limited``.

All of it lives here, not in the route, so no caller can skip a guard. Guards run in this order: clinician, patient access, SHARING, then
the content of the request.
"""

import logging
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from app.core.clock import local_today, utcnow
from app.core.config import settings
from app.db.models.caregiver import Caregiver, CaregiverSkill
from app.db.models.fallguard import (
    FG_OVERRIDE_REASONS,
    FG_OVERRIDE_TIERS,
    FallGuardAssessment,
    FallGuardOverride,
)
from app.db.models.notification import Notification
from app.db.models.patient import Patient
from app.db.models.user import User
from app.services import fallguard_audit, provider_roles
from app.services import fallguard_recommendations as recommendations
from app.services import fallguard_pdf as pdf
from app.services import fallguard_questionnaire as questionnaire
from app.services.fallguard_carer_alert import caregiver_has_visit
from app.services.fallguard_consent import ConsentError, FallGuardConsentService
from app.services.fallguard_errors import FallGuardSubmissionError
from app.services.push import get_push_service

log = logging.getLogger(__name__)

NOTE_MAX_CHARS = 500
CLINICAL_ROLES = ("nurse", "doctor", "physiotherapist")  # the roles in the app that may review a tier
AUDIT_ROLE = {"nurse": "NURSE", "doctor": "DOCTOR", "physiotherapist": "PHYSIO"}
RANK = {t: i for i, t in enumerate(FG_OVERRIDE_TIERS)}
OVERRIDE_LABEL = questionnaire.CONTENT["messages"]["overridden.label"]  # "Reviewed by your clinician" (PDF Appendix C)
PUSH_TYPE = "fallguard_result_reviewed"
PUSH_TARGET = "fallguard_result"  # the screen the patient app opens
PUSH_TITLE = "Oakly"
PUSH_BODY = "A clinician has reviewed your result. Tap to see it."  # generic: no tier, no health detail on the lock screen

# Plain wording for the seven reason codes (the handover names the codes, not the words; the clinical lead may reword them).
REASON_LABELS = {
    "RECENT_FALL_NOT_CAPTURED": "A recent fall is not in the answers",
    "COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS": "Memory or thinking problems affected the answers",
    "INFORMANT_DISAGREES": "A family member or carer disagrees with the answers",
    "SCORE_UNDERSTATED_RISK": "The score is lower than this person's real risk",
    "SCORE_OVERSTATED_RISK": "The score is higher than this person's real risk",
    "OBJECTIVE_TEST_FINDINGS": "My own tests and observations show something different",
    "OTHER": "Another reason (say what in the note)",
}
assert tuple(REASON_LABELS) == FG_OVERRIDE_REASONS


def _refuse(code: str, message: str, status: int = 403, fields: Optional[Dict[str, Any]] = None) -> FallGuardSubmissionError:
    return FallGuardSubmissionError(code, message, fields=fields, http_status=status)


# --- who may review ---------------------------------------------------------------------------------------------------------

@dataclass
class Clinician:
    user: User
    caregiver: Caregiver
    role: str  # the capacity they act in (the first of nurse, doctor, physiotherapist that has a verified licence)


NOT_ELIGIBLE_MESSAGES = {
    "not_approved": "Your Oakly account is not approved yet.",
    "not_a_clinician": "Only approved nurses, physiotherapists and doctors can review a FallGuard result.",
    "licence_not_verified": "Your professional licence has to be verified before you can review a FallGuard result.",
    "not_trained": "You need FallGuard training from Oakly before you can review a result. Please contact the Oakly team.",
}


def _verified_roles(db: Session, caregiver: Caregiver, today: date) -> Tuple[List[str], List[str]]:
    """(granted clinical roles, those of them with a verified licence that has not expired)."""
    granted = {s.service_type for s in db.query(CaregiverSkill).filter(CaregiverSkill.caregiver_id == caregiver.id)}
    roles = [r for r in CLINICAL_ROLES if r in granted]
    licences = [d for d in provider_roles.licence_documents(db, caregiver.id)
                if d.verification_status == "verified" and (d.expires_on is None or d.expires_on >= today)]
    return roles, [r for r in roles if any(d.service_type in (None, r) for d in licences)]


def state_for(db: Session, caregiver: Optional[Caregiver]) -> Dict[str, Any]:
    """Where this caregiver stands: ``eligible`` and, when not, the first missing ``reason`` (not_approved, not_a_clinician,
    licence_not_verified, not_trained). ``roles`` are the clinical roles with a verified licence."""
    state: Dict[str, Any] = {"eligible": False, "reason": None, "fallguard_trained": False, "roles": [], "role": None}
    if caregiver is None or caregiver.profile_status != "approved" or not caregiver.user.is_active:
        state["reason"] = "not_approved"
        return state
    state["fallguard_trained"] = bool(caregiver.fallguard_trained)
    granted, verified = _verified_roles(db, caregiver, local_today())
    state["roles"] = verified
    if not granted:
        state["reason"] = "not_a_clinician"
    elif not verified:
        state["reason"] = "licence_not_verified"
    elif not caregiver.fallguard_trained:
        state["reason"] = "not_trained"
    else:
        state.update(eligible=True, role=verified[0])
    return state


def clinician_state(db: Session, user: User) -> Dict[str, Any]:
    return state_for(db, db.query(Caregiver).filter(Caregiver.user_id == user.id).first())


def require_clinician(db: Session, user: User) -> Clinician:
    state = clinician_state(db, user)
    if not state["eligible"]:
        raise _refuse("fallguard_clinician_not_eligible", NOT_ELIGIBLE_MESSAGES[state["reason"]], fields={"reason": state["reason"]})
    return Clinician(user=user, caregiver=db.query(Caregiver).filter(Caregiver.user_id == user.id).one(), role=state["role"])


def _no_access() -> FallGuardSubmissionError:
    # One answer for "no such patient" and "not a patient of yours": a clinician must not learn who uses FallGuard.
    return _refuse("fallguard_patient_not_available",
                   "You can only open the result of a client you have a visit booked with in the next two days.", 404)


def _patient_for(db: Session, clinician: Clinician, patient_id: UUID) -> Patient:
    patient = db.get(Patient, patient_id)
    if patient is None or not caregiver_has_visit(db, patient, clinician.caregiver.id, utcnow()):
        raise _no_access()
    try:
        FallGuardConsentService(db).require(patient.id, "SHARING")  # SR-10: the client has to have agreed to share
    except ConsentError as exc:
        raise _refuse("fallguard_consent_required", "This client has not agreed to share their result with clinicians.",
                      exc.http_status, exc.fields) from exc
    return patient


# --- reading ----------------------------------------------------------------------------------------------------------------

def effective_override(assessment: FallGuardAssessment) -> Optional[FallGuardOverride]:
    return assessment.overrides[-1] if assessment.overrides else None


def shown_recommendations(assessment: FallGuardAssessment, stored: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """The recommendations that go with the tier SHOWN. The stored ones were worked out for the original tier ("keep active" for a LOW,
    "a clinical assessment is recommended" for a HIGH); a reviewed tier would sit beside advice written for another one, so for a
    reviewed result they are worked out again from the same answers and scoring with the reviewed tier (the catalogue is pure and
    versioned). An unreviewed result returns what was stored."""
    if not stored:
        return None
    review = effective_override(assessment)
    if review is None or not stored["scoring"].get("eligible"):
        return stored["recommendations"]
    scoring = {**stored["scoring"], "final_tier": review.new_tier}
    return recommendations.split_top(recommendations.applicable(assessment.answers_json or {}, scoring))


def overridden_view(override: Optional[FallGuardOverride]) -> Optional[Dict[str, Any]]:
    """What the PATIENT sees: the label, the new tier, the original tier and when. Never the reason, the note or who."""
    if override is None:
        return None
    return {"label": OVERRIDE_LABEL, "tier": override.new_tier, "original_tier": override.original_tier,
            "reviewed_at": override.created_at}


def _clinician_names(db: Session, ids: List[UUID]) -> Dict[UUID, str]:
    if not ids:
        return {}
    return {uid: name for uid, name in db.execute(select(Caregiver.user_id, Caregiver.full_name).where(Caregiver.user_id.in_(ids)))}


def _override_row(o: FallGuardOverride, names: Dict[UUID, str], current: bool) -> Dict[str, Any]:
    return {"id": o.id, "tier": o.new_tier, "previous_tier": o.previous_tier, "reason_code": o.reason_code,
            "reason": REASON_LABELS[o.reason_code], "note": o.note,
            "clinician": {"name": names.get(o.clinician_id), "role": o.clinician_role}, "created_at": o.created_at,
            "current": current}


def clinician_view(db: Session, assessment: FallGuardAssessment, patient: Patient) -> Dict[str, Any]:
    """The result as a reviewing clinician needs it: the tier and why, the floor, and every earlier review with its note. No answers."""
    stored = (assessment.result_json or {}).get("scoring") or {}
    overrides = list(assessment.overrides)
    names = _clinician_names(db, sorted({o.clinician_id for o in overrides}, key=str))
    last = overrides[-1] if overrides else None
    original = assessment.final_tier
    return {
        "assessment_id": assessment.id,
        "patient": {"id": patient.id, "name": patient.full_name},
        "assessed_at": assessment.created_at,
        "can_override": original is not None,  # an under-60 result and a retired v1 check have no tier to review
        "original_tier": original,
        "shown_tier": last.new_tier if last else original,
        "gate_tier": assessment.gate_tier,
        "lowest_allowed_tier": assessment.gate_tier,
        "urgent": bool(assessment.urgent),
        "provisional": bool(stored.get("provisional") or stored.get("incomplete")),
        # SP-07 (owner 2026-12-02): a trained clinician sees the server's Part B score; the patient never does (v2 shows the tier only).
        # Null when the result carries none (an under-60 result, a retired v1 check). Never worked out here: the stored number only.
        "score": stored.get("score") if stored else None,
        "why": pdf.why_lines(stored) if stored else [],
        "overrides": [_override_row(o, names, current=o is last) for o in reversed(overrides)],  # newest first
        "reasons": [{"code": c, "label": REASON_LABELS[c]} for c in FG_OVERRIDE_REASONS],
        "tiers": list(FG_OVERRIDE_TIERS),
        "note_max_chars": NOTE_MAX_CHARS,
    }


def latest_for_clinician(db: Session, user: User, patient_id: UUID) -> Dict[str, Any]:
    """The patient's newest result, for a clinician who may see it. Audited."""
    clinician = require_clinician(db, user)
    patient = _patient_for(db, clinician, patient_id)
    assessment = (db.query(FallGuardAssessment).filter(
        FallGuardAssessment.patient_id == patient.id, FallGuardAssessment.questionnaire_version.is_not(None))
        .order_by(FallGuardAssessment.created_at.desc()).first())
    if assessment is None:
        raise _refuse("fallguard_no_assessment", "This client has not done a FallGuard check yet.", 404)
    fallguard_audit.record(db, action=fallguard_audit.VIEWED_BY_CLINICIAN, object_type="assessment", object_id=assessment.id,
                           actor_id=user.id, actor_role=AUDIT_ROLE[clinician.role], subject_id=patient.id)
    db.commit()
    return clinician_view(db, assessment, patient)


def admin_history(db: Session, admin_id: UUID, assessment_id: UUID) -> Dict[str, Any]:
    """Every review of one result with its note, for an admin who may read clinical data (the route checks ``clinical.read``).
    Audited: it is a read of health text by a non-subject."""
    assessment = db.get(FallGuardAssessment, assessment_id)
    if assessment is None:
        raise _refuse("fallguard_assessment_not_found", "That assessment was not found.", 404)
    overrides = list(assessment.overrides)
    names = _clinician_names(db, sorted({o.clinician_id for o in overrides}, key=str))
    last = overrides[-1] if overrides else None
    fallguard_audit.record(db, action=fallguard_audit.OVERRIDES_READ_BY_ADMIN, object_type="assessment", object_id=assessment.id,
                           actor_id=admin_id, actor_role="ADMIN", subject_id=assessment.patient_id)
    db.commit()
    return {"assessment_id": assessment.id, "original_tier": assessment.final_tier,
            "shown_tier": last.new_tier if last else assessment.final_tier,
            "overrides": [_override_row(o, names, current=o is last) for o in reversed(overrides)]}


# --- writing ----------------------------------------------------------------------------------------------------------------

def _lock(db: Session, assessment_id) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"fg_override:{assessment_id}"})


def _lock_clinician(db: Session, clinician_id) -> None:
    db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"), {"k": f"fg_override_clinician:{clinician_id}"})


def _check_content(new_tier: Any, reason_code: Any, note: Any) -> str:
    if new_tier not in FG_OVERRIDE_TIERS:
        raise _refuse("fallguard_invalid_tier", "Choose Low, Intermediate or High.", 422, {"new_tier": "invalid"})
    if reason_code not in FG_OVERRIDE_REASONS:
        raise _refuse("fallguard_invalid_reason", "Choose a reason from the list.", 422, {"reason_code": "invalid"})
    text_note = note.strip() if isinstance(note, str) else ""
    if not text_note:
        raise _refuse("fallguard_note_required", "Write a short note saying why.", 422, {"note": "required"})
    if len(text_note) > NOTE_MAX_CHARS:
        raise _refuse("fallguard_note_too_long", f"The note can be at most {NOTE_MAX_CHARS} characters.", 422,
                      {"note": "too_long", "max_chars": NOTE_MAX_CHARS})
    return text_note


def _check_rate(db: Session, clinician_id, assessment_id) -> None:
    since = utcnow() - timedelta(hours=1)
    mine = db.scalar(select(func.count()).select_from(FallGuardOverride).where(
        FallGuardOverride.clinician_id == clinician_id, FallGuardOverride.created_at > since))
    here = db.scalar(select(func.count()).select_from(FallGuardOverride).where(
        FallGuardOverride.assessment_id == assessment_id, FallGuardOverride.created_at > since))
    if mine >= settings.FALLGUARD_OVERRIDE_MAX_PER_CLINICIAN_PER_HOUR or here >= settings.FALLGUARD_OVERRIDE_MAX_PER_ASSESSMENT_PER_HOUR:
        raise _refuse("fallguard_override_rate_limited", "Too many reviews in the last hour. Please try again later.", 429,
                      {"retry_after_seconds": 3600})


def apply_override(db: Session, user: User, assessment_id: UUID, *, new_tier: Any, reason_code: Any, note: Any,
                   idempotency_key: Optional[str] = None) -> Tuple[FallGuardOverride, bool, FallGuardAssessment]:
    """Review one result's tier. Returns ``(row, replayed, assessment)``; ``replayed`` is True when the very same review by the
    same clinician already stands, or when ``idempotency_key`` names a review this clinician already made (a retry whose first answer was
    lost, even if somebody reviewed after it): nothing is written or sent. The same key with a different body is 409. Commits."""
    clinician = require_clinician(db, user)
    assessment = db.get(FallGuardAssessment, assessment_id)
    if assessment is None:
        raise _no_access()
    patient = _patient_for(db, clinician, assessment.patient_id)
    wanted_note = _check_content(new_tier, reason_code, note)
    _lock(db, assessment.id)  # two reviews of one result run one after the other
    _lock_clinician(db, user.id)  # ... and one clinician's reviews are counted one at a time (the rate limit)
    db.refresh(assessment)
    if idempotency_key is not None:
        done = db.query(FallGuardOverride).filter(
            FallGuardOverride.assessment_id == assessment.id, FallGuardOverride.clinician_id == user.id,
            FallGuardOverride.idempotency_key == idempotency_key).first()
        if done is not None:
            # After the person's data was erased the note is gone (NULL): a genuine retry is then judged on the tier and the reason.
            same_note = done.note is None or done.note == wanted_note
            if (done.new_tier, done.reason_code) != (new_tier, reason_code) or not same_note:
                raise _refuse("idempotency_key_reused", "This Idempotency-Key was already used for a different review. Use a new key.", 409)
            db.rollback()
            return done, True, assessment
    if assessment.final_tier is None or assessment.gate_tier is None:
        raise _refuse("fallguard_not_overridable", "This check has no tier to review.", 422)
    newest = db.scalar(select(FallGuardAssessment.id).where(
        FallGuardAssessment.patient_id == patient.id, FallGuardAssessment.questionnaire_version.is_not(None))
        .order_by(FallGuardAssessment.created_at.desc()).limit(1))
    if newest != assessment.id:  # the review screen shows only the newest result, and only what was shown (and audited) may be reviewed
        raise _refuse("fallguard_not_latest", "Only the client's newest result can be reviewed.", 409)
    current = effective_override(assessment)
    shown = current.new_tier if current else assessment.final_tier
    if (current is not None and current.clinician_id == user.id and current.new_tier == new_tier
            and current.reason_code == reason_code and current.note == wanted_note):
        db.rollback()
        return current, True, assessment
    if RANK[new_tier] < RANK[assessment.gate_tier]:
        raise _refuse("fallguard_override_below_gate",
                      "The tier cannot go lower than the safety check allows for this person.", 422,
                      {"gate_tier": assessment.gate_tier, "lowest_allowed_tier": assessment.gate_tier})
    if new_tier == shown:
        raise _refuse("fallguard_override_no_change", "That is already the tier shown for this result.", 422, {"shown_tier": shown})
    _check_rate(db, user.id, assessment.id)
    row = FallGuardOverride(
        assessment_id=assessment.id, patient_id=patient.id, clinician_id=user.id, clinician_role=clinician.role,
        original_tier=assessment.final_tier, previous_tier=shown, gate_tier=assessment.gate_tier, new_tier=new_tier,
        reason_code=reason_code, lowered_below_gate=False, created_at=utcnow(), idempotency_key=idempotency_key)
    row.note = wanted_note
    db.add(row)
    fallguard_audit.record(db, action=fallguard_audit.OVERRIDDEN, object_type="assessment", object_id=assessment.id,
                           actor_id=user.id, actor_role=AUDIT_ROLE[clinician.role], subject_id=patient.id)
    notification = Notification(
        user_id=patient.user_id, type=PUSH_TYPE, title=PUSH_TITLE, body=PUSH_BODY,
        data={"target": PUSH_TARGET, "assessment_id": str(assessment.id)})
    db.add(notification)
    patient_user_id, assessment_key = patient.user_id, str(assessment.id)
    db.commit()
    _push(db, patient_user_id, assessment_key, str(notification.id))
    db.refresh(assessment)
    return row, False, assessment


def _push(db: Session, user_id, assessment_id: str, notification_id: str) -> None:
    """Best effort, after the commit, on a session of its own (the push service commits when it prunes dead tokens). Never raises:
    the review stands whether or not a phone was reached; the notice is also in the patient's feed."""
    session = Session(bind=db.get_bind())
    try:
        get_push_service().send_to_users(
            session, [user_id], title=PUSH_TITLE, body=PUSH_BODY,
            data={"type": PUSH_TYPE, "target": PUSH_TARGET, "assessment_id": assessment_id, "notification_id": notification_id})
    except Exception:  # noqa: BLE001 - never undo a committed review
        log.warning("FallGuard override push failed", exc_info=True)
    finally:
        session.close()


def override_response(row: FallGuardOverride, replayed: bool, assessment: FallGuardAssessment, db: Session) -> Dict[str, Any]:
    names = _clinician_names(db, [row.clinician_id])
    # ``current`` and ``shown_tier`` are what the patient sees NOW: for a replayed review that has since been replaced they are the
    # newer review's, not this row's.
    latest = effective_override(assessment) or row
    return {"override": _override_row(row, names, current=row.id == latest.id), "replayed": replayed,
            "original_tier": row.original_tier, "shown_tier": latest.new_tier}
