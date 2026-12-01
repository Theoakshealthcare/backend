from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Response, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_caregiver, get_current_patient, get_db, require_permission
from app.db.models.patient import Patient
from app.schemas.fallguard import (
    FallGuardAssessmentCreate,
    FallGuardAssessmentResponse,
    FallGuardCarerAlertRequest,
    FallGuardConsentRecord,
    FallGuardDraftSave,
    FallGuardOverrideRequest,
    FallGuardQuestionResponse,
    FallGuardRedFlagEventCreate,
)
from app.services import fallguard_audit, fallguard_drafts, fallguard_override, fallguard_pdf, fallguard_red_flags
from app.services.fallguard_carer_alert import CarerAlertService, alert_view
from app.services.fallguard_errors import parse_idempotency_key
from app.services.fallguard_consent import ConsentError, FallGuardConsentService, consent_view
from app.services.fallguard import (
    FallGuardService,
    FallGuardSubmissionError,
    assessment_view,
    config_view,
    questions_view,
)

router = APIRouter()

# FallGuard v2.0: the questionnaire is versioned data released with the code (handover PDF SR-14: no hot edits), so the admin
# question editor is retired. The routes stay (same permission) so an old admin client gets an explicit answer, not a 404.
_RETIRED = {"code": "fallguard_questionnaire_is_versioned",
            "message": "The FallGuard questionnaire is versioned and changes only with a release."}


def get_fallguard_service(db: Session = Depends(get_db)) -> FallGuardService:
    return FallGuardService(db)


def _http(exc: FallGuardSubmissionError) -> HTTPException:
    """One refusal shape for every FallGuard route: ``detail = {code, message[, question_id][, fields]}``."""
    detail: Dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.question_id is not None:
        detail["question_id"] = str(exc.question_id)
    if exc.fields:
        detail["fields"] = exc.fields
    headers = {"Retry-After": str(exc.fields["retry_after_seconds"])} if "retry_after_seconds" in exc.fields else None
    return HTTPException(status_code=exc.http_status, detail=detail, headers=headers)


# Patient: the questionnaire (list form, the older shape plus additive fields)
@router.get("/questions", response_model=List[FallGuardQuestionResponse])
def get_questions(current_user=Depends(get_current_patient)):
    return questions_view()


# Patient: everything the app needs to render the flow (versions, items, red-flag items, fixed messages, emergency number)
@router.get("/config")
def get_config(lang: str = Query("en", description="Only English exists today; every string falls back to English."),
               current_user=Depends(get_current_patient)) -> Dict[str, Any]:
    return config_view()


# Patient: the consent text (screen S4) and where the patient stands on each of the three consents
def _own_patient(service_db: Session, current_user) -> Patient:
    db_patient = service_db.query(Patient).filter(Patient.user_id == current_user.id).first()
    if not db_patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    return db_patient


@router.get("/consents")
def get_consents(current_user=Depends(get_current_patient), db: Session = Depends(get_db)) -> Dict[str, Any]:
    return consent_view(db, _own_patient(db, current_user).id)


_CONSENT_ERRORS = {
    409: {"description": "detail.code fallguard_consent_text_outdated: the text changed; fetch GET /consents and ask again"},
    422: {"description": "detail.code fallguard_invalid_consent, fallguard_invalid_role or fallguard_proxy_confirmation_required"},
}


# Patient: record or withdraw consents (PDF POST /consents). A withdrawal is allowed at any time and is never refused.
@router.post("/consents", responses=_CONSENT_ERRORS)
def post_consents(data: FallGuardConsentRecord, current_user=Depends(get_current_patient),
                  db: Session = Depends(get_db)) -> Dict[str, Any]:
    patient = _own_patient(db, current_user)
    try:
        FallGuardConsentService(db).record(
            patient_id=patient.id, decisions=[d.model_dump() for d in data.decisions], text_version=data.text_version,
            given_by_role=data.given_by_role, proxy_attested=data.proxy_attested, user_id=current_user.id)
        db.commit()
    except ConsentError as exc:
        db.rollback()
        detail: Dict[str, Any] = {"code": exc.code, "message": exc.message}
        if exc.fields:
            detail["fields"] = exc.fields
        raise HTTPException(status_code=exc.http_status, detail=detail)
    return consent_view(db, patient.id)


# Patient: submit assessment
_SUBMIT_ERRORS = {
    403: {"description": "detail.code fallguard_consent_required (fields.consent_type SERVICE, fields.reason missing, withdrawn "
                         "or outdated): show the consent screen (S4), then submit again"},
    422: {"description": "detail = {code, message[, question_id][, fields]}; code is one of fallguard_no_answers, "
                         "fallguard_duplicate_question, fallguard_unknown_question, fallguard_invalid_option, "
                         "fallguard_missing_required, fallguard_date_of_birth_required, fallguard_invalid_date_of_birth, "
                         "fallguard_invalid_assessment_date, fallguard_invalid_payload"},
    429: {"description": "detail.code fallguard_rate_limited (10 submissions per hour per patient)"},
    503: {"description": "detail.code SCORING_UNAVAILABLE: no tier was stored or returned; show the safety screen"},
}


@router.post("/submit", response_model=FallGuardAssessmentResponse, responses=_SUBMIT_ERRORS)
async def submit_assessment(
    data: FallGuardAssessmentCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    current_user=Depends(get_current_patient),
    service: FallGuardService = Depends(get_fallguard_service),
):
    """Score and store an assessment. `Idempotency-Key` (8 to 128 characters) makes a retry return the first result (200, header
    `Idempotent-Replay: true`) instead of storing a second one; the same key with different answers is 409 `idempotency_key_reused`."""
    db_patient = service.db.query(Patient).filter(Patient.user_id == current_user.id).first()
    if not db_patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    # The server scores; any ``score`` the client sends is ignored, and no tier is stored if scoring fails (SR-3, SR-5).
    try:
        key = parse_idempotency_key(idempotency_key)
        assessment = await service.submit_assessment(db_patient.id, data, db_patient.date_of_birth, key)
    except FallGuardSubmissionError as exc:
        raise _http(exc)
    if service.replayed:
        response.headers["Idempotent-Replay"] = "true"
    return assessment_view(assessment)


# Patient: one stored result by id (their own only; another patient's id is 404, never 403)
@router.get("/assessments/{assessment_id}/result", response_model=FallGuardAssessmentResponse,
            responses={404: {"description": "detail.code fallguard_assessment_not_found: no assessment of yours has this id"}})
def get_assessment_result(
    assessment_id: UUID,
    current_user=Depends(get_current_patient),
    service: FallGuardService = Depends(get_fallguard_service),
):
    db_patient = service.db.query(Patient).filter(Patient.user_id == current_user.id).first()
    if not db_patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    assessment = service.get_patient_assessment(db_patient.id, assessment_id)
    if assessment is None:
        raise HTTPException(status_code=404, detail={
            "code": "fallguard_assessment_not_found", "message": "That assessment was not found."})
    return assessment_view(assessment)


# Patient: the result summary as a PDF (their own only). Generated now and never stored; every download is audited.
@router.get("/assessments/{assessment_id}/pdf", responses={
    200: {"content": {"application/pdf": {}}, "description": "The PDF itself (Content-Disposition: attachment)."},
    404: {"description": "detail.code fallguard_assessment_not_found (not yours, or no such id) or fallguard_no_summary (a check from "
                         "before FallGuard 2.0 has no summary)"}})
def get_assessment_pdf(
    assessment_id: UUID,
    current_user=Depends(get_current_patient),
    service: FallGuardService = Depends(get_fallguard_service),
):
    db_patient = service.db.query(Patient).filter(Patient.user_id == current_user.id).first()
    if not db_patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    assessment = service.get_patient_assessment(db_patient.id, assessment_id)
    if assessment is None:
        raise HTTPException(status_code=404, detail={
            "code": "fallguard_assessment_not_found", "message": "That assessment was not found."})
    stored = assessment.result_json
    try:
        blocks = fallguard_pdf.build_document(
            name=db_patient.full_name or "", created_at=assessment.created_at, answers=assessment.answers_json or {},
            result=(stored or {}).get("scoring"),
            recommendations=fallguard_override.shown_recommendations(assessment, stored) or {},
            questionnaire_version=assessment.questionnaire_version, algorithm_version=assessment.algorithm_version,
            content_version=assessment.content_version,
            override=fallguard_override.overridden_view(fallguard_override.effective_override(assessment)))
    except fallguard_pdf.NothingToPrint:
        raise HTTPException(status_code=404, detail={
            "code": "fallguard_no_summary", "message": "This check has no summary to download."})
    pdf = fallguard_pdf.render(blocks)
    fallguard_audit.record(service.db, action=fallguard_audit.EXPORT_PDF, object_type="assessment", object_id=assessment.id,
                           actor_id=current_user.id, actor_role="CLIENT", subject_id=db_patient.id)
    service.db.commit()
    filename = fallguard_pdf.file_name(assessment.created_at)
    return Response(content=pdf, media_type="application/pdf", headers={
        "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})


_EVENT_ERRORS = {
    409: {"description": "detail.code idempotency_key_reused: the client_event_id was used for a different event"},
    422: {"description": "detail.code INVALID_RED_FLAG, INVALID_ANSWER, fallguard_invalid_action, fallguard_red_flag_event_empty "
                         "or fallguard_invalid_idempotency_key"},
}


# Patient: record that the red-flag outcome was shown (PDF POST /red-flag-events). Safe to retry; the offline queue sends these late.
@router.post("/red-flag-events", status_code=status.HTTP_201_CREATED, responses=_EVENT_ERRORS)
def post_red_flag_event(
    body: FallGuardRedFlagEventCreate,
    response: Response,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    current_user=Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """201 for a new event, 200 with `replayed: true` for a retry of one already stored. Urgent and prompt-attention are worked out
    by the server from `triggered` (and `c5`); the phone's own evaluation decides what the person sees."""
    patient = _own_patient(db, current_user)
    try:
        header_key = parse_idempotency_key(idempotency_key)
        event_id = body.client_event_id
        if event_id is None and header_key is not None:
            try:
                event_id = UUID(header_key)
            except ValueError:
                raise FallGuardSubmissionError(
                    "fallguard_invalid_idempotency_key", "For a red-flag event the Idempotency-Key must be a UUID.",
                    fields={"Idempotency-Key": "invalid"})
        row, created = fallguard_red_flags.record_event(
            db, patient.id, triggered=body.triggered, c5=body.c5, action=body.action, occurred_at=body.occurred_at,
            client_event_id=event_id, on_demand=body.on_demand)
    except FallGuardSubmissionError as exc:
        raise _http(exc)
    if not created:
        response.status_code = status.HTTP_200_OK
    return fallguard_red_flags.event_view(row, replayed=not created)


_ALERT_ERRORS = {
    403: {"description": "detail.code fallguard_consent_required with fields.consent_type SHARING (reason missing, withdrawn or "
                         "outdated): show the sharing consent, then send again"},
    404: {"description": "detail.code fallguard_red_flag_event_not_found"},
    409: {"description": "detail.code fallguard_no_carer_booking: no carer on a current booking or one starting within 48 hours"},
    422: {"description": "detail.code fallguard_invalid_idempotency_key"},
    429: {"description": "detail.code fallguard_alert_rate_limited (fields.retry_after_seconds, Retry-After header): one alert "
                         "per 5 minutes"},
    502: {"description": "detail.code fallguard_alert_not_delivered: carers were found but no device accepted the message; "
                         "tell the person to call their carer or the emergency number"},
}


# Patient: 'Alert my carer' (needs an active SHARING consent; only the carers on the current or next booking are told)
@router.post("/alert-carer", responses=_ALERT_ERRORS)
def alert_carer(
    response: Response,
    body: Optional[FallGuardCarerAlertRequest] = None,
    idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
    current_user=Depends(get_current_patient),
    db: Session = Depends(get_db),
) -> Dict[str, Any]:
    """Sends one generic push ("Please check on <first name> now.") to the carer(s) on the patient's current booking, else the next
    one. `Idempotency-Key` makes a retry return the first alert (`replayed: true`) without sending again."""
    patient = _own_patient(db, current_user)
    try:
        key = parse_idempotency_key(idempotency_key)
        row, replayed = CarerAlertService(db).alert(
            patient, idempotency_key=key, red_flag_event_id=body.red_flag_event_id if body else None)
    except FallGuardSubmissionError as exc:
        raise _http(exc)
    return alert_view(row, replayed)


_DRAFT_ERRORS = {
    403: {"description": "detail.code fallguard_consent_required (SERVICE): a draft holds health answers, so saving needs consent"},
    422: {"description": "detail.code fallguard_invalid_draft"},
}


# Patient: the in-progress assessment, saved after every answer so it follows the person to another phone
@router.get("/draft", responses={404: {"description": "detail.code fallguard_no_draft: nothing saved, or it expired"}})
def get_draft(current_user=Depends(get_current_patient), db: Session = Depends(get_db)) -> Dict[str, Any]:
    draft = fallguard_drafts.get_draft(db, _own_patient(db, current_user).id)
    if draft is None:
        raise HTTPException(status_code=404, detail={"code": "fallguard_no_draft", "message": "There is no saved assessment."})
    return draft


@router.put("/draft", responses=_DRAFT_ERRORS)
def put_draft(body: FallGuardDraftSave, current_user=Depends(get_current_patient),
              db: Session = Depends(get_db)) -> Dict[str, Any]:
    """Create or replace the draft (needs the SERVICE consent). It expires 30 days after the last save and is deleted when an
    assessment is submitted."""
    patient = _own_patient(db, current_user)
    try:
        return fallguard_drafts.save_draft(
            db, patient.id, questionnaire_version=body.questionnaire_version, date_of_birth=body.date_of_birth,
            answers=[{"question_id": a.question_id, "answer": a.answer} for a in body.answers], step=body.step,
            trail=body.trail)
    except FallGuardSubmissionError as exc:
        raise _http(exc)


@router.delete("/draft", status_code=status.HTTP_204_NO_CONTENT)
def delete_draft(current_user=Depends(get_current_patient), db: Session = Depends(get_db)) -> Response:
    """Discard the draft. Always 204, whether or not there was one (and never needs a consent)."""
    fallguard_drafts.discard_draft(db, _own_patient(db, current_user).id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# Patient: assessment history, newest first
@router.get("/history", response_model=List[FallGuardAssessmentResponse])
def get_history(
    current_user=Depends(get_current_patient),
    service: FallGuardService = Depends(get_fallguard_service),
):
    db_patient = service.db.query(Patient).filter(Patient.user_id == current_user.id).first()
    if not db_patient:
        raise HTTPException(status_code=404, detail="Patient not found")
    return [assessment_view(a) for a in service.get_assessment_history(db_patient.id)]


_CLINICIAN_ERRORS = {
    403: {"description": "detail.code fallguard_clinician_not_eligible (fields.reason: not_approved, not_a_clinician, licence_not_verified, "
                         "not_trained) or fallguard_consent_required (fields.consent_type SHARING: the client has not agreed to share)"},
    404: {"description": "detail.code fallguard_patient_not_available (no such client, or no visit booked with you within 48 hours: "
                         "the same answer for both) or fallguard_no_assessment"},
}


# Clinician: may I review results? (the carer app decides whether to show the screen)
@router.get("/clinician/me")
def clinician_me(current_user=Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Dict[str, Any]:
    state = fallguard_override.clinician_state(db, current_user)
    state["message"] = None if state["eligible"] else fallguard_override.NOT_ELIGIBLE_MESSAGES[state["reason"]]
    return state


# Clinician: a client's newest result, with its reviews so far (needs a visit with the client and their SHARING consent). Audited.
@router.get("/clinician/patients/{patient_id}/latest", responses=_CLINICIAN_ERRORS)
def clinician_latest_result(patient_id: UUID, current_user=Depends(get_current_caregiver),
                            db: Session = Depends(get_db)) -> Dict[str, Any]:
    try:
        return fallguard_override.latest_for_clinician(db, current_user, patient_id)
    except FallGuardSubmissionError as exc:
        raise _http(exc)


_OVERRIDE_ERRORS = {
    **_CLINICIAN_ERRORS,
    409: {"description": "detail.code fallguard_not_latest (only the client's newest result can be reviewed) or idempotency_key_reused"},
    422: {"description": "detail.code fallguard_invalid_tier, fallguard_invalid_reason, fallguard_note_required, fallguard_note_too_long, "
                         "fallguard_override_below_gate (fields.lowest_allowed_tier), fallguard_override_no_change or "
                         "fallguard_not_overridable"},
    429: {"description": "detail.code fallguard_override_rate_limited"},
}


# Clinician: review a result's tier (raise it, or lower it to no lower than the safety check's floor). A second review supersedes the first.
@router.post("/assessments/{assessment_id}/override", responses=_OVERRIDE_ERRORS)
def override_assessment(assessment_id: UUID, body: FallGuardOverrideRequest, response: Response,
                        idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key"),
                        current_user=Depends(get_current_caregiver), db: Session = Depends(get_db)) -> Dict[str, Any]:
    """201 for a new review, 200 with `replayed: true` when the same clinician's identical review already stands. The patient is told
    ("Reviewed by your clinician") by push and in their feed; the note is never shown to them. An `Idempotency-Key` (8 to 128
    characters) makes a retry return the first answer even if another clinician reviewed in between."""
    try:
        key = parse_idempotency_key(idempotency_key)
        row, replayed, assessment = fallguard_override.apply_override(
            db, current_user, assessment_id, new_tier=body.new_tier, reason_code=body.reason_code, note=body.note,
            idempotency_key=key)
    except FallGuardSubmissionError as exc:
        raise _http(exc)
    response.status_code = status.HTTP_200_OK if replayed else status.HTTP_201_CREATED
    return fallguard_override.override_response(row, replayed, assessment, db)


# Admin: every review of a result with its clinician and note (admins and clinicians see the note, the patient never does). Audited.
@router.get("/admin/assessments/{assessment_id}/overrides",
            responses={404: {"description": "detail.code fallguard_assessment_not_found"}})
def admin_assessment_overrides(assessment_id: UUID, current_user=Depends(require_permission("clinical.read")),
                               db: Session = Depends(get_db)) -> Dict[str, Any]:
    try:
        return fallguard_override.admin_history(db, current_user.id, assessment_id)
    except FallGuardSubmissionError as exc:
        raise _http(exc)


# Admin: the questionnaire is read-only (see _RETIRED)
@router.get("/admin/questions", response_model=List[FallGuardQuestionResponse])
def admin_get_questions(current_user=Depends(require_permission("fallguard.write"))):
    return questions_view()


@router.post("/admin/question", status_code=status.HTTP_410_GONE)
def admin_create_question(current_user=Depends(require_permission("fallguard.write"))):
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_RETIRED)


@router.put("/admin/question/{question_id}", status_code=status.HTTP_410_GONE)
def admin_update_question(question_id: str, current_user=Depends(require_permission("fallguard.write"))):
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_RETIRED)


@router.delete("/admin/question/{question_id}", status_code=status.HTTP_410_GONE)
def admin_delete_question(question_id: str, current_user=Depends(require_permission("fallguard.write"))):
    raise HTTPException(status_code=status.HTTP_410_GONE, detail=_RETIRED)
