"""Admin editing of the care package catalogue and the provider pay weights (slice 2). Every amount is integer kobo, every plan
price is per month. A write carries the ``version`` of what the admin was looking at (a 409 ``stale_version`` when somebody else
changed it first) and, for money, a ``reason`` that is kept in the audit log."""

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

# Sanity ceilings, not business rules: they stop a pasted extra zero from becoming a price nobody could pay.
MAX_PLAN_KOBO = 1_000_000_000      # N10,000,000 a month
MAX_ADDON_KOBO = 500_000_000       # N5,000,000 a month
MAX_DISCOUNT_KOBO = 500_000_000    # N5,000,000 off one order
MAX_WEIGHT = Decimal("100")
FAMILIES = ("carer", "nurse", "combo")

Version = Field(min_length=8, max_length=64, description="The `version` you were shown. A 409 `stale_version` means it changed since.")


def _clean(value: Optional[str]) -> Optional[str]:
    return (value.strip() or None) if value is not None else None


class _Write(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: str = Version

    @field_validator("version")
    @classmethod
    def _v(cls, value: str) -> str:
        return value.strip()


class _Reasoned(_Write):
    """Money: the reason is required and is kept in the audit log."""
    reason: str = Field(min_length=3, max_length=2000, description="Why (required; kept in the audit log)")

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: str) -> str:
        value = value.strip()
        if len(value) < 3:
            raise ValueError("Say why in at least 3 characters")
        return value


class _Optional(_Write):
    reason: Optional[str] = Field(None, max_length=2000, description="Why (optional; kept in the audit log)")

    @field_validator("reason")
    @classmethod
    def _reason(cls, value: Optional[str]) -> Optional[str]:
        return _clean(value)


def _name(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be blank")
    return value


# --- writes ---------------------------------------------------------------------------------------------------------------
class PlanWrite(_Reasoned):
    display_name: str = Field(min_length=1, max_length=60)
    description: Optional[str] = Field(None, max_length=500)
    monthly_price_kobo: StrictInt = Field(gt=0, le=MAX_PLAN_KOBO, description="Whole kobo, per month (N170,000 is 17000000)")
    enabled: StrictBool
    sort_order: StrictInt = Field(ge=0, le=1000)

    @field_validator("display_name")
    @classmethod
    def _n(cls, value: str) -> str:
        return _name(value)

    @field_validator("description")
    @classmethod
    def _d(cls, value: Optional[str]) -> Optional[str]:
        return _clean(value)


class AddonWrite(_Reasoned):
    display_name: str = Field(min_length=1, max_length=60)
    description: Optional[str] = Field(None, max_length=500)
    monthly_price_kobo: StrictInt = Field(gt=0, le=MAX_ADDON_KOBO)
    families: List[str] = Field(min_length=1, max_length=3, description="Which package families may buy it")
    enabled: StrictBool
    sort_order: StrictInt = Field(ge=0, le=1000)

    @field_validator("display_name")
    @classmethod
    def _n(cls, value: str) -> str:
        return _name(value)

    @field_validator("description")
    @classmethod
    def _d(cls, value: Optional[str]) -> Optional[str]:
        return _clean(value)

    @field_validator("families")
    @classmethod
    def _families(cls, value: List[str]) -> List[str]:
        if len(set(value)) != len(value) or any(f not in FAMILIES for f in value):
            raise ValueError("families must be distinct values of: " + ", ".join(FAMILIES))
        return [f for f in FAMILIES if f in value]  # stored in the one canonical order, so the same set is the same value


class DiscountTierWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    min_months: StrictInt = Field(ge=1, le=120)
    discount_kobo: StrictInt = Field(ge=0, le=MAX_DISCOUNT_KOBO, description="A flat amount off the whole order")


class DiscountsWrite(_Reasoned):
    """The whole ladder, replaced at once (a half-edited ladder is never visible to a patient)."""
    tiers: List[DiscountTierWrite] = Field(max_length=12)


class TaskWrite(_Optional):
    label: str = Field(min_length=1, max_length=120)
    enabled: StrictBool
    sort_order: StrictInt = Field(ge=0, le=1000)

    @field_validator("label")
    @classmethod
    def _l(cls, value: str) -> str:
        return _name(value)


class ConditionWrite(_Optional):
    label: str = Field(min_length=1, max_length=120)
    triggers_combo: StrictBool
    enabled: StrictBool
    sort_order: StrictInt = Field(ge=0, le=1000)

    @field_validator("label")
    @classmethod
    def _l(cls, value: str) -> str:
        return _name(value)


def _check_weights(value: Dict[str, Decimal]) -> Dict[str, Decimal]:
    for kind, weight in value.items():
        if not weight.is_finite() or weight <= 0 or weight > MAX_WEIGHT:
            raise ValueError(f"the weight of {kind} must be more than 0 and at most {MAX_WEIGHT}")
        if weight.as_tuple().exponent < -3:
            raise ValueError(f"the weight of {kind} may have at most 3 decimal places")
    return value


class PayWeightsWrite(_Reasoned):
    """All five weights at once: an order made while only some were changed would be priced with a mixed set."""
    weights: Dict[str, Decimal] = Field(max_length=5, description="kind -> weight, for every kind (carer, nurse, nutritionist, physiotherapist, doctor)")

    @field_validator("weights")
    @classmethod
    def _weights(cls, value: Dict[str, Decimal]) -> Dict[str, Decimal]:
        return _check_weights(value)


class PayWeightsPreviewIn(BaseModel):
    """Proposed weights to preview: held to the same limits as a save, so a preview can never be what a save would refuse."""
    model_config = ConfigDict(extra="forbid")

    weights: Dict[str, Decimal] = Field(max_length=5)

    @field_validator("weights")
    @classmethod
    def _weights(cls, value: Dict[str, Decimal]) -> Dict[str, Decimal]:
        return _check_weights(value)


# --- reads ----------------------------------------------------------------------------------------------------------------
class _Stamped(BaseModel):
    version: str = Field(description="Send this back with your edit")
    updated_at: datetime
    updated_by_name: Optional[str] = Field(None, description="The admin who last changed it (null for the seed)")


class PlanAdminOut(_Stamped):
    id: str
    family: str
    tier: str
    display_name: str
    description: Optional[str]
    monthly_price_kobo: int
    enabled: bool
    sort_order: int
    summary: str = Field(description="What it contains. Changed only by a migration, never from here")


class AddonAdminOut(_Stamped):
    code: str
    display_name: str
    description: Optional[str]
    visit_kind: str
    monthly_price_kobo: int
    families: List[str]
    enabled: bool
    sort_order: int


class DiscountTierOut(BaseModel):
    min_months: int
    discount_kobo: int


class DiscountsAdminOut(BaseModel):
    version: str
    tiers: List[DiscountTierOut]
    updated_at: Optional[datetime] = None
    updated_by_name: Optional[str] = None
    max_term_months: int


class TaskAdminOut(_Stamped):
    code: str
    category: str
    label: str
    enabled: bool
    sort_order: int


class ConditionAdminOut(_Stamped):
    code: str
    label: str
    triggers_combo: bool
    enabled: bool
    sort_order: int


class PayWeightOut(BaseModel):
    kind: str
    label: str
    weight: str = Field(description="A decimal as a string, up to 3 places (`1.500`), exactly as the orders snapshot it")


class UnitShareOut(BaseModel):
    kind: str
    label: str
    count: int
    each_kobo: int = Field(description="What each unit of this kind is paid for one month, whole kobo")


class PlanShareOut(BaseModel):
    plan_id: str
    display_name: str
    monthly_price_kobo: int
    choice: Optional[str] = Field(None, description="For an either/or plan, which visit this row assumes (one row per choice)")
    pool_kobo: int
    platform_kobo: int
    shares: List[UnitShareOut]


class PayWeightsAdminOut(BaseModel):
    version: str
    weights: List[PayWeightOut]
    cut_percent: int = Field(description="Oakly's cut of a package month. Not edited here: it is the booking policy")
    plan_shares: List[PlanShareOut]
    updated_at: Optional[datetime] = None
    updated_by_name: Optional[str] = None


class PayWeightsPreviewOut(BaseModel):
    cut_percent: int
    weights: List[PayWeightOut]
    plan_shares: List[PlanShareOut]


class CatalogueAdminOut(BaseModel):
    plans: List[PlanAdminOut]
    addons: List[AddonAdminOut]
    discounts: DiscountsAdminOut
    tasks: List[TaskAdminOut]
    conditions: List[ConditionAdminOut]
    pay: PayWeightsAdminOut
    max_term_months: int


def as_dict(model: BaseModel) -> Dict[str, Any]:
    return model.model_dump()
