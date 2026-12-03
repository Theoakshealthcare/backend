"""Admin bookings operations (AD-FR-19..27): request bodies and response models.

Money is integer kobo throughout. Datetimes are naive UTC, like every other timestamp in the API.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

BookingStatusName = Literal["pending", "accepted", "en_route", "in_progress", "completed", "cancelled", "declined"]
PaymentStatusName = Literal["pending", "paid", "failed", "partially_refunded", "refunded"]
DispatchStateName = Literal["dispatching", "matched", "unmatched"]
ChannelName = Literal["app", "whatsapp", "admin"]
ServiceTypeName = Literal["nurse", "doctor", "physiotherapist", "caregiver", "nutritionist"]
SortField = Literal["scheduled_date", "created_at", "total_amount_kobo"]
SortOrder = Literal["asc", "desc"]
QueueReason = Literal["address_check", "unmatched", "sla_breached"]

CancelReasonCode = Literal["patient_request", "no_supply", "caregiver_no_show", "safety", "duplicate", "other"]
RefundChoice = Literal["full", "partial", "none"]
CorrectableStatus = Literal["en_route", "in_progress", "completed"]
ActionName = Literal[
    "redispatch", "assign", "force_assign", "reassign", "cancel", "confirm_address", "flag_no_show",
    "correct_status",
]

# A rough box around Nigeria. It exists to catch a swapped or mistyped coordinate, not to be a border.
NG_LAT = (3.5, 14.0)
NG_LNG = (2.5, 15.0)


def _non_blank(value: Optional[str]) -> Optional[str]:
    if value is not None:
        value = value.strip()
        if not value:
            raise ValueError("must not be blank")
    return value


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- requests ------------------------------------------------------------------------------------


class ReasonIn(_Strict):
    reason: str = Field(max_length=2000)

    _reason = field_validator("reason")(_non_blank)


class RedispatchIn(ReasonIn):
    radius_km: Optional[float] = Field(default=None, ge=1, le=100)
    include_previously_notified: bool = False


class ReassignIn(ReasonIn):
    caregiver_id: UUID


class AssignIn(ReassignIn):
    # Super Admin only: skip the caregiver's own accept and assign straight away (AD-FR-22).
    force: bool = False


class CancelIn(ReasonIn):
    reason_code: CancelReasonCode
    refund: RefundChoice
    refund_amount_kobo: Optional[int] = Field(default=None, gt=0)

    @model_validator(mode="after")
    def _amount_matches_choice(self) -> "CancelIn":
        if self.refund == "partial" and self.refund_amount_kobo is None:
            raise ValueError("refund_amount_kobo is required for a partial refund")
        if self.refund != "partial" and self.refund_amount_kobo is not None:
            raise ValueError("refund_amount_kobo is only for a partial refund")
        return self


class ConfirmAddressIn(ReasonIn):
    latitude: float
    longitude: float
    address: Optional[str] = Field(default=None, max_length=1000)

    _address = field_validator("address")(_non_blank)

    @model_validator(mode="after")
    def _inside_nigeria(self) -> "ConfirmAddressIn":
        if not (NG_LAT[0] <= self.latitude <= NG_LAT[1] and NG_LNG[0] <= self.longitude <= NG_LNG[1]):
            raise ValueError("latitude/longitude are outside Nigeria; check they are not swapped")
        return self


class CorrectStatusIn(ReasonIn):
    status: CorrectableStatus


# --- responses -----------------------------------------------------------------------------------


class PartyOut(BaseModel):
    id: UUID
    full_name: str
    phone: Optional[str] = None
    masked: bool  # true when name and phone are shortened because the admin lacks people.pii


class PackageLabelOut(BaseModel):
    """The care package slot or visit a child booking staffs (null for every ordinary booking). A slot's child has ``slot_id`` and
    ``slot_status`` and a ``provider_kind`` of carer or nurse; a specialist or add-on visit's child has ``visit_id`` and ``visit_status``
    and a ``provider_kind`` of nutritionist, physiotherapist, doctor or nurse (the other pair of keys is null)."""
    order_id: UUID
    order_code: str
    slot_id: Optional[UUID] = None
    visit_id: Optional[UUID] = None
    month_index: int
    months_total: int
    provider_kind: str  # slot: carer | nurse; visit: nutritionist | physiotherapist | doctor | nurse
    ordinal: int
    slot_status: Optional[str] = None  # open | filled | done | unfilled | replacing | void
    visit_status: Optional[str] = None  # pending_schedule | dispatching | scheduled | done | skipped | lapsed | unfilled
    label: str  # "PKG-ABC12345: Carer 1, month 1 of 6" or "PKG-ABC12345: Physiotherapist visit, month 1 of 6"


class BookingListItem(BaseModel):
    id: UUID
    booking_code: str
    service_type: str
    scheduled_date: datetime
    scheduled_end_date: datetime
    city: str
    state: str
    patient: PartyOut
    caregiver: Optional[PartyOut] = None
    status: BookingStatusName
    payment_status: PaymentStatusName
    dispatch_state: Optional[DispatchStateName] = None
    total_amount_kobo: int
    channel: ChannelName
    created_at: datetime
    age_minutes: int
    needs_address_check: bool
    refund_required: bool
    no_show_flagged_at: Optional[datetime] = None
    no_show_suspected: bool
    package: Optional[PackageLabelOut] = Field(None, description="set when this booking is a slot of a care package order: the order code and the slot, so the queue says what it is")


class BookingList(BaseModel):
    items: List[BookingListItem]
    total: int
    limit: int
    offset: int


class PendingOfferOut(BaseModel):
    """An admin's "Offer to caregiver" still waiting for the caregiver's answer (ADM-12). Null when there is none: no offer by hand,
    or the caregiver answered it, or someone took the booking. Read it before offering again."""
    caregiver_id: str
    caregiver_name: str = Field(description='shortened ("Ada O.") unless the admin has people.pii')
    offered_at: datetime = Field(description="when the admin made the offer (naive UTC)")
    offered_by: str = Field(description="the admin who made it")


class UnmatchedItem(BookingListItem):
    queue_reason: QueueReason
    waiting_minutes: int  # since dispatch began (or since the booking was created, when it never did)
    pending_offer: Optional[PendingOfferOut] = None


class UnmatchedList(BaseModel):
    items: List[UnmatchedItem]
    total: int
    limit: int
    offset: int


class AddressOut(BaseModel):
    city: str
    state: str
    visible: bool  # false: the admin lacks bookings.address, so only the area is shown
    line: Optional[str] = None
    latitude: Optional[float] = None
    longitude: Optional[float] = None
    needs_address_check: bool


class ClinicalOut(BaseModel):
    """The condition and special instructions. Present only with clinical.read; reading them is audited."""
    masked: bool
    has_condition: bool
    has_special_instructions: bool
    condition: Optional[str] = None
    special_instructions: Optional[str] = None


class PriceOut(BaseModel):
    total_kobo: int
    service_fee_kobo: int
    platform_fee_kobo: int


class CancelTiersOut(BaseModel):
    """The booker-cancel tiers (admin booking policy fields): free before ``free_hours`` to the start, ``fee_percent`` of the
    service fee between ``late_hours`` and ``free_hours``, ``late_fee_percent`` inside ``late_hours`` (or once on the way)."""
    free_hours: int
    late_hours: int
    fee_percent: int
    late_fee_percent: int


class CancelTermsNowOut(BaseModel):
    """What the booker would pay to cancel at ``as_of`` (read-only; the cancel itself decides again under a lock)."""
    allowed: bool
    refusal: Optional[Literal["in_progress", "closed", "unpaid"]] = None  # set when allowed is false
    tier: Optional[Literal["none", "standard", "late"]] = None  # null when not allowed
    fee_percent: int
    fee_kobo: int
    refund_kobo: int
    as_of: datetime


class CancelAppliedOut(BaseModel):
    """Set only after a booker cancel: the tier that was applied and the fee it cost."""
    tier: Literal["none", "standard", "late"]
    fee_kobo: Optional[int] = None
    late_cancel_compensable: Optional[bool] = None


class CancelTermsOut(BaseModel):
    """The booking's own cancel terms. These are the *booker's* terms; an admin cancel chooses its own refund (see POST cancel)."""
    policy_source: Literal["booking_snapshot", "live_policy"]  # live_policy: an older booking with no snapshot of its own
    policy: CancelTiersOut  # the tiers in force for this booking (the snapshot when there is one)
    snapshot: Optional[CancelTiersOut] = None  # exactly what is stored on the booking; null on an older booking
    would_apply_now: CancelTermsNowOut
    applied: Optional[CancelAppliedOut] = None


class PaymentAttemptOut(BaseModel):
    id: UUID
    type: str
    status: str
    amount_kobo: int
    paystack_reference: Optional[str] = None
    created_at: datetime


class PaymentOut(BaseModel):
    status: PaymentStatusName
    paystack_reference: Optional[str] = None
    failure_reason: Optional[str] = None
    expires_at: Optional[datetime] = None
    refund_required: bool
    refund_required_reason: Optional[str] = None
    refund_amount_kobo: Optional[int] = None  # null = the refund module decides (see the booking's reason)
    attempts: List[PaymentAttemptOut]


class WaveOut(BaseModel):
    wave_no: int
    sent_at: datetime
    expires_at: datetime
    notified_count: int


class OfferOut(BaseModel):
    caregiver_id: UUID
    caregiver_name: str
    offered_at: datetime
    response: Optional[str] = None
    response_at: Optional[datetime] = None


class DispatchOut(BaseModel):
    state: Optional[DispatchStateName] = None
    started_at: Optional[datetime] = None
    waves: List[WaveOut]
    offers: List[OfferOut]


class EventOut(BaseModel):
    event: str
    created_at: datetime
    delivered_at: Optional[datetime] = None
    attempts: int
    last_error: Optional[str] = None


TimelineKind = Literal[
    "booking_created", "dispatch_started", "wave_sent", "offer_response", "notification_queued",
    "notification_delivered", "visit_started", "visit_completed", "admin_action",
]


class TimelineEntry(BaseModel):
    at: datetime
    kind: TimelineKind
    title: str
    actor: Optional[str] = None  # "system", "caregiver: <name>" or "admin: <name>"
    detail: Optional[str] = None
    code: Optional[str] = Field(None, description=(
        "The raw key behind the title, for notices, offer responses and admin actions (e.g. 'no_caregiver_found', "
        "'declined', 'booking.assign'); null for the other kinds. The title is already the human label: show the "
        "title, use the code only to filter or map."))


class RescheduleOut(BaseModel):
    created_at: datetime
    old_scheduled_date: datetime
    new_scheduled_date: datetime
    old_total_kobo: int = Field(description="What the booking was paid at (the booking keeps this price)")
    new_total_kobo: int = Field(description="The price at the live settings when it was rescheduled")
    price_difference_kobo: int = Field(description="new minus paid; negative = the family is owed this much back")
    price_handling: Literal["none", "credit_due"] = Field(
        description="credit_due: Finance refunds the difference (staff refund) once the visit is completed or cancelled")
    caregiver_released: bool
    superseded: bool = Field(description="True for every row but the newest: each row is priced against the amount originally "
                                         "paid, so only the newest row's difference counts (see reschedule_credit_due_kobo)")


class VisitDayOut(BaseModel):
    """One visit day of a recurring booking. Never the visit code."""
    day_index: int
    day_date: date
    starts_at: datetime
    ends_at: datetime
    status: Literal["scheduled", "in_progress", "completed", "missed", "cancelled"]
    caregiver_id: Optional[UUID] = None
    on_my_way_at: Optional[datetime] = None
    arrived_at: Optional[datetime] = None
    actual_start_time: Optional[datetime] = None
    actual_end_time: Optional[datetime] = None


class BookingDetail(BaseModel):
    id: UUID
    booking_code: str
    service_type: str
    assistance_type: str
    booking_for: str
    duration_minutes: int
    duration_hours: Union[int, float]
    scheduled_date: datetime
    scheduled_end_date: datetime
    actual_start_time: Optional[datetime] = None
    actual_end_time: Optional[datetime] = None
    status: BookingStatusName
    channel: ChannelName
    cancel_reason: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    age_minutes: int
    patient: PartyOut
    caregiver: Optional[PartyOut] = None
    address: AddressOut
    clinical: ClinicalOut
    price: PriceOut
    payment: PaymentOut
    cancel_terms: CancelTermsOut
    dispatch: DispatchOut
    events: List[EventOut]
    no_show_flagged_at: Optional[datetime] = None
    no_show_suspected: bool
    note_count: int
    timeline: List[TimelineEntry]
    available_actions: List[ActionName]
    reschedule_count: int = 0
    reschedule_credit_due_kobo: int = Field(
        0, description="What the family is owed back for a lower price after a reschedule: the NEWEST reschedule's credit "
                       "only (not the sum of the rows). Queued as a pending refund when the visit is completed.")
    reschedules: List[RescheduleOut] = []
    package: Optional[PackageLabelOut] = Field(None, description="set when this booking is a slot of a care package order")
    recurrence: Optional[Dict[str, Any]] = Field(
        None, description="A recurring booking's recipe (pattern, start_date, end_date, start_local, minutes_per_day, tz, "
                          "visit_days); null for an ordinary booking, whose scheduled_date is its one visit.")
    visit_days: List[VisitDayOut] = Field(
        [], description="Every visit day of a recurring booking in date order; empty for an ordinary booking. The booking's own "
                        "status and scheduled_date describe the CURRENT day.")


SkillMatch = Literal["exact", "partial", "none"]


class CandidateOut(BaseModel):
    caregiver_id: UUID
    full_name: str
    specialization: Optional[str] = None
    distance_km: float
    estimated_arrival_minutes: int
    match_score: float
    skill_match: SkillMatch = Field(description="How well the caregiver's specialization fits the service (every candidate "
                                    "holds the skill). The list is sorted by this ('exact' first), then by distance_km.")


class CandidateList(BaseModel):
    items: List[CandidateOut] = Field(description="Best skill_match first, then nearest (distance_km ascending).")


class BookingActionOut(BaseModel):
    """What changed. Fetch the detail for the rest."""
    id: UUID
    booking_code: str
    status: BookingStatusName
    payment_status: PaymentStatusName
    dispatch_state: Optional[DispatchStateName] = None
    caregiver_id: Optional[UUID] = None
    needs_address_check: bool
    refund_required: bool
    refund_required_reason: Optional[str] = None
    refund_amount_kobo: Optional[int] = None
    no_show_flagged_at: Optional[datetime] = None
    notified_caregivers: int = 0  # redispatch, assign (offer), confirm-address: how many caregivers were offered the visit
