"""Admin: edit the care package catalogue and the provider pay weights (``/admin/packages/...``, slice 2).

Reading needs ``bookings.read`` (the same people who read bookings and the Prices page); changing needs ``pricing.write`` (the
permission that guards every other price: the pricing settings and the service catalogue). Every change is audited, carries a
reason where it is money, needs the ``version`` the admin was shown (409 ``stale_version`` otherwise) and never reaches an order
that already exists: an order keeps the price and pay shares it was sold with.
"""

from typing import Any, Callable, Dict
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from app.schemas.care_package_admin import (
    AddonAdminOut, AddonWrite, CatalogueAdminOut, ConditionAdminOut, ConditionWrite, DiscountsAdminOut, DiscountsWrite,
    PayWeightsAdminOut, PayWeightsPreviewIn, PayWeightsPreviewOut, PayWeightsWrite, PlanAdminOut, PlanWrite, TaskAdminOut, TaskWrite)
from app.services import care_package_catalogue_admin as svc

router = APIRouter()

_ERRORS = {
    404: {"description": "detail.code not_found"},
    409: {"description": "detail.code stale_version: somebody changed it after you opened it (detail.current_version)"},
    422: {"description": "Invalid body, or detail.code one of price_order, discount_order, duplicate_discount_months, "
                         "discount_beyond_term, last_enabled_task, weights_incomplete"},
}


def _run(call: Callable[[], Dict[str, Any]]) -> Dict[str, Any]:
    try:
        return call()
    except svc.CatalogueError as exc:
        raise HTTPException(exc.status_code, detail=exc.detail())


@router.get("/catalogue", response_model=CatalogueAdminOut, summary="Everything an admin can edit, with its versions")
def get_catalogue(db: Session = Depends(get_db), _admin: AdminUser = Depends(require_permission("bookings.read"))) -> Any:
    return svc.catalogue(db)


@router.put("/plans/{plan_id}", response_model=PlanAdminOut, responses=_ERRORS, summary="Edit one plan's price, name and on/off")
def put_plan(plan_id: UUID, body: PlanWrite, request: Request, db: Session = Depends(get_db),
             admin: AdminUser = Depends(require_permission("pricing.write"))) -> Any:
    """Replaces the editable fields. What the plan contains is not editable here. Same body twice: no second audit row."""
    return _run(lambda: svc.update_plan(db, admin, plan_id, body, request))


@router.put("/addons/{code}", response_model=AddonAdminOut, responses=_ERRORS, summary="Edit one add-on")
def put_addon(code: str, body: AddonWrite, request: Request, db: Session = Depends(get_db),
              admin: AdminUser = Depends(require_permission("pricing.write"))) -> Any:
    return _run(lambda: svc.update_addon(db, admin, code, body, request))


@router.put("/discounts", response_model=DiscountsAdminOut, responses=_ERRORS, summary="Replace the upfront-payment discount steps")
def put_discounts(body: DiscountsWrite, request: Request, db: Session = Depends(get_db),
                  admin: AdminUser = Depends(require_permission("pricing.write"))) -> Any:
    """The whole ladder at once. The largest step not above the term applies; each is a flat amount off the whole order."""
    return _run(lambda: svc.update_discounts(db, admin, body, request))


@router.put("/tasks/{code}", response_model=TaskAdminOut, responses=_ERRORS, summary="Edit one task patients can choose")
def put_task(code: str, body: TaskWrite, request: Request, db: Session = Depends(get_db),
             admin: AdminUser = Depends(require_permission("pricing.write"))) -> Any:
    return _run(lambda: svc.update_task(db, admin, code, body, request))


@router.put("/conditions/{code}", response_model=ConditionAdminOut, responses=_ERRORS, summary="Edit one condition patients can choose")
def put_condition(code: str, body: ConditionWrite, request: Request, db: Session = Depends(get_db),
                  admin: AdminUser = Depends(require_permission("pricing.write"))) -> Any:
    return _run(lambda: svc.update_condition(db, admin, code, body, request))


@router.put("/pay-weights", response_model=PayWeightsAdminOut, responses=_ERRORS, summary="Replace the five provider pay weights")
def put_pay_weights(body: PayWeightsWrite, request: Request, db: Session = Depends(get_db),
                    admin: AdminUser = Depends(require_permission("pricing.write"))) -> Any:
    """All five at once. Applies to NEW orders only: an order keeps the weights it was priced with."""
    return _run(lambda: svc.update_pay_weights(db, admin, body, request))


@router.post("/pay-weights/preview", response_model=PayWeightsPreviewOut, responses=_ERRORS,
             summary="What proposed weights would pay each provider (changes nothing)")
def preview_pay_weights(body: PayWeightsPreviewIn, db: Session = Depends(get_db),
                        _admin: AdminUser = Depends(require_permission("bookings.read"))) -> Any:
    return _run(lambda: svc.preview_pay_weights(db, body.weights))
