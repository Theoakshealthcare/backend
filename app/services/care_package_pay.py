"""Care packages: what each provider of one package month is paid (design section 8). Pure: integers and exact fractions only,
no database, no clock, no float anywhere.

    pool        = floor(monthly_package_price x (100 - cut_percent) / 100)
    share(unit) = floor(pool x weight(kind of unit) / sum of the weights of every unit)
    platform    = monthly_package_price - sum(shares)          (the cut plus every rounding remainder)
    add-on visit = floor(addon_monthly_price x (100 - cut_percent) / 100)   (paid in full to that visit's provider)

Every share is floored to a whole kobo, so providers are never paid more than the pool and ``sum(shares) <= pool <= price``.
The order snapshots the result (``pay_terms``) when it is created: a later change of the cut or a weight never touches an order
already sold. Nothing here pays anyone; crediting is a later slice.
"""

from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List, Mapping, Sequence, Tuple

# Every kind that can hold a unit of a package month: the two provider slots and the specialist visit kinds.
PAY_KINDS = ("carer", "nurse", "nutritionist", "physiotherapist", "doctor")
UNIT_SLOT, UNIT_VISIT = "slot", "visit"


class PayError(ValueError):
    """The inputs cannot be split (a bad cut, a missing or non-positive weight, no unit)."""


@dataclass(frozen=True)
class MonthSplit:
    pool_kobo: int
    units: List[Dict[str, Any]]  # [{"unit": "slot"|"visit", "kind", "ordinal", "weight", "provider_pay_kobo"}]
    platform_kobo: int


def _whole(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise PayError(f"{name} must be a whole number of kobo")
    return value


def _check_cut(cut_percent: Any) -> int:
    cut = _whole(cut_percent, "cut_percent")
    if not 0 <= cut <= 100:
        raise PayError("cut_percent must be 0 to 100")
    return cut


def weight_of(value: Any) -> Decimal:
    """A weight as an exact decimal, from a Decimal or its string (never a float)."""
    if isinstance(value, float) or isinstance(value, bool):
        raise PayError("a weight must be a decimal or a string, not a float")
    weight = Decimal(str(value))
    if not weight.is_finite() or weight <= 0:
        raise PayError("a weight must be greater than zero")
    return weight


def after_cut(price_kobo: int, cut_percent: int) -> int:
    """``price x (100 - cut) / 100`` floored to a whole kobo."""
    price = _whole(price_kobo, "price")
    if price < 0:
        raise PayError("price must not be negative")
    return price * (100 - _check_cut(cut_percent)) // 100


def addon_visit_pay(addon_monthly_kobo: int, cut_percent: int) -> int:
    """What the provider of an add-on visit is paid for one month's visit: the add-on price after the cut, in full."""
    return after_cut(addon_monthly_kobo, cut_percent)


def split_month(monthly_package_kobo: int, cut_percent: int, units: Sequence[Tuple[str, str]],
                weights: Mapping[str, Any]) -> MonthSplit:
    """Split one package month. ``units`` is ``[(unit, kind), ...]`` in a stable order: every provider slot, then every plan
    specialist visit (add-on visits are NOT units). Each unit of the same kind gets its own ordinal (1, 2, ...)."""
    if not units:
        raise PayError("a package month needs at least one unit")
    pool = after_cut(monthly_package_kobo, cut_percent)
    chosen = []
    for unit, kind in units:
        if unit not in (UNIT_SLOT, UNIT_VISIT) or kind not in PAY_KINDS:
            raise PayError(f"unknown unit {unit}/{kind}")
        if kind not in weights:
            raise PayError(f"no weight for {kind}")
        chosen.append((unit, kind, weight_of(weights[kind])))
    total_weight = sum((Fraction(w) for _u, _k, w in chosen), Fraction(0))
    seen: Dict[Tuple[str, str], int] = {}
    out = []
    paid = 0
    for unit, kind, weight in chosen:
        seen[(unit, kind)] = seen.get((unit, kind), 0) + 1
        share = int(Fraction(pool) * Fraction(weight) / total_weight)  # a Fraction truncates toward zero: the floor of a positive
        paid += share
        out.append({"unit": unit, "kind": kind, "ordinal": seen[(unit, kind)], "weight": str(weight), "provider_pay_kobo": share})
    return MonthSplit(pool_kobo=pool, units=out, platform_kobo=_whole(monthly_package_kobo, "price") - paid)
