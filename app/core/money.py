from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Optional


def to_kobo(amount_naira: Any) -> int:
    """Naira -> integer kobo, rounded half-up.

    The single conversion used both when we ask Paystack to charge (initialize) and when we
    compare what Paystack says was paid (settlement), so the two can never disagree.
    Goes through str() so float noise (0.1 + 0.2) doesn't shift the result.
    """
    return int((Decimal(str(amount_naira)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def to_kobo_or_none(amount_naira: Any) -> Optional[int]:
    if amount_naira is None:
        return None
    try:
        return to_kobo(amount_naira)
    except Exception:
        return None


def kobo_to_naira(kobo: int) -> Decimal:
    """Integer kobo -> naira as an exact 2dp Decimal. Display/serialisation only.

    Never feed the result back into arithmetic that gets stored; money stays in integer kobo.
    """
    return (Decimal(int(kobo)) / 100).quantize(Decimal("0.01"))


def naira_text(kobo: int) -> str:
    """'₦180,000' (or '₦180,000.50', '-₦500'): money as people read it, in admin messages and notes. Never raw kobo (ADM-15, ADM2-08)."""
    sign = "-" if int(kobo) < 0 else ""
    whole, rest = divmod(abs(int(kobo)), 100)
    return f"{sign}\u20a6{whole:,}" + (f".{rest:02d}" if rest else "")
