"""Care packages (slice 1): read the catalogue and quote a selection. Reads only; no order, no payment.

The two pure modules do the thinking (``care_package_selection``, ``care_package_pricing``); this one loads the rows they need,
refuses what the catalogue does not offer, and shapes the answers the patient app reads.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.care_package import (
    CarePackageAddon, CarePackageCondition, CarePackagePlan, CarePackageTask, CarePackageTermDiscount)
from app.services.care_package_pricing import DiscountTier, PackagePrice, PricingError, price_package
from app.services.care_package_selection import (
    FAMILY_COMBO, Selection, SelectionCatalogue, SelectionError, SelectionRules, select_family)
from app.services.visit_days import expand

FAMILY_NAMES = {"carer": "Carers", "nurse": "Nurses", "combo": "Nurses and carers (Combo)"}
FAMILY_ORDER = ("carer", "nurse", "combo")
VIP_NAME = "Custom VIP subscription"
_PLURAL = {"carer": "carers", "nurse": "nurses"}
# Display names of the visit kinds (each is a platform service type). Dietitian and nutritionist are one type.
VISIT_LABELS = {"nutritionist": "Nutritionist / Dietitian", "physiotherapist": "Physiotherapist", "doctor": "Doctor",
                "nurse": "Nurse"}
_SHORT = {"nutritionist": "nutritionist/dietitian"}


class QuoteError(Exception):
    """A request the catalogue cannot price. Answered as 422 ``detail = {code, message}``; ``code`` is stable."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def selection_rules() -> SelectionRules:
    return SelectionRules(mixed_without_condition=settings.CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY)


def _enabled(db: Session, model):
    return db.query(model).filter(model.enabled.is_(True)).order_by(model.sort_order, model.code if hasattr(model, "code") else model.id)


def selection_catalogue(db: Session) -> SelectionCatalogue:
    return SelectionCatalogue(
        task_categories={t.code: t.category for t in _enabled(db, CarePackageTask)},
        condition_triggers={c.code: bool(c.triggers_combo) for c in _enabled(db, CarePackageCondition)})


def discount_tiers(db: Session) -> List[DiscountTier]:
    rows = db.query(CarePackageTermDiscount).order_by(CarePackageTermDiscount.min_months).all()
    return [DiscountTier(min_months=r.min_months, discount_kobo=r.discount_kobo) for r in rows]


def plans_of(db: Session, family: Optional[str] = None) -> List[CarePackagePlan]:
    query = db.query(CarePackagePlan).filter(CarePackagePlan.enabled.is_(True))
    if family is not None:
        query = query.filter(CarePackagePlan.family == family)
    return query.order_by(CarePackagePlan.sort_order, CarePackagePlan.tier).all()


def _visit_phrase(entry: Dict[str, Any]) -> str:
    kinds = " or ".join(_SHORT.get(k, k) for k in entry["kinds"])
    return f"{entry['count']} {kinds} visit{'s' if entry['count'] != 1 else ''}"


def plan_summary(plan: CarePackagePlan) -> str:
    people = " + ".join(f"{s['count']} {_PLURAL.get(s['kind'], s['kind'])}" for s in plan.provider_slots)
    visits = " + ".join(_visit_phrase(v) for v in plan.monthly_visits)
    return f"{people} + {visits} a month" if visits else people


# A Monday: the reference start the advertised day count is measured from (the owner's figure: 22 weekdays in 30 days).
_REFERENCE_MONDAY = date(2026, 1, 5)
_WEEKDAYS = [0, 1, 2, 3, 4]


def slot_minutes(slot: Dict[str, Any]) -> int:
    return int(slot.get("visit_minutes") or settings.CARE_PACKAGE_SLOT_VISIT_MINUTES)


def slot_term_days(slot: Dict[str, Any]) -> int:
    """The number of calendar days the slot's pattern runs over: the entry's own ``visit_days`` or the config term."""
    return int(slot.get("visit_days") or settings.CARE_PACKAGE_SLOT_VISIT_DAYS)


def slot_recurrence(slot: Dict[str, Any], start_date: date, start_local: str, tz: Optional[str] = None,
                    pattern: Optional[str] = None) -> Dict[str, Any]:
    """The recurrence recipe ``visit_days.expand`` reads for one slot starting on ``start_date``: the configured pattern
    (``weekdays`` is Monday to Friday, ``daily`` every day) over ``slot_term_days`` calendar days, one visit of ``slot_minutes``
    a day. Pure; ``pattern`` lets staffing build from the pattern an order was SOLD with (``plan_snapshot.slot_schedule``) instead of
    the live setting. The caller (the order's staffing) adds nothing but the booking."""
    spec: Dict[str, Any] = {
        "pattern": pattern or settings.CARE_PACKAGE_SLOT_PATTERN, "start_date": start_date.isoformat(),
        "end_date": (start_date + timedelta(days=slot_term_days(slot) - 1)).isoformat(),
        "minutes_per_day": slot_minutes(slot), "start_local": start_local}
    if spec["pattern"] == "weekdays":
        spec["weekdays"] = list(_WEEKDAYS)
    if tz:
        spec["tz"] = tz
    return spec


def slot_visit_days(slot: Dict[str, Any]) -> int:
    """How many visit days a month the slot advertises: the days the pattern selects in its term, counted from a Monday
    (30 days of ``weekdays`` is 22). A real start date can give a day or two fewer; the recipe above is what runs."""
    return len(expand(slot_recurrence(slot, _REFERENCE_MONDAY, "09:00", "UTC")))


def slot_out(slot: Dict[str, Any]) -> Dict[str, Any]:
    """One provider slot with its schedule: the owner's default (``CARE_PACKAGE_SLOT_VISIT_MINUTES`` on each day of
    ``CARE_PACKAGE_SLOT_PATTERN`` over ``CARE_PACKAGE_SLOT_VISIT_DAYS`` days), unless the plan's own entry sets
    ``visit_minutes`` / ``visit_days``."""
    return {"kind": slot["kind"], "count": slot["count"], "visit_minutes": slot_minutes(slot),
            "visit_pattern": settings.CARE_PACKAGE_SLOT_PATTERN, "visit_days_per_month": slot_visit_days(slot)}


def plan_out(plan: CarePackagePlan) -> Dict[str, Any]:
    return {
        "tier": plan.tier, "display_name": plan.display_name, "monthly_price_kobo": plan.monthly_price_kobo,
        "providers": [slot_out(s) for s in plan.provider_slots],
        "monthly_visits": [visit_out(v) for v in plan.monthly_visits],
        "summary": plan_summary(plan)}


def visit_out(entry: Dict[str, Any]) -> Dict[str, Any]:
    return {"kinds": list(entry["kinds"]), "count": entry["count"], "choose_one": len(entry["kinds"]) > 1}


def vip_block() -> Dict[str, str]:
    number = settings.CARE_PACKAGE_VIP_WHATSAPP
    return {"display_name": VIP_NAME, "whatsapp_number": number,
            "whatsapp_url": "https://wa.me/" + "".join(ch for ch in number if ch.isdigit())}


def catalogue(db: Session) -> Dict[str, Any]:
    plans = plans_of(db)
    families = []
    for family in FAMILY_ORDER:
        mine = [plan_out(p) for p in plans if p.family == family]
        if mine:  # a family with no enabled plan is not offered
            families.append({"family": family, "display_name": FAMILY_NAMES[family], "plans": mine})
    tasks = list(_enabled(db, CarePackageTask))
    return {
        "families": families,
        "tasks": {cat: [{"code": t.code, "label": t.label} for t in tasks if t.category == cat] for cat in ("carer", "nurse")},
        "conditions": [{"code": c.code, "label": c.label} for c in _enabled(db, CarePackageCondition)],
        "addons": [{"code": a.code, "display_name": a.display_name, "monthly_price_kobo": a.monthly_price_kobo,
                    "families": list(a.families)} for a in _enabled(db, CarePackageAddon)],
        "term_discounts": [{"min_months": t.min_months, "discount_kobo": t.discount_kobo} for t in discount_tiers(db)],
        "schedule_confirmed": settings.CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED,
        "visit_kinds": [{"kind": k, "label": label} for k, label in VISIT_LABELS.items()],
        "max_term_months": settings.CARE_PACKAGE_MAX_TERM_MONTHS,
        "vip": vip_block()}


@dataclass
class Quote:
    selection: Selection
    term_months: int
    addons: Sequence[CarePackageAddon]
    options: List[Dict[str, Any]]
    selected: Optional[Dict[str, Any]]


def _price_out(price: PackagePrice) -> Dict[str, int]:
    return {"term_months": price.term_months, "monthly_package_kobo": price.monthly_package_kobo,
            "monthly_addons_kobo": price.monthly_addons_kobo, "monthly_total_kobo": price.monthly_total_kobo,
            "subtotal_kobo": price.subtotal_kobo, "discount_kobo": price.discount_kobo, "total_kobo": price.total_kobo}


def quote(db: Session, *, task_codes: Sequence[str], condition_codes: Sequence[str], term_months: int,
          addon_codes: Sequence[str], tier: Optional[str]) -> Dict[str, Any]:
    try:
        selection = select_family(task_codes, condition_codes, selection_catalogue(db), selection_rules())
    except SelectionError as exc:
        raise QuoteError(exc.code, exc.message)
    plans = plans_of(db, selection.family)
    if not plans:
        raise QuoteError("package_unavailable", "This package is not available right now.")

    addons: List[CarePackageAddon] = []
    for code in dict.fromkeys(addon_codes):
        addon = db.query(CarePackageAddon).filter(CarePackageAddon.code == code, CarePackageAddon.enabled.is_(True)).first()
        if addon is None:
            raise QuoteError("unknown_addon", f"Unknown add-on: {code}")
        if selection.family not in addon.families:
            raise QuoteError("addon_not_available", f"{addon.display_name} is not available with this package.")
        addons.append(addon)
    if tier is not None and tier not in {p.tier for p in plans}:
        raise QuoteError("tier_unavailable", f"The {tier} tier is not available for this package.")

    tiers, addon_prices = discount_tiers(db), [a.monthly_price_kobo for a in addons]
    options = []
    for plan in plans:
        try:
            price = price_package(monthly_package_kobo=plan.monthly_price_kobo, addon_monthly_kobos=addon_prices,
                                  term_months=term_months, discount_tiers=tiers,
                                  max_term_months=settings.CARE_PACKAGE_MAX_TERM_MONTHS)
        except PricingError as exc:
            raise QuoteError(exc.code, exc.message)
        options.append({"tier": plan.tier, "plan": plan_out(plan), "price": _price_out(price)})
    selected = next((o for o in options if o["tier"] == tier), None)
    selected_plan = next((p for p in plans if p.tier == tier), None)
    return {
        "family": selection.family, "family_display_name": FAMILY_NAMES[selection.family],
        "selection_rule": selection.rule, "selection_message": selection.message,
        "carer_task_codes": list(selection.carer_task_codes), "nurse_task_codes": list(selection.nurse_task_codes),
        "trigger_conditions": list(selection.trigger_conditions), "term_months": term_months,
        "addons": [{"code": a.code, "display_name": a.display_name, "monthly_price_kobo": a.monthly_price_kobo} for a in addons],
        "options": [{"plan": o["plan"], "price": o["price"]} for o in options],
        "selected": {"plan": selected["plan"], "price": selected["price"]} if selected else None,
        "choices_required": ([visit_out(v) for v in selected_plan.monthly_visits if len(v["kinds"]) > 1]
                             if selected_plan else []),
        "schedule_confirmed": settings.CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED,
        "final_price_at_checkout": selection.family == FAMILY_COMBO}
