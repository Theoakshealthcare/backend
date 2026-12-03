"""Care packages: the patient-facing catalogue and quote (slice 1). Every amount is integer kobo and every plan price is per month."""

from datetime import date, datetime
from typing import List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt

from app.schemas.admin_booking import PendingOfferOut
from app.schemas.booking import _CHANNELS_DESCRIPTION, PaymentChannels


class ProviderSlotOut(BaseModel):
    kind: str = Field(examples=["carer"], description="'carer' or 'nurse': who is matched")
    count: int = Field(examples=[2])
    visit_minutes: int = Field(examples=[240], description="PROVISIONAL until `schedule_confirmed`: each provider makes one visit of this length on each visit day")
    visit_pattern: str = Field(examples=["weekdays"], description="'weekdays' (Monday to Friday) or 'daily': which days the visits fall on")
    visit_days_per_month: int = Field(examples=[22], description="PROVISIONAL until `schedule_confirmed`: how many visit days a month the pattern gives (22 for weekdays, 30 for daily)")


class MonthlyVisitOut(BaseModel):
    kinds: List[str] = Field(examples=[["nutritionist", "physiotherapist"]])
    count: int = Field(examples=[1], description="visits a month")
    choose_one: bool = Field(description="true when `kinds` has several: the patient gets ONE of them (an either/or)")


class PlanOut(BaseModel):
    tier: str = Field(examples=["gold"])
    display_name: str = Field(examples=["Carers Gold"])
    monthly_price_kobo: int = Field(examples=[22000000])
    providers: List[ProviderSlotOut]
    monthly_visits: List[MonthlyVisitOut]
    summary: str = Field(examples=["2 carers + 1 nutritionist/dietitian or physiotherapist visit a month"])


class FamilyOut(BaseModel):
    family: str = Field(examples=["carer"])
    display_name: str = Field(examples=["Carers"])
    plans: List[PlanOut]


class TaskOut(BaseModel):
    code: str
    label: str


class TasksOut(BaseModel):
    carer: List[TaskOut]
    nurse: List[TaskOut]


class ConditionOut(BaseModel):
    code: str
    label: str


class AddonOut(BaseModel):
    code: str = Field(examples=["doctor_visit"])
    display_name: str
    monthly_price_kobo: int
    families: List[str] = Field(description="the families that may buy it")


class TermDiscountOut(BaseModel):
    min_months: int
    discount_kobo: int = Field(description="taken once off the whole order, for a term of at least `min_months`")


class VipOut(BaseModel):
    display_name: str
    whatsapp_number: str = Field(examples=["+353830266153"])
    whatsapp_url: str = Field(examples=["https://wa.me/353830266153"])


class VisitKindOut(BaseModel):
    kind: str = Field(examples=["nutritionist"], description="also the platform provider type that does the visit")
    label: str = Field(examples=["Nutritionist / Dietitian"])


class CatalogueOut(BaseModel):
    families: List[FamilyOut]
    tasks: TasksOut
    conditions: List[ConditionOut]
    addons: List[AddonOut]
    term_discounts: List[TermDiscountOut]
    schedule_confirmed: bool = Field(description="false while the daily hours in `providers` are a placeholder the owner has not confirmed")
    visit_kinds: List[VisitKindOut] = Field(description="display names for the `kinds` in `monthly_visits`")
    max_term_months: int
    vip: VipOut


class QuoteIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_codes: List[str] = Field(max_length=40, description="codes from `tasks` in the catalogue; an empty list is `422 no_tasks_selected`")
    condition_codes: List[str] = Field(default_factory=list, max_length=40,
                                       description="codes from `conditions`; leave empty when the patient skips the step")
    term_months: StrictInt = Field(default=1, description="paid upfront; 1 to `max_term_months`")
    addon_codes: List[str] = Field(default_factory=list, max_length=10)
    tier: Optional[str] = Field(None, description="'basic', 'gold' or 'premium'; leave out to price all three")


class PriceOut(BaseModel):
    term_months: int
    monthly_package_kobo: int
    monthly_addons_kobo: int
    monthly_total_kobo: int
    subtotal_kobo: int
    discount_kobo: int
    total_kobo: int


class QuoteOptionOut(BaseModel):
    plan: PlanOut
    price: PriceOut


class QuoteAddonOut(BaseModel):
    code: str
    display_name: str
    monthly_price_kobo: int


class QuoteOut(BaseModel):
    family: str
    family_display_name: str
    selection_rule: str = Field(description="why this family; a stable code the app can switch on")
    selection_message: str = Field(description="the same reason in plain English")
    carer_task_codes: List[str]
    nurse_task_codes: List[str]
    trigger_conditions: List[str]
    term_months: int
    addons: List[QuoteAddonOut]
    options: List[QuoteOptionOut] = Field(description="every enabled tier of the family, priced for this term and add-ons")
    selected: Optional[QuoteOptionOut] = Field(description="the option for the requested `tier`, null when no tier was sent")
    choices_required: List[MonthlyVisitOut] = Field(
        description="for the SELECTED tier: the either/or visits the patient must choose at checkout (empty when none)")
    schedule_confirmed: bool = Field(description="false while the daily hours in each plan's `providers` are a placeholder")
    final_price_at_checkout: bool = Field(description="true for the Combo: the price is confirmed at checkout")


# --- orders (slice 3) -----------------------------------------------------------------------------------------------------------
class SpecialistChoiceIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kinds: List[str] = Field(min_length=2, max_length=5, description="the `kinds` of the either/or entry exactly as `choices_required` listed them")
    kind: str = Field(description="the ONE kind the patient picked; must be one of `kinds`")


class OrderCreateIn(BaseModel):
    """What the patient app sends at checkout. The server re-prices everything: there is no price, patient or plan id here, and any
    field not listed is a 422 (so a client can never send one)."""
    model_config = ConfigDict(extra="forbid")

    idempotency_key: str = Field(min_length=16, max_length=64, pattern=r"^[A-Za-z0-9_-]+$",
                                 description="a random id the app makes once per checkout (a UUID is fine); sending the same key again returns the same order and never a second one")
    task_codes: List[str] = Field(max_length=40, description="as in `POST /packages/quote`")
    condition_codes: List[str] = Field(default_factory=list, max_length=40)
    term_months: StrictInt = Field(default=1, description="1 to `max_term_months`")
    addon_codes: List[str] = Field(default_factory=list, max_length=10)
    tier: Literal["basic", "gold", "premium"] = Field(description="required here (the quote may leave it out)")
    specialist_choices: List[SpecialistChoiceIn] = Field(default_factory=list, max_length=10,
                                                         description="one entry per either/or visit in the quote's `choices_required`")
    starts_on: Optional[date] = Field(None, description="the first day of the term; left out it is tomorrow (Lagos); at most 60 days ahead")
    expected_total_kobo: Optional[StrictInt] = Field(
        None, description="the total the patient was shown. Never used as the price: if it differs from the server's, nothing is created and the answer is 409 price_changed")
    patient_address: str = Field(min_length=1, max_length=500, description="where the care happens")
    patient_latitude: float = Field(ge=-90, le=90)
    patient_longitude: float = Field(ge=-180, le=180)
    patient_city: str = Field(min_length=1, max_length=100)
    patient_state: str = Field(min_length=1, max_length=100)
    booking_for: str = Field(min_length=1, max_length=100, examples=["Myself"])
    channels: Optional[PaymentChannels] = Field(None, description=_CHANNELS_DESCRIPTION)
    renews_order_id: Optional[UUID] = Field(
        None, description="renew THIS order with the tier, term, tasks and add-ons sent here (the normal checkout, so the patient may change tier or term). "
                          "The new term starts the day the old one ends; `starts_on` must be left out (or be that day). Needs a paid, running order inside "
                          "its renewal window; an unpaid renewal of it is replaced")


class PaymentLinkIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    channels: Optional[PaymentChannels] = Field(None, description=_CHANNELS_DESCRIPTION)


class OrderPlanOut(BaseModel):
    display_name: str
    provider_slots: List[dict] = Field(description="[{kind, count}] as sold")
    monthly_visits: List[dict] = Field(description="[{kinds, count}] as sold")


class OrderPriceOut(BaseModel):
    monthly_package_kobo: int
    monthly_addons_kobo: int
    subtotal_kobo: int
    discount_kobo: int
    total_kobo: int = Field(description="what Paystack is asked to charge, and what is checked when the payment arrives")


class OrderAddonOut(BaseModel):
    code: str
    display_name: str
    visit_kind: str
    monthly_price_kobo: int


class CareTeamSlotOut(BaseModel):
    month_index: int = Field(description="1-based month of the term this position belongs to")
    provider_kind: str = Field(description="carer | nurse")
    ordinal: int = Field(description="1-based, per kind: carer 1 of 2, carer 2 of 2")
    status: str = Field(description="open | filled | done | unfilled | replacing | void. `filled` and `done` have a caregiver; `open`, `unfilled` and `replacing` mean we are still finding someone")
    caregiver_name: Optional[str] = Field(description="null until someone accepts, and while a replacement is being found")
    booking_id: Optional[str] = Field(description="the child booking: the visit code, chat and tracking are read through it like any booking")


class RenewalOfOut(BaseModel):
    """On a renewal: what it renews and what changed in the price, so the patient sees a price change BEFORE paying."""
    order_id: str
    order_code: str
    previous_term_months: int
    previous_monthly_total_kobo: int = Field(description="package plus add-ons, per month, on the order being renewed")
    monthly_total_kobo: int = Field(description="the same on this renewal, at today's catalogue price")
    monthly_change_kobo: int = Field(description="monthly_total_kobo - previous_monthly_total_kobo; positive means it costs more now")
    price_changed: bool
    previous_total_kobo: int
    total_kobo: int


class RenewalOut(BaseModel):
    """On the order being renewed: its most recent renewal."""
    id: str
    order_code: str
    status: str = Field(description="pending_payment | active | expired | cancelled | completed")
    payment_status: str
    term_months: int
    starts_on: date
    ends_on: date
    total_kobo: int
    payment_expires_at: datetime
    payment_url: Optional[str] = Field(description="the Paystack checkout link; present only while the renewal can still be paid")


class CancellationRefundOut(BaseModel):
    status: str = Field(description="pending_approval | approved | processing | needs_attention | needs_review | failed | succeeded | rejected | closed. Oakly approves every refund: `pending_approval` is 'we are reviewing it'")
    suggested_kobo: Optional[int] = Field(description="what the cancel rule worked out; Oakly may approve less, never more")
    approved_kobo: Optional[int] = Field(description="null until Oakly approves")
    refunded_kobo: int = Field(description="what has actually been sent back so far")
    requested_at: datetime
    processed_at: Optional[datetime]


class CancellationOut(BaseModel):
    cancelled_at: datetime
    effective_on: Optional[date] = Field(description="the last day of care: the month that had started keeps running until then")
    months_used: Optional[int] = Field(description="months that had started: used, never refunded")
    reason: Optional[str]
    cancelled_by: Optional[str] = Field(description="patient | admin")
    refund: Optional[CancellationRefundOut] = Field(description="null when nothing was refundable")


class OrderOut(BaseModel):
    id: str
    order_code: str = Field(examples=["PKG-7K2M9QXA"])
    status: str = Field(description="pending_payment | active | completed | cancelled | expired")
    payment_status: str = Field(description="pending | paid | failed")
    family: str
    tier: str
    plan: OrderPlanOut
    term_months: int
    starts_on: date
    ends_on: date
    price: OrderPriceOut
    addons: List[OrderAddonOut]
    task_codes: List[str]
    condition_codes: List[str]
    specialist_choices: List[dict]
    patient_address: Optional[str]
    patient_latitude: Optional[float]
    patient_longitude: Optional[float]
    patient_city: str
    patient_state: str
    booking_for: str
    paystack_reference: str
    payment_url: Optional[str] = Field(description="the Paystack checkout link; present only while the order can still be paid")
    payment_access_code: Optional[str]
    payment_expires_at: datetime
    paid_at: Optional[datetime]
    paid_kobo: Optional[int]
    refund_required: bool = Field(description="true when money arrived for an order that could not take it (expired): tell the patient support will contact them")
    created_at: datetime
    staffing: Optional[str] = Field(description="null until the order is paid; then unstaffed | partial | full for the CURRENT month: full when every carer/nurse position of it has a caregiver")
    care_team: List[CareTeamSlotOut] = Field(description="one entry per carer/nurse position per month created so far (empty until paid, and for a moment after)")
    renews_order_id: Optional[str] = Field(None, description="set on a renewal: the order it continues")
    renewal_of: Optional[RenewalOfOut] = Field(None, description="set on a renewal: what it renews and how the price moved")
    renewal: Optional[RenewalOut] = Field(None, description="the order's most recent renewal (any status), or null when it has none")
    cancellation: Optional[CancellationOut] = Field(None, description="set once the order is cancelled (status `cancelled`, or `expired` for an unpaid renewal): what was cancelled, until when care continues, and the refund")
    renewal_opens_on: Optional[date] = Field(None, description="for a paid running order: the first day its renewal can exist (null otherwise)")
    extension_days: int = Field(0, description="how many days `ends_on` was moved past the term as sold because a carer/nurse place of month 1 went unfilled (0 normally); `GET /packages/orders/{id}/unfilled-slots` has the detail")


class OrderCreatedOut(OrderOut):
    payment_error: Optional[str] = Field(None, description="set when the order was created but Paystack would not start the payment: call `POST /packages/orders/{id}/payment-link` to try again")


class OrderListOut(BaseModel):
    items: List[OrderOut]
    total: int
    limit: int
    offset: int


class OrderVerifyOut(BaseModel):
    outcome: str = Field(description="paid | already_paid | pending | amount_mismatch | paid_after_expiry")
    order: OrderOut


class AdminOrderRow(BaseModel):
    id: str
    order_code: str
    patient_id: str
    patient_name: Optional[str] = Field(description="shortened (\"Ada O.\") unless the admin has `people.pii`, like the patient on an admin booking")
    patient_masked: bool = Field(description="true when `patient_name` was shortened")
    family: str
    tier: str
    term_months: int
    total_kobo: int
    status: str
    payment_status: str
    paid_at: Optional[datetime]
    refund_required: bool
    created_at: datetime
    ends_on: date = Field(description="the last day of the term (for the 'ending in 7 days' filter)")
    renews_order_id: Optional[str] = Field(None, description="set on a renewal: the order it continues")


class AdminOrderList(BaseModel):
    items: List[AdminOrderRow]
    total: int
    limit: int
    offset: int


class AdminSlotOut(BaseModel):
    id: str
    month_index: int
    provider_kind: str
    ordinal: int
    status: str
    provider_pay_kobo: int
    visit_minutes: int
    visit_days: int
    filled_at: Optional[datetime]
    first_filled_at: Optional[datetime] = Field(None, description="the first time anyone took it; null = never filled")
    unstaffed_days: int = Field(0, description="month 1: whole days from its first visit day with nobody on it (extends the term)")
    unstaffed_alerted_at: Optional[datetime] = Field(None, description="when the unfilled alert fired (grace days after the first visit day)")
    makeup_days: int = Field(0, description="last month: calendar days of make-up care added to its child")
    makeup_pay_kobo: int = Field(0, description="last month: pay added to its child for the make-up days (the platform's cost)")
    position_cancelled_at: Optional[datetime] = Field(None, description="month 1: the patient cancelled this position because nobody ever filled it")
    booking_id: Optional[str]
    booking_code: Optional[str]
    dispatch_state: Optional[str]
    caregiver_id: Optional[str]
    caregiver_name: Optional[str]
    pending_offer: Optional[PendingOfferOut] = Field(None, description="an admin's offer still waiting for the caregiver's answer; null when none")


class StaffingQueueItem(BaseModel):
    slot_id: str
    status: str = Field(description="unfilled | replacing | open, most urgent first")
    month_index: int
    months_total: int
    provider_kind: str
    ordinal: int
    required_skill: str = Field(description="the caregiver skill the slot needs: `caregiver` for a carer slot, `nurse` for a nurse slot")
    provider_pay_kobo: int
    order_id: str
    order_code: str
    patient: dict = Field(description="{id, full_name, phone, masked}: shortened unless the admin has people.pii")
    city: str
    state: str
    booking_id: str = Field(description="assign with the existing `POST /admin/bookings/{booking_id}/assign`")
    booking_code: str
    dispatch_state: Optional[str]
    first_visit_at: datetime
    waiting_minutes: int
    label: str
    pending_offer: Optional[PendingOfferOut] = Field(None, description="an admin's offer still waiting for the caregiver's answer; null when none")
    unstaffed_days: int = Field(0, description="month 1: whole days since its first visit day with nobody on it (the term is extended by them)")
    overdue: bool = Field(False, description="true once the unfilled alert fired: nobody ever took it within the grace days")
    refund_option_open: bool = Field(False, description="true once the patient may cancel this place for a refund (never filled, 14 days)")


class StaffingQueueOut(BaseModel):
    items: List[StaffingQueueItem]
    total: int
    limit: int
    offset: int


class AdminOrderDetail(AdminOrderRow):
    staffed_months: List[int] = Field(description="months in which a caregiver took a position; a refund touching them needs Finance review")
    refund_needs_finance_review: bool = Field(description="true when any month is staffed: do not refund this order without Finance looking at it")
    staffing: Optional[str] = Field(description="null until paid; unstaffed | partial | full for the current month")
    slots: List[AdminSlotOut] = Field(description="every slot, those still needing a caregiver first")
    plan: OrderPlanOut
    starts_on: date
    ends_on: date
    price: OrderPriceOut
    addons: List[OrderAddonOut]
    task_codes: List[str]
    specialist_choices: List[dict]
    address_visible: bool = Field(description="false: the admin lacks `bookings.address`, so `patient_address` is null (the city and state are always shown)")
    patient_address: Optional[str]
    patient_city: str
    patient_state: str
    booking_for: str
    paystack_reference: str
    payment_expires_at: datetime
    paid_kobo: Optional[int]
    paystack_fee_kobo: Optional[int]
    payment_failure_reason: Optional[str]
    refund_required_reason: Optional[str]
    pay_terms: dict = Field(description="the platform cut, the weights and each provider's computed monthly pay as snapshotted at creation")
    idempotency_key: str
    cancellation: Optional[CancellationOut] = None
    refund_kobo: int = Field(0, description="what has actually been refunded (succeeded refunds)")
    cancelled_by_admin_id: Optional[str] = None
    extension_days: int = Field(0, description="days `ends_on` was moved past the term as sold (a month-1 place went unfilled)")


class PackageCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: Optional[str] = Field(None, max_length=500, description="why (optional for the patient)")


class AdminCancelIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason: str = Field(min_length=3, max_length=500, description="required: it is audited")


class AdminOrderRefundIn(BaseModel):
    model_config = ConfigDict(extra="forbid")

    amount_kobo: StrictInt = Field(gt=0, description="at most what is left to refund")
    reason_code: Literal["paid_after_expiry", "paid_after_cancellation", "admin_cancelled", "complaint", "other"]
    note: Optional[str] = Field(None, max_length=2000)


class CancelPreviewOut(BaseModel):
    can_cancel: bool
    blocked_code: Optional[str] = Field(None, description="already_cancelled | nothing_to_cancel | order_not_cancellable")
    blocked_message: Optional[str] = None
    kind: Optional[str] = Field(None, description="paid | unpaid")
    effective_on: Optional[date] = Field(None, description="the last day of care")
    months_used: Optional[int] = None
    months_unused: Optional[int] = None
    monthly_list_kobo: Optional[int] = Field(None, description="package plus add-ons, per month, BEFORE the upfront discount")
    paid_kobo: Optional[int] = None
    unused_value_kobo: Optional[int] = Field(None, description="months_unused x monthly_list_kobo")
    discount_clawed_back_kobo: Optional[int] = Field(None, description="the upfront term discount, taken back out of the unused months")
    refund_kobo: int = Field(0, description="the suggested refund; Oakly approves it and may approve less")
    already_refunded_kobo: Optional[int] = None
    needs_approval: Optional[bool] = Field(None, description="true for a paid order: a person approves the refund, nothing is automatic")
    voids: Optional[dict] = Field(None, description="{slots, visits}: how many of the later months' slots and visits are cancelled")
    message: Optional[str] = None


class CancelResultOut(BaseModel):
    outcome: str = Field(description="cancelled | already_cancelled (a repeat of the same request: nothing changed)")
    order: OrderOut


# --- a place nobody fills -----------------------------------------------------------------------------------------------------------
class UnfilledPositionOut(BaseModel):
    slot_id: str = Field(description="the month-1 slot of this place; cancel it with `POST .../slots/{slot_id}/cancel`")
    provider_kind: str = Field(description="carer | nurse")
    ordinal: int = Field(description="which place of that kind: 1, 2, ...")
    status: str = Field(description="the month-1 slot's status: open | unfilled | filled | done | replacing | void")
    never_filled: bool = Field(description="true while nobody has ever taken this place, in any month")
    first_visit_on: date = Field(description="the place's first visit day (Lagos)")
    unstaffed_days: int = Field(description="whole days it went by with nobody, counted up to yesterday (today may still be filled)")
    alerted_at: Optional[datetime] = Field(description="when Oakly was alerted (grace days after the first visit day); null before")
    cancel_opens_on: date = Field(description="from this day the patient may cancel the place if it is still unfilled")
    position_cancelled_at: Optional[datetime] = Field(description="set once this place was cancelled")
    can_cancel: bool
    blocked_code: Optional[str] = Field(description="already_cancelled | slot_filled | option_not_open | last_position (cancel the whole package instead) | refund_in_progress | order_cancelled | order_not_running")
    refund_kobo: Optional[int] = Field(description="when can_cancel: the suggested refund for this place for the whole term; Oakly approves it and may approve less")


class UnfilledWholeOrderOut(BaseModel):
    can_cancel: bool
    blocked_code: Optional[str] = Field(None, description="slot_filled | option_not_open | no_position | refund_in_progress | order_cancelled | order_not_running")
    months_used: Optional[int] = None
    effective_on: Optional[date] = Field(None, description="the last day the package's visits and add-ons still run")
    monthly_list_kobo: Optional[int] = Field(None, description="the monthly price without any carer/nurse place (what the used months are charged at)")
    already_refunded_kobo: Optional[int] = None
    refund_kobo: Optional[int] = Field(None, description="the suggested refund; Oakly approves it and may approve less")


class UnfilledOut(BaseModel):
    order_id: str
    ends_on: date = Field(description="the last day of the term, moved by `extension_days`")
    sold_ends_on: date = Field(description="the last day of the term as bought")
    extension_days: int
    grace_days: int = Field(description="Oakly is alerted this many days after a place's first visit day")
    refund_after_days: int = Field(description="the patient may cancel a place nobody filled this many days after its first visit day")
    positions: List[UnfilledPositionOut] = Field(description="every carer/nurse place of month 1")
    whole_order: UnfilledWholeOrderOut = Field(description="cancel the whole package because nobody ever filled any place")


class SlotCancelResultOut(BaseModel):
    outcome: str = Field(description="cancelled | already_cancelled (a repeat: nothing changed)")
    refund_id: Optional[str] = Field(None, description="the refund request Oakly reviews (null on a repeat, or when nothing was left to refund)")
    suggested_refund_kobo: int = 0
    unfilled: UnfilledOut


# --- specialist and add-on visits (slice 5) ---------------------------------------------------------------------------------------
class PatientVisitOut(BaseModel):
    id: str
    month_index: int = Field(description="1..term_months: which month of the package this visit belongs to")
    kind: str = Field(description="nutritionist | physiotherapist | doctor | nurse (the provider type)")
    kind_label: str = Field(description="what to show: for example \"Nutritionist / Dietitian\"")
    source: str = Field(description="`plan`: included in the package. `addon`: bought as a monthly add-on")
    status: str = Field(description="pending_schedule (no date yet: Oakly will contact you) | dispatching (a date is set, finding a provider) | "
                                    "unfilled (no provider yet, Oakly is assigning one) | scheduled | done | skipped | lapsed (the month ended without it)")
    scheduled_for: Optional[datetime] = Field(description="UTC; null until Oakly sets the date")
    provider_name: Optional[str] = Field(description="the provider who accepted; null before that")
    booking_id: Optional[str] = Field(description="the visit's booking, for chat, the visit code and tracking, as for any booking; null while pending_schedule, skipped or lapsed")


class PatientVisitsOut(BaseModel):
    order_id: str
    order_code: str
    visits: List[PatientVisitOut] = Field(description="every visit of every month, in month order; empty until the order is paid or when the plan has none")


class VisitScheduleIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scheduled_for: datetime = Field(description="when the visit takes place (ISO 8601, with an offset or UTC); at least 30 minutes ahead and inside the visit's own month")


class VisitSkipIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field(min_length=3, max_length=2000, description="why the visit is skipped (the patient declined, was away...); kept on the visit and in the audit trail")


class AdminVisitItem(BaseModel):
    id: str
    order_id: str
    order_code: str
    month_index: int
    months_total: int
    month_starts_on: date = Field(description="the first day (Lagos) the visit may be dated")
    month_ends_on: date = Field(description="the last day; a visit nobody took lapses a few hours after it")
    kind: str
    source: str
    status: str
    needs_date: bool = Field(description="true while `pending_schedule`: set the date with `PUT /admin/packages/visits/{id}`")
    required_skill: str = Field(description="the caregiver skill the visit needs: the same as `kind`")
    scheduled_for: Optional[datetime]
    duration_minutes: int
    provider_pay_kobo: int
    patient: dict = Field(description="{id, full_name, phone, masked}: shortened unless the admin has people.pii")
    city: str
    state: str
    booking_id: Optional[str] = Field(description="assign a provider with the existing `POST /admin/bookings/{booking_id}/assign`; null until dated")
    booking_code: Optional[str]
    dispatch_state: Optional[str]
    caregiver_id: Optional[str]
    caregiver_name: Optional[str] = Field(description="shortened unless the admin has people.pii")
    skipped_reason: Optional[str]
    lapsed_at: Optional[datetime]
    label: str


class AdminVisitQueueOut(BaseModel):
    items: List[AdminVisitItem]
    total: int
    limit: int
    offset: int
