from fastapi import APIRouter, Depends, Header, HTTPException, status, Query, Response, BackgroundTasks
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from typing import List, Optional
from uuid import UUID
from datetime import datetime
import asyncio
import logging

from app.api.deps import get_db, get_current_user
from app.db.models.user import User
from app.db.models.patient import Patient
from app.db.models.caregiver import Caregiver
from app.db.models.patient_vital import PatientVital
from app.schemas.patient_vital import PatientVitalCreate, PatientVitalResponse
from app.services.patient_vital import PatientVitalService
from app.services.care_alerts import on_vital_recorded
from app.services import offline_entries as offline
from app.services.vital_flags import patient_context, vital_response
from app.services.gemini import GeminiService, gemini_service
from app.services.patient_caregiver_access import PatientCaregiverAccessService
from app.services.vitals_access import caregiver_can_access_vitals
from app.schemas.patient_caregiver_access import (
    PatientCaregiverAccessGrant, PatientCaregiverAccessRevoke, PatientCaregiverAccessResponse
)

router = APIRouter()
logger = logging.getLogger(__name__)

def get_vital_service(db: Session = Depends(get_db)):
    return PatientVitalService(db)

def get_gemini_service():
    return gemini_service

def get_access_service(db: Session = Depends(get_db)):
    return PatientCaregiverAccessService(db)

# --- Helper: Permission check ---
def can_access_vitals(current_user: User, patient_id: UUID, db: Session) -> bool:
    if current_user.user_type == "patient":
        patient = db.query(Patient).filter(Patient.user_id == current_user.id).first()
        return patient and str(patient.id) == str(patient_id)
    elif current_user.user_type == "caregiver":
        caregiver = db.query(Caregiver).filter(Caregiver.user_id == current_user.id).first()
        if not caregiver:
            return False
        return caregiver_can_access_vitals(db, caregiver.id, patient_id)
    return False

# --- Write rule: patients read their vitals, caregivers record them ---
PATIENT_CANNOT_WRITE = "Vitals are recorded by your caregiver during a visit."


def refuse_patient_write(current_user: User) -> None:
    """A patient sees their readings but never adds, edits or deletes one: a caregiver records them at a visit.

    Checked before anything is looked up, so a patient learns nothing about other people's readings.
    """
    if current_user.user_type == "patient":
        raise HTTPException(status_code=403, detail=PATIENT_CANNOT_WRITE)


# --- Create Vital ---
def _same_reading(row: PatientVital, data: PatientVitalCreate) -> bool:
    return (row.patient_id == data.patient_id and row.vital_type == data.vital_type and row.value == data.value
            and row.unit == data.unit and (row.notes or None) == (data.notes or None)
            and row.corrects_vital_id == data.corrects_vital_id)


CORRECTION_INVALID = {"code": "correction_target_invalid",
                      "message": "The reading you are correcting was not found, or it has already been corrected."}


def _correction_target(db: Session, current_user: User, data: PatientVitalCreate, header: Optional[str],
                       service: PatientVitalService) -> bool:
    """Apply the correction rule to ``data`` before anything is saved; returns True when the correction was NOT applied.

    * The target must be a reading of the same patient that has not been corrected yet, else ``422 correction_target_invalid``
      (one answer for a reading that does not exist, one of another patient and one already corrected, so nothing is revealed).
    * **Only the person who recorded the target may supersede it.** A reading hides another one (it leaves "latest" and the flags),
      so a colleague, however much access they have to the patient, could otherwise bury a nurse's critical reading. Anyone else
      who names it gets an independent reading: ``corrects_vital_id`` is cleared, the reading is rated and alerts on its own, the
      target is untouched, and the response says ``correction_not_applied: true``. Nothing is refused: a reading is never lost.
    * A retry of a correction that already went through must not be refused because its target is by now superseded (by it).
    """
    if data.corrects_vital_id is None:
        return False
    replay = _is_replay(db, current_user, data, header)
    target = service.get_vital(data.corrects_vital_id)
    if target is None or target.patient_id != data.patient_id:
        if not replay:
            raise HTTPException(status_code=422, detail=CORRECTION_INVALID)
        return False
    if target.recorded_by_user_id != current_user.id:
        logger.warning("vital correction not applied: %s is not the recorder of %s", current_user.id, target.id)
        data.corrects_vital_id = None
        return True
    if not replay and _superseded_ids(db, [target.id]):
        raise HTTPException(status_code=422, detail=CORRECTION_INVALID)
    return False


def _superseded_ids(db: Session, ids: List[UUID]) -> set:
    """Which of these readings a later reading corrects."""
    if not ids:
        return set()
    return {i for (i,) in db.query(PatientVital.corrects_vital_id).filter(PatientVital.corrects_vital_id.in_(ids))}


@router.post("/", response_model=PatientVitalResponse,
             responses={200: {"description": "This `client_entry_id` was already saved: the stored reading, nothing new."},
                        409: {"description": "`client_entry_id_reused`: the id was used for a different reading."}})
def create_vital(
    vital_data: PatientVitalCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientVitalService = Depends(get_vital_service),
):
    """Record a reading. `client_entry_id` (or the `Idempotency-Key` header) makes a retry from the phone's offline queue return
    the stored reading (200) instead of a second one. A reading is final once saved (`PUT` / `DELETE` below answer 409): to
    correct one, record a NEW reading with `corrects_vital_id`. The new reading is rated on its own (and can raise its own
    alert); the earlier one stays on the record with `superseded: true`."""
    refuse_patient_write(current_user)
    if not can_access_vitals(current_user, vital_data.patient_id, db):
        raise HTTPException(status_code=403, detail="Access denied")
    if vital_data.recorded_by_user_id != current_user.id:
        raise HTTPException(status_code=403, detail="Access denied")  # a reading is only ever recorded in the caller's own name
    not_applied = _correction_target(db, current_user, vital_data, idempotency_key, service)
    entry_id = offline.resolve_entry_id(vital_data.client_entry_id, idempotency_key)
    vital_data.client_entry_id = entry_id
    now = datetime.utcnow()
    vital_data.client_created_at = offline.plausible_client_time(None, vital_data.client_created_at, now)
    vital_data.recorded_at = offline.clamp_recorded_at(vital_data.recorded_at, now)  # ordering and alert freshness: never the phone's say-so
    if entry_id is not None:
        existing = _find_by_entry(db, current_user, entry_id)
        if existing is not None:
            if not _same_reading(existing, vital_data):
                raise offline.id_reused()
            response.status_code = status.HTTP_200_OK
            return _created(db, existing, not_applied)
    try:
        vital = service.create_vital(vital_data)
    except IntegrityError:
        db.rollback()
        winner = _find_by_entry(db, current_user, entry_id) if entry_id is not None else None
        if winner is None:
            if vital_data.corrects_vital_id is not None and _superseded_ids(db, [vital_data.corrects_vital_id]):
                # Two corrections of the same reading raced: the unique index let one in. The loser is told what the check says.
                raise HTTPException(status_code=422, detail=CORRECTION_INVALID)
            raise
        response.status_code = status.HTTP_200_OK
        return _created(db, winner, not_applied)
    on_vital_recorded(vital.id)  # after the commit; never raises (care alerts, slice 1c)
    return _created(db, vital, not_applied, superseded=False)


def _created(db: Session, row: PatientVital, not_applied: bool, superseded: Optional[bool] = None) -> dict:
    """The create response: the stored reading plus ``correction_not_applied`` (this call only; never stored or listed)."""
    if superseded is None:
        superseded = bool(_superseded_ids(db, [row.id]))
    out = vital_response(row, patient_context(db, row.patient_id), superseded)
    out["correction_not_applied"] = not_applied
    return out


def _is_replay(db: Session, current_user: User, data: PatientVitalCreate, header: Optional[str]) -> bool:
    """A retry of a correction that already went through: its target is by now superseded (by it), which must not refuse it."""
    entry_id = offline.resolve_entry_id(data.client_entry_id, header)
    return entry_id is not None and _find_by_entry(db, current_user, entry_id) is not None


def _find_by_entry(db: Session, current_user: User, entry_id: UUID) -> Optional[PatientVital]:
    return (db.query(PatientVital).filter(PatientVital.recorded_by_user_id == current_user.id,
                                          PatientVital.client_entry_id == entry_id).first())

# --- List Vitals ---
@router.get("/{patient_id}", response_model=List[PatientVitalResponse])
def list_vitals(
    patient_id: UUID,
    start: Optional[datetime] = Query(None),
    end: Optional[datetime] = Query(None),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientVitalService = Depends(get_vital_service),
):
    if not can_access_vitals(current_user, patient_id, db):
        raise HTTPException(status_code=403, detail="Access denied")
    context = patient_context(db, patient_id)  # once per list, not per reading
    readings = service.get_vitals(patient_id, start, end)
    superseded = _superseded_ids(db, [v.id for v in readings])
    return [vital_response(v, context, v.id in superseded) for v in readings]

# --- Edit / delete a reading: refused. A saved reading is final; a correction is a NEW reading (`corrects_vital_id`). ---
def _refuse_change(vital_id: UUID, current_user: User, db: Session, service: PatientVitalService) -> None:
    """Authorization first, always: a patient gets 403, an unknown reading 404, a caregiver without access 403. Only a caregiver
    who may see this reading learns that it is final."""
    refuse_patient_write(current_user)
    vital = service.get_vital(vital_id)
    if not vital:
        raise HTTPException(status_code=404, detail="Vital not found")
    if not can_access_vitals(current_user, vital.patient_id, db):
        raise HTTPException(status_code=403, detail="Access denied")
    raise offline.entry_is_final()


@router.put("/{vital_id}", response_model=dict, responses={409: {"description": "`entry_is_final`."}})
def update_vital(vital_id: UUID, current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
                 service: PatientVitalService = Depends(get_vital_service)):
    _refuse_change(vital_id, current_user, db, service)


@router.delete("/{vital_id}", response_model=dict, responses={409: {"description": "`entry_is_final`."}})
def delete_vital(vital_id: UUID, current_user: User = Depends(get_current_user), db: Session = Depends(get_db),
                 service: PatientVitalService = Depends(get_vital_service)):
    _refuse_change(vital_id, current_user, db, service)

# --- Download Vitals as CSV ---
@router.get("/{patient_id}/download")
def download_vitals(
    patient_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientVitalService = Depends(get_vital_service),
):
    if not can_access_vitals(current_user, patient_id, db):
        raise HTTPException(status_code=403, detail="Access denied")
    csv_data = service.download_vitals_csv(patient_id)
    return Response(content=csv_data, media_type="text/csv", headers={"Content-Disposition": f"attachment; filename=vitals_{patient_id}.csv"})

# --- AI Insights ---
@router.get("/{patient_id}/insights", response_model=dict)
async def get_vitals_insights(
    patient_id: UUID,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientVitalService = Depends(get_vital_service),
    gemini: GeminiService = Depends(get_gemini_service),
):
    if not can_access_vitals(current_user, patient_id, db):
        raise HTTPException(status_code=403, detail="Access denied")
    all_readings = service.get_vitals(patient_id)
    superseded = service.superseded_ids(all_readings)
    vitals = [v for v in all_readings if v.id not in superseded]  # a corrected reading is not evidence for the insights
    vitals_data = [
        {
            "type": v.vital_type,
            "value": v.value,
            "unit": v.unit,
            "recorded_at": v.recorded_at.isoformat(),
            "notes": v.notes,
        }
        for v in vitals
    ]
    # Call Gemini for insights (async)
    insights = await gemini.analyze_vitals(vitals_data)
    return insights

# --- Caregiver access grants -----------------------------------------------------------------------------
# Ids: `patient_id` is the PATIENT's id (patients.id, `/auth/me` -> patient.id) and `caregiver_id` the caregiver's
# (caregivers.id), never the user ids. The patient is always the signed-in user's own profile: nobody grants,
# revokes or lists on behalf of someone else.

def _own_patient(db: Session, user: User) -> Optional[Patient]:
    return db.query(Patient).filter(Patient.user_id == user.id).first()


def _own_patient_or_403(db: Session, user: User, patient_id: UUID, what: str) -> Patient:
    if user.user_type != "patient":
        raise HTTPException(status_code=403, detail=f"Only the patient can {what} access.")
    patient = _own_patient(db, user)
    if patient is None or patient.id != patient_id:
        raise HTTPException(status_code=403, detail="You can only manage access to your own vitals.")
    return patient


@router.post("/access/grant", response_model=PatientCaregiverAccessResponse)
def grant_caregiver_access(
    grant_data: PatientCaregiverAccessGrant,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientCaregiverAccessService = Depends(get_access_service),
):
    _own_patient_or_403(db, current_user, grant_data.patient_id, "grant")
    caregiver = (
        db.query(Caregiver).join(User, User.id == Caregiver.user_id)
        .filter(Caregiver.id == grant_data.caregiver_id, User.is_active.is_(True)).first()
    )
    if caregiver is None:
        raise HTTPException(status_code=404, detail="Caregiver not found.")
    return service.grant_access(grant_data)


@router.post("/access/revoke", response_model=PatientCaregiverAccessResponse)
def revoke_caregiver_access(
    revoke_data: PatientCaregiverAccessRevoke,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientCaregiverAccessService = Depends(get_access_service),
):
    _own_patient_or_403(db, current_user, revoke_data.patient_id, "revoke")
    access = service.revoke_access(revoke_data)
    if not access:
        raise HTTPException(status_code=404, detail="Access not found or already revoked.")
    return access


@router.get("/access/list", response_model=List[PatientCaregiverAccessResponse])
def list_caregiver_access(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: PatientCaregiverAccessService = Depends(get_access_service),
):
    """A patient: the caregivers they have granted access (with `caregiver_name`). A caregiver: the patients who
    granted them access (with `patient_name`). Active grants only."""
    if current_user.user_type == "patient":
        patient = _own_patient(db, current_user)
        return service.list_access(patient.id) if patient else []
    if current_user.user_type == "caregiver":
        caregiver = db.query(Caregiver).filter(Caregiver.user_id == current_user.id).first()
        return service.list_granted_to(caregiver.id) if caregiver else []
    raise HTTPException(status_code=403, detail="Only patients and caregivers can list access.")
