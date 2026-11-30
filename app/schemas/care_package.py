"""Care packages: the patient-facing catalogue and quote (slice 1). Every amount is integer kobo and every plan price is per month."""

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictInt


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
