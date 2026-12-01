import uuid
from datetime import date, datetime
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field, StrictInt


class FallGuardOption(BaseModel):
    """One choice. ``text`` is the choice's label (the older field); ``code`` is what v2.0 expects back as the answer.
    ``score`` is the points the choice is worth (null where a code carries no points, e.g. C2)."""
    text: str
    score: Optional[int] = None
    code: Optional[Any] = None


class FallGuardQuestionResponse(BaseModel):
    """One questionnaire item, v2.0. ``id``, ``question``, ``options``, ``order`` and ``is_active`` are the older fields
    (``id`` is now an item id such as ``"A1"``, not a UUID); the rest is additive."""
    id: str
    question: Optional[str] = None
    options: List[FallGuardOption]
    order: int
    is_active: bool = True
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    part: Optional[str] = None
    type: Optional[str] = None
    required: Optional[bool] = None
    allows_unknown: Optional[bool] = None
    show_if: Optional[Dict[str, Any]] = None
    icon: Optional[str] = None
    explain: Optional[str] = None
    exclusive_codes: Optional[List[str]] = None
    scoring: Optional[Dict[str, Any]] = None
    fields: Optional[Dict[str, Any]] = None
    wording_status: Optional[str] = None


class FallGuardAnswerResponse(BaseModel):
    """An answer as stored. ``score`` is the Part B points of that item (null for Part A and C items)."""
    question_id: str
    answer: str
    score: Optional[int] = None
    id: Optional[uuid.UUID] = None  # only on a v1 (24-question) answer

    class Config:
        from_attributes = True


class FallGuardAnswerInput(BaseModel):
    """One answer as the app sends it: ``question_id`` is the item id (``"A1"``, ``"B8"``, ``"R2"``) and ``answer`` is the
    choice's code: an integer for most items, a list of codes for B8, B14 and B17, ``"UNKNOWN"`` for a Part B item the person
    cannot or will not answer, ``true`` or ``false`` for a red-flag item R1 to R7, a list of text for C7.

    ``score`` is accepted so the clients already shipped keep working, but it is IGNORED: the server scores the answers itself.
    """
    question_id: str
    answer: Any
    score: Optional[int] = Field(
        default=None, description="Ignored. Accepted for older clients; the server scores from the stored questionnaire.")


class FallGuardAssessmentCreate(BaseModel):
    date_of_birth: Optional[date] = Field(
        default=None, description="Used for the age. Left out: the date of birth on the patient's profile is used.")
    answers: List[FallGuardAnswerInput]


class FallGuardAssessmentResponse(BaseModel):
    id: uuid.UUID
    patient_id: uuid.UUID
    total_score: Optional[int] = None
    ai_summary: Optional[str] = None
    ai_recommendations: Optional[List[str]] = None
    created_at: datetime
    answers: List[FallGuardAnswerResponse]
    # v2.0, additive. Null on a v1 (24-question) assessment.
    questionnaire_version: Optional[str] = None
    algorithm_version: Optional[str] = None
    content_version: Optional[str] = None
    result: Optional[Dict[str, Any]] = None
    recommendations: Optional[Dict[str, List[Dict[str, Any]]]] = None
    ai_review_status: Optional[str] = None

    class Config:
        from_attributes = True


class FallGuardConsentDecision(BaseModel):
    consent_type: str = Field(description="SERVICE, SHARING or RESEARCH_TRAINING")
    granted: bool = Field(description="true to agree, false to decline or withdraw")


class FallGuardConsentRecord(BaseModel):
    """POST /fallguard/consents. One body can carry several decisions (screen S4 sends all three); they are recorded together."""
    decisions: List[FallGuardConsentDecision]
    text_version: Optional[str] = Field(
        default=None, description="The text_version the person saw. Required when any decision is a grant; must be the current one.")
    given_by_role: str = Field(default="CLIENT", description="Who is answering: CLIENT (me), FAMILY, CARER or NURSE")
    proxy_attested: bool = Field(
        default=False, description="true when the person ticked the proxy line; required unless given_by_role is CLIENT")


class FallGuardRedFlagEventCreate(BaseModel):
    """POST /fallguard/red-flag-events. Item ids only: no answer text, no free text, no date of birth."""
    triggered: List[str] = Field(
        default_factory=list, description="The red-flag items answered yes, from R1 to R7. Empty only for the 'I need help now' button.")
    c5: Optional[StrictInt] = Field(
        default=None, description="The answer to C5 (blood thinners: 0 no, 1 yes, 9 not sure), only so the server can work out "
                                  "whether R1 alone is Urgent. It is not stored.")
    action: Optional[str] = Field(default=None, description="What the person did: CALL_TAPPED, CARER_ALERTED or DISMISSED.")
    occurred_at: Optional[datetime] = Field(
        default=None, description="When the screen was shown, by the phone's clock (an offline event is sent later). Believed only "
                                  "when plausible; otherwise the server's time is used.")
    on_demand: bool = Field(default=False, description="true when the person opened the Urgent screen with 'I need help now'.")
    client_event_id: Optional[uuid.UUID] = Field(
        default=None, description="Minted once on the phone; a retry with the same id returns the stored event. "
                                  "The Idempotency-Key header (a UUID) is accepted as a synonym; the body wins.")


class FallGuardCarerAlertRequest(BaseModel):
    red_flag_event_id: Optional[uuid.UUID] = Field(
        default=None, description="The id of the red-flag event this alert belongs to, when there is one (audit link only).")


class FallGuardDraftSave(BaseModel):
    """PUT /fallguard/draft: the whole draft; each save replaces the last."""
    questionnaire_version: str = Field(description="The questionnaire_version from /config the answers were given under.")
    date_of_birth: Optional[date] = None
    answers: List[FallGuardAnswerInput] = Field(
        default_factory=list, description="Every answer so far, red-flag items R1 to R7 included (true or false).")
    step: Optional[str] = Field(default=None, description="Where the person is, as the app names it: a screen (dob, redflags, review) or item:<id> such as item:A3. Up to 24 characters of A-Z a-z 0-9 _ . : -.")
    trail: List[str] = Field(default_factory=list, description="The steps already passed, in order, so Back works.")


class FallGuardOverrideRequest(BaseModel):
    """POST /fallguard/assessments/{id}/override. Fields are optional here on purpose: a missing or wrong one is answered by the
    service with a stable ``detail.code`` (fallguard_invalid_tier, fallguard_invalid_reason, fallguard_note_required, ...)."""
    new_tier: Optional[str] = Field(default=None, description="LOW, INTERMEDIATE or HIGH; not below the safety check's floor")
    reason_code: Optional[str] = Field(default=None, description="One of the seven codes in GET /fallguard/clinician/patients/{id}/latest")
    note: Optional[str] = Field(default=None, description="Required, at most 500 characters. Shown to clinicians and admins, never to the patient")
