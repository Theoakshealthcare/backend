"""Care packages for the patient app (slice 1): the catalogue and a quote. Read-only; there is no order or payment yet.

Both need a signed-in app user (like ``GET /booking/services``). Every amount is integer kobo, every plan price is per month.
``POST /packages/quote`` is a POST only because the selection is a list; it changes nothing (like ``POST /booking/preview``).
"""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import get_current_user, get_db
from app.db.models.user import User
from app.schemas.care_package import CatalogueOut, QuoteIn, QuoteOut
from app.services import care_packages

router = APIRouter()


@router.get("/catalogue", response_model=CatalogueOut, summary="Care packages on offer: plans, tasks, conditions, add-ons, discounts")
def get_catalogue(_user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> Any:
    """The three package families with their tiers (monthly prices in kobo), the carer and nurse task lists, the common
    conditions, the monthly add-ons, the upfront-term discounts and the VIP WhatsApp contact. The app never sends a provider
    category: the server derives the family from the tasks and conditions (`POST /packages/quote`)."""
    return care_packages.catalogue(db)


@router.post(
    "/quote", response_model=QuoteOut, summary="Which package fits this selection, and what it costs",
    responses={422: {"description": "detail.code: no_tasks_selected, unknown_task, unknown_condition, unknown_addon, "
                                    "addon_not_available, tier_unavailable, package_unavailable, invalid_term"}})
def post_quote(body: QuoteIn, _user: User = Depends(get_current_user), db: Session = Depends(get_db)) -> Any:
    """The server picks the family from the tasks and conditions, then prices every tier of it for the term and add-ons
    (and returns the one in `tier` as `selected`). The discount is a flat amount per order for paying 3, 6 or 9+ months upfront."""
    try:
        return care_packages.quote(
            db, task_codes=body.task_codes, condition_codes=body.condition_codes, term_months=body.term_months,
            addon_codes=body.addon_codes, tier=body.tier)
    except care_packages.QuoteError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail={"code": exc.code, "message": exc.message})
