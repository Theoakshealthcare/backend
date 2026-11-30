"""Care packages: the price of an order, in integer kobo (pure, no database, no rounding).

    monthly_total = monthly package price + the sum of the add-ons' monthly prices
    subtotal      = monthly_total x term_months
    discount      = the flat amount of the tier with the largest ``min_months`` not above the term (0 if none),
                    capped at the subtotal
    total         = subtotal - discount

Every price in the Care Services Document is per month. The discount is a flat amount per ORDER ("N5,000 for three months
upfront"), taken once off the whole order including add-ons, not per month. Everything is whole kobo, so there is nothing to
round and ``total = subtotal - discount`` always holds exactly (docs/plans/2026-11-30-care-packages.md section 6).
"""

from dataclasses import dataclass
from typing import Iterable, Optional, Sequence, Tuple


class PricingError(ValueError):
    """The inputs cannot be priced. ``code`` is stable (``invalid_term`` or ``invalid_amount``)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class DiscountTier:
    min_months: int
    discount_kobo: int


@dataclass(frozen=True)
class PackagePrice:
    term_months: int
    monthly_package_kobo: int
    monthly_addons_kobo: int
    monthly_total_kobo: int
    subtotal_kobo: int
    discount_kobo: int
    total_kobo: int


def _whole(value: object, name: str, minimum: int = 0) -> int:
    # bool is an int in Python; a float would round silently. Neither is money.
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise PricingError("invalid_amount", f"{name} must be a whole number of kobo, at least {minimum}")
    return value


def discount_for_term(term_months: int, tiers: Iterable[DiscountTier]) -> int:
    """The flat discount for ``term_months``: the tier with the largest ``min_months`` not above it, else 0."""
    best: Optional[DiscountTier] = None
    for tier in tiers:
        if tier.min_months <= term_months and (best is None or tier.min_months > best.min_months):
            best = tier
    return best.discount_kobo if best is not None else 0


def price_package(
    *,
    monthly_package_kobo: int,
    addon_monthly_kobos: Sequence[int] = (),
    term_months: int,
    discount_tiers: Iterable[DiscountTier] = (),
    max_term_months: int = 12,
) -> PackagePrice:
    if isinstance(term_months, bool) or not isinstance(term_months, int) or not 1 <= term_months <= max_term_months:
        raise PricingError("invalid_term", f"term_months must be a whole number from 1 to {max_term_months}")
    package = _whole(monthly_package_kobo, "monthly_package_kobo", 1)
    addons = sum(_whole(a, "add-on price", 1) for a in addon_monthly_kobos)
    tiers: Tuple[DiscountTier, ...] = tuple(tiers_checked(discount_tiers))
    monthly_total = package + addons
    subtotal = monthly_total * term_months
    discount = min(discount_for_term(term_months, tiers), subtotal)
    return PackagePrice(
        term_months=term_months, monthly_package_kobo=package, monthly_addons_kobo=addons,
        monthly_total_kobo=monthly_total, subtotal_kobo=subtotal, discount_kobo=discount, total_kobo=subtotal - discount)


def tiers_checked(tiers: Iterable[DiscountTier]) -> Iterable[DiscountTier]:
    for tier in tiers:
        _whole(tier.min_months, "min_months", 1)
        _whole(tier.discount_kobo, "discount_kobo", 0)
        yield tier
