from datetime import datetime, date
from typing import Optional, List, Literal
from pydantic import BaseModel, EmailStr, Field, field_validator, validator
import uuid
from uuid import UUID



# Caregiver Profile Schemas
class CaregiverProfileStep1(BaseModel):
    date_of_birth: date
    gender: Literal["male", "female", "other"]
    state: str
    address: str
    emergency_contact_phone: str


ApplyingAsRole = Literal["nurse", "doctor", "physiotherapist", "caregiver", "nutritionist"]


class CaregiverProfileStep2(BaseModel):
    specialization: str
    years_of_experience: int
    preferred_work_hours: str
    service_areas: List[str]
    # "I apply as": the role(s) the caregiver requests. A request only: it grants no skill (an admin confirms skills).
    # OPTIONAL, so a build that does not send it still saves step 2 exactly as before (the caregiver app requires it in its
    # UI; the server does not). Omitted or null leaves the stored value as it is (null for a first save). When given: 1-5
    # values from the skills' five-value list, no duplicates; an empty list, an unknown value or a duplicate is a 422.
    applying_as: Optional[List[ApplyingAsRole]] = Field(default=None, min_length=1, max_length=5)

    @field_validator("applying_as")
    @classmethod
    def _applying_as_not_duplicated(cls, v):
        if v is not None and len(set(v)) != len(v):
            raise ValueError("applying_as must not contain duplicates")
        return v


class CaregiverConsentData(BaseModel):
    terms_accepted: bool
    privacy_policy_accepted: bool
    background_check_consent: bool


# Document Upload Schemas
class DocumentUploadResponse(BaseModel):
    id: uuid.UUID
    document_type: str
    document_name: str
    file_path: str
    verification_status: str
    uploaded_at: datetime
    service_type: Optional[ApplyingAsRole] = None  # the role a licence is for; null = unspecified
    issuing_body: Optional[str] = None
    reference_number: Optional[str] = None

    class Config:
        from_attributes = True


# Identity Verification Schemas
class IdentityVerificationRequest(BaseModel):
    document_type: Literal["passport", "driving_licence", "national_identity_card"]


class IdentityVerificationResponse(BaseModel):
    applicant_id: str
    sdk_token: str
    check_id: Optional[str] = None


class FaceVerificationRequest(BaseModel):
    applicant_id: str


# Complete Caregiver Profile Response
class CaregiverProfile(BaseModel):
    id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    phone_number: Optional[str] = None
    date_of_birth: Optional[date] = None
    gender: Optional[str] = None
    state: Optional[str] = None
    address: Optional[str] = None
    emergency_contact_phone: Optional[str] = None
    specialization: Optional[str] = None
    years_of_experience: Optional[int] = None
    preferred_work_hours: Optional[str] = None
    service_areas: Optional[List[str]] = None
    applying_as: Optional[List[str]] = None  # the roles the caregiver requested; null on rows from before the field
    profile_completion_step: int
    identity_verification_status: str
    background_check_status: str
    profile_status: str
    terms_accepted: bool
    privacy_policy_accepted: bool
    background_check_consent: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        from_attributes = True


class VerificationStatusOut(BaseModel):
    profile_completion_step: Optional[int] = None
    identity_verification_status: Optional[str] = None
    background_check_status: Optional[str] = None
    profile_status: Optional[str] = None
    rejection_reason: Optional[str] = None
    # {"items": [...], "note": "..."} while changes are requested, else null
    changes_requested: Optional[dict] = None


class RoleOption(BaseModel):
    value: ApplyingAsRole
    label: str
    # What this role must show to be approved. The wording is generic (the owner edits it); the platform names no regulator.
    licence_required: bool = False
    licence_label: Optional[str] = None  # e.g. "Physiotherapy practising licence"
    issuing_body_label: Optional[str] = None  # the label of the free-text "who issued it" field
    reference_number_label: Optional[str] = None  # the label of the free-text licence number field


class FormOptionsOut(BaseModel):
    specializations: List[str]
    service_areas: List[str]
    work_hours: List[str]
    states: List[str]
    roles: List[RoleOption]  # the five "I apply as" roles with display labels


# Specialization and Service Area Options
class SpecializationOptions(BaseModel):
    specializations: List[str]
    service_areas: List[str]
    work_hours: List[str]
    states: List[str]


# Identity verification (KYC with Dojah). Design: docs/plans/2026-10-27-caregiver-kyc-design.md section 12.1.
class IdentityVerificationStateOut(BaseModel):
    status: Literal["pending", "in_progress", "needs_review", "verified", "failed"]  # the caregiver's identity status
    attempts_used: int  # attempts that count against the cap (expired and error attempts do not)
    attempts_max: int
    active_verification_id: Optional[UUID] = None  # the attempt that is running, if any
    last_attempt_status: Optional[str] = None  # created | started | awaiting_result | passed | failed | needs_review | expired | error
    can_start: bool  # POST /sessions would succeed (or resume the active attempt)
    failure_hint: Optional[Literal["lighting", "document", "mismatch_generic"]] = None  # a coarse tip after a clean failure
    provider_available: bool
    review_eta_hours: Optional[int] = None  # set while the case is with a person
    policy_version: str  # send this back with the consent


class IdentityVerificationSessionRequest(BaseModel):
    consent: Literal[True]  # the explicit tick; false or absent is a 422
    policy_version: str = Field(max_length=64)


class IdentityVerificationClientEventRequest(BaseModel):
    """A hint from the widget. Anything else the client sends (a reference, a session id) is ignored, never stored."""
    event: Literal["opened", "completed", "closed", "error"]


class IdentityWidgetConfig(BaseModel):
    """Everything the app passes to Dojah's widget SDK. ``reference_id`` is minted by the server (``OKL-<uuid4 hex>``) and is the
    only key the webhook and the pull use. App id and public key are public (they ship in the app bundle); no secret is returned."""
    app_id: str
    public_key: str
    widget_id: str
    reference_id: str
    email: str
    first_name: str
    last_name: str
    date_of_birth: Optional[date] = None  # the caregiver's own Step 1 answer, to pre-fill the widget's userData


class IdentityVerificationSessionOut(BaseModel):
    verification_id: UUID
    attempt_no: int
    widget: IdentityWidgetConfig
    state: IdentityVerificationStateOut
    # KD2: the absolute https link of the hosted widget page the app opens in the in-app browser. It carries a signed token that lasts
    # 30 minutes; ask again (POST this endpoint resumes the attempt) for a fresh one. Opening it needs no auth header.
    widget_url: str


class CaregiverWalletSummary(BaseModel):
    balance: int  # kobo; the available balance (paid out on the next payout day). Same number as available_balance
    total_earned: int  # kobo; earnings already released to the balance (pending ones are in pending_balance)
    total_withdrawn: int  # kobo; paid out to the bank account (scheduled payouts, and older self-withdrawals)
    currency: str = "NGN"
    available_balance: int  # kobo; cleared, and paid out on the next payout day if it reaches payout_min_kobo
    pending_balance: int  # kobo; earned but still inside the hold period; becomes available at next_available_at
    held_balance: int  # kobo; earned but on hold by support (for example after a no-show flag)
    total_pending: int  # kobo; pending_balance + held_balance
    next_available_at: Optional[datetime] = None  # when the earliest pending earning becomes available
    # Payouts (A3 slice 2). Caregivers do not withdraw: Oakly pays the available balance to the bank account on a schedule.
    payout_cadence: str = "weekly"  # weekly | biweekly | monthly
    payout_min_kobo: int = 0  # a balance below this waits for the next payout day
    next_payout_on: Optional[date] = None  # the next payout day (UTC date)
    payout_in_progress_kobo: int = 0  # taken out of the balance for a payout that is awaiting approval or on its way
    payouts_blocked_until: Optional[datetime] = None  # set for 24 hours after the bank account is changed
    # A payout account saved in a name that does not look like the caregiver's is held for a Finance review (no payout is made to it).
    payout_account_hold: Optional[Literal['pending', 'rejected']] = None  # pending = under review; rejected = not accepted; null = not held (or no account)
    payout_held_kobo: int = 0  # the available balance (less any refund debt) that the hold keeps out of payouts; 0 when not held. Other rules (the minimum, the 24 h pause) still apply once the hold clears


class CaregiverTransactionOut(BaseModel):
    id: str
    type: Literal['earning', 'late_cancel_compensation', 'withdrawal', 'payout']
    amount: int  # in kobo
    status: str  # earnings: pending_clearance | held | successful | voided; payouts: pending_approval | pending | successful | failed | cancelled
    booking_id: Optional[str] = None
    available_at: Optional[datetime] = None  # earnings: when it becomes withdrawable (a UTC time)
    released_at: Optional[datetime] = None
    bank_name: Optional[str] = None
    account_number: Optional[str] = None
    account_name: Optional[str] = None
    reference: Optional[str] = None
    narration: Optional[str] = None
    created_at: datetime
    updated_at: datetime


class BankOut(BaseModel):
    name: str
    code: str


class BankAccountResolveRequest(BaseModel):
    account_number: str = Field(min_length=1, max_length=20)
    bank_code: str = Field(min_length=1, max_length=20)


class BankAccountResolveOut(BaseModel):
    account_name: str  # the name the bank holds for the account (Paystack)
    account_number: str
    bank_code: str
    bank_name: str
    needs_review: bool = False  # the name does not look like the profile name: the account can be saved but is held for review


class CaregiverBankAccountOut(BaseModel):
    bank_name: str
    bank_code: Optional[str] = None  # null on an account saved before verified payouts: save it again to be paid
    account_number: str
    account_name: str
    verified: bool  # true once the name was resolved by the bank and the account registered for payouts
    payouts_blocked_until: Optional[datetime] = None  # a changed account is not paid for 24 hours
    # null = the bank's name matched the profile (nothing to review). pending | rejected = no payout until Finance approves the
    # account (a rejected one must be replaced); approved = confirmed by a person.
    name_review_status: Optional[Literal['pending', 'approved', 'rejected']] = None
    created_at: datetime
    updated_at: datetime

class CaregiverBankAccountUpdate(BaseModel):
    bank_code: str = Field(min_length=1, max_length=20)  # from GET /caregiver/banks
    account_number: str = Field(min_length=1, max_length=20)


class MyDocumentOut(BaseModel):
    id: uuid.UUID
    document_type: str
    document_name: str
    service_type: Optional[ApplyingAsRole] = None
    issuing_body: Optional[str] = None
    reference_number: Optional[str] = None
    verification_status: str  # pending | verified | rejected
    rejection_reason: Optional[str] = None
    uploaded_at: datetime

    class Config:
        from_attributes = True


class MyRequirementOut(BaseModel):
    service_type: ApplyingAsRole
    label: str
    licence_required: bool
    licence_label: str
    status: Literal["verified", "pending", "rejected", "missing", "not_required"]


class MyDocumentsOut(BaseModel):
    """The caregiver's own uploads and, per role they apply as, whether a licence is asked for and where it stands."""
    documents: List[MyDocumentOut]
    requirements: List[MyRequirementOut]
