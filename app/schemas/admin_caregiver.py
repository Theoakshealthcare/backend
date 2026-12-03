from datetime import date, datetime
from typing import Any, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.caregiver import CaregiverProfile

ServiceType = Literal["nurse", "doctor", "physiotherapist", "caregiver", "nutritionist"]


def _non_blank(value: Optional[str]) -> Optional[str]:
    if value is not None:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class DocumentDecision(_Strict):
    decision: Literal["verified", "rejected"]
    reason: Optional[str] = Field(default=None, max_length=2000)
    expires_on: Optional[date] = None

    _reason = field_validator("reason")(_non_blank)

    def model_post_init(self, __context) -> None:
        if self.decision == "rejected" and not self.reason:
            raise ValueError("reason is required when rejecting a document")


class IdentityDecision(_Strict):
    decision: Literal["verified", "failed"]
    notes: str = Field(max_length=4000)
    # The identity status the admin was looking at (``identity.status``). If the case has moved since, the answer is a 409 instead of
    # a verdict on something the admin never saw. Optional: omitting it keeps the old behaviour.
    expected_status: Optional[Literal["pending", "in_progress", "needs_review", "verified", "failed"]] = None

    _notes = field_validator("notes")(_non_blank)


class IdentityReset(_Strict):
    notes: str = Field(max_length=4000)

    _notes = field_validator("notes")(_non_blank)


class BackgroundCheckDecision(_Strict):
    decision: Literal["cleared", "failed"]
    notes: str = Field(max_length=4000)
    provider_reference: Optional[str] = Field(default=None, max_length=200)
    document_id: Optional[UUID] = None

    _notes = field_validator("notes")(_non_blank)


class SkillIn(_Strict):
    service_type: ServiceType
    sub_specialty: Optional[str] = Field(default=None, max_length=100)

    _sub = field_validator("sub_specialty")(_non_blank)


class SkillsIn(_Strict):
    skills: List[SkillIn] = Field(max_length=50)


class ReasonIn(_Strict):
    reason: str = Field(max_length=2000)

    _reason = field_validator("reason")(_non_blank)


class RequestChangesIn(_Strict):
    items: List[str] = Field(min_length=1, max_length=50)
    note: str = Field(max_length=2000)

    _note = field_validator("note")(_non_blank)


# --- responses (GET /admin/caregivers, GET /admin/caregivers/{id}) -------------------------------
# These describe the shapes the console already receives; they add no fields and drop none.


class ApplicationListItem(BaseModel):
    id: UUID
    full_name: str
    state: Optional[str] = None
    specialization: Optional[str] = None
    years_of_experience: Optional[int] = None
    submitted_at: Optional[datetime] = None
    age_in_days: Optional[int] = None
    document_count: int
    identity_verification_status: str
    background_check_status: str
    profile_status: str
    requested_skills: List[ServiceType] = []  # "I apply as"; a request only
    skills: List[ServiceType] = []  # the roles an admin has granted


class ApplicationList(BaseModel):
    items: List[ApplicationListItem]
    total: int
    limit: int
    offset: int
    # Identity badges for the tab (``profile_status``) the list is on; they ignore the ``identity`` filter (K5, design 12.3)
    needs_review_count: int
    stuck_count: int


class ConsentsOut(BaseModel):
    terms_accepted: bool
    privacy_policy_accepted: bool
    background_check_consent: bool
    consent_date: Optional[datetime] = None


class ApplicationDocument(BaseModel):
    id: UUID
    document_type: str
    document_name: str
    mime_type: Optional[str] = None
    file_size: Optional[int] = None
    verification_status: str
    rejection_reason: Optional[str] = None
    expires_on: Optional[date] = None
    service_type: Optional[ServiceType] = None  # the role a licence is for; null = unspecified (counts for every role)
    issuing_body: Optional[str] = None
    reference_number: Optional[str] = None
    uploaded_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None
    reviewed_by: Optional[UUID] = None
    download_url: str


class IdentityAttemptOut(BaseModel):
    """One verification attempt. Scores, yes/no results and reason codes only: no ID number, image or provider payload exists here."""
    id: UUID
    attempt_no: int
    status: str
    created_at: datetime
    started_at: Optional[datetime] = None
    completed_at: Optional[datetime] = None
    id_type: Optional[str] = None
    face_confidence: Optional[float] = None
    liveness_confidence: Optional[float] = None
    face_threshold: Optional[int] = None
    name_match: Optional[bool] = None
    dob_match: Optional[bool] = None
    reason_codes: List[str]
    provider_reference: Optional[str] = None
    decided_via: Optional[str] = None


class IdentityOut(BaseModel):
    status: str
    review_reason: Optional[str] = None
    attempts_used: int
    attempts_max: int
    can_reset: bool
    attempts: List[IdentityAttemptOut]
    duplicate_of_caregiver_id: Optional[UUID] = None


class BackgroundCheckOut(BaseModel):
    status: str
    evidence: Optional[Any] = None
    decided_by: Optional[UUID] = None
    decided_at: Optional[datetime] = None


class DecisionOut(BaseModel):
    approved_by: Optional[UUID] = None
    approved_at: Optional[datetime] = None
    suspended_at: Optional[datetime] = None
    suspension_reason: Optional[str] = None
    rejection_reason: Optional[str] = None
    changes_requested: Optional[Any] = None


class SkillOut(BaseModel):
    service_type: str
    sub_specialty: Optional[str] = None


class AuditEntry(BaseModel):
    id: UUID
    action: str = Field(description="The raw key, e.g. 'caregiver.view'. Show action_label.")
    action_label: str = Field(description="What the admin did, in words, e.g. 'Viewed the application'.")
    admin_user_id: UUID
    admin_name: Optional[str] = Field(None, description="The admin's full name (null only if the admin row is gone).")
    entity_type: str
    entity_id: Optional[str] = None
    reason: Optional[str] = None
    created_at: datetime


class LicenceChecklistItem(BaseModel):
    service_type: ServiceType
    label: str = Field(description="The role, e.g. 'Physiotherapist'")
    granted: bool = Field(description="An admin has confirmed the skill (a request alone grants nothing)")
    licence_required: bool
    licence_label: str = Field(description="The document asked for; generic wording, the owner edits it per role")
    status: Literal["verified", "pending", "rejected", "missing", "not_required"]
    document_ids: List[UUID]


class SpecialtyCount(BaseModel):
    service_type: ServiceType
    label: str
    approved: int = Field(description="Approved providers with this skill")
    available_now: int = Field(description="Of those, switched available with a position fresh enough to be matched")
    applications: int = Field(description="Applications under review that ask to apply as this role")


class SpecialtiesOut(BaseModel):
    specialties: List[SpecialtyCount]


class ProviderRoleOut(BaseModel):
    service_type: ServiceType
    label: str
    licence_required: bool
    licence_label: str


class ProviderRoleWrite(_Strict):
    licence_required: bool
    licence_label: str = Field(min_length=1, max_length=80)
    reason: Optional[str] = Field(default=None, max_length=2000)

    _label = field_validator("licence_label")(_non_blank)
    _reason = field_validator("reason")(_non_blank)


class FallGuardTrainingOut(BaseModel):
    """The FallGuard training flag and whether this person can review a client's result today (flag, approved clinical role with a
    verified licence). ``blocked_by`` is the first thing missing: not_approved, not_a_clinician, licence_not_verified or not_trained."""
    trained: bool
    trained_at: Optional[datetime] = None
    trained_by: Optional[UUID] = None
    can_review_results: bool
    clinical_roles: List[str] = []
    blocked_by: Optional[str] = None
    blocked_message: Optional[str] = None


class FallGuardTrainingIn(_Strict):
    trained: bool
    reason: Optional[str] = Field(default=None, max_length=2000)


class ApplicationDetail(BaseModel):
    profile: CaregiverProfile
    consents: ConsentsOut
    documents: List[ApplicationDocument]
    identity: IdentityOut
    background_check: BackgroundCheckOut
    decision: DecisionOut
    skills: List[SkillOut]
    # The roles the caregiver asked for in setup ("I apply as"), [] if none. A request only: nothing here is a skill.
    requested_skills: List[ServiceType] = []
    # Per requested or granted role: is a licence needed, what it is called and where it stands.
    licence_checklist: List[LicenceChecklistItem] = []
    fallguard: Optional[FallGuardTrainingOut] = None
    audit_history: List[AuditEntry]
