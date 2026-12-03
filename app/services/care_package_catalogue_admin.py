"""Admin editing of the care package catalogue and the provider pay weights (slice 2).

What an admin may change is what is DATA: prices, names, on/off, order, the add-on families, the discount ladder, the task and
condition lists, the pay weights. What a plan CONTAINS (``provider_slots``, ``monthly_visits``) drives staffing and stays a
migration. Every write:

* needs the ``version`` of what the admin looked at (a hash of the editable fields), else a 409 ``stale_version``;
* is idempotent: the same state again changes nothing and writes no second audit row (a retry after a timeout is safe);
* locks the rows it reads, so two admins cannot interleave;
* writes one ``admin_audit_log`` row (before, after, reason) in the same transaction as the change.

An order stores its own price snapshot (``plan_snapshot``, the totals, ``pay_terms``), so nothing here reaches an order that
already exists: a price or weight edit applies to the next quote and the next order only.
"""

import hashlib
import itertools
import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple
from uuid import UUID

from fastapi import Request
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.admin import AdminUser
from app.db.models.care_package import (
    CarePackageAddon, CarePackageCondition, CarePackagePlan, CarePackageTask, CarePackageTermDiscount)
from app.db.models.care_package_order import CarePackagePayWeight
from app.schemas.care_package_admin import (
    AddonWrite, ConditionWrite, DiscountsWrite, PayWeightsWrite, PlanWrite, TaskWrite)
from app.services import booking_policy, care_package_pay
from app.services.audit import AuditService
from app.services.care_package_orders import _units
from app.services.care_packages import FAMILY_ORDER, VISIT_LABELS, plan_summary

logger = logging.getLogger(__name__)

TIER_ORDER = ("basic", "gold", "premium")
PAY_LABELS = {"carer": "Carer", "nurse": "Nurse", **{k: VISIT_LABELS[k] for k in ("nutritionist", "physiotherapist", "doctor")}}


class CatalogueError(Exception):
    """A refused edit. Answered with ``detail = {code, message, ...extra}``; ``code`` is stable."""

    def __init__(self, status_code: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status_code, self.code, self.message, self.extra = status_code, code, message, extra

    def detail(self) -> Dict[str, Any]:
        return {"code": self.code, "message": self.message, **self.extra}


def naira(kobo: int) -> str:
    """'₦180,000' (or '₦180,000.50'): the sign the console shows everywhere else (ADM-15; it was 'N180,000')."""
    whole, rest = divmod(int(kobo), 100)
    return f"\u20a6{whole:,}" + (f".{rest:02d}" if rest else "")


def version_of(snapshot: Any) -> str:
    """The version of an editable state: a hash of its content, so the same state is always the same version."""
    raw = json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def _stale(current: str) -> CatalogueError:
    return CatalogueError(409, "stale_version", "Somebody changed this after you opened it. Reload it and make your change again.",
                          current_version=current)


def _not_found(what: str) -> CatalogueError:
    return CatalogueError(404, "not_found", f"{what} not found.")


def _names(db: Session, ids: Iterable[Optional[UUID]]) -> Dict[UUID, str]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return {a.id: a.full_name for a in db.query(AdminUser).filter(AdminUser.id.in_(wanted))}


def _w3(value: Any) -> str:
    return f"{Decimal(str(value)):.3f}"


# --- snapshots (the editable fields; also the audit before/after) -----------------------------------------------------------
def plan_snapshot(r: CarePackagePlan) -> Dict[str, Any]:
    return {"display_name": r.display_name, "description": r.description, "monthly_price_kobo": r.monthly_price_kobo,
            "enabled": bool(r.enabled), "sort_order": r.sort_order}


def addon_snapshot(r: CarePackageAddon) -> Dict[str, Any]:
    return {"display_name": r.display_name, "description": r.description, "monthly_price_kobo": r.monthly_price_kobo,
            "families": [f for f in FAMILY_ORDER if f in r.families], "enabled": bool(r.enabled), "sort_order": r.sort_order}


def task_snapshot(r: CarePackageTask) -> Dict[str, Any]:
    return {"label": r.label, "enabled": bool(r.enabled), "sort_order": r.sort_order}


def condition_snapshot(r: CarePackageCondition) -> Dict[str, Any]:
    return {"label": r.label, "triggers_combo": bool(r.triggers_combo), "enabled": bool(r.enabled), "sort_order": r.sort_order}


def ladder_snapshot(rows: Sequence[CarePackageTermDiscount]) -> Dict[str, Any]:
    return {"tiers": [{"min_months": r.min_months, "discount_kobo": r.discount_kobo} for r in sorted(rows, key=lambda r: r.min_months)]}


def weights_snapshot(rows: Sequence[CarePackagePayWeight]) -> Dict[str, Any]:
    return {"weights": {r.kind: _w3(r.weight) for r in sorted(rows, key=lambda r: r.kind)}}


# --- reads ----------------------------------------------------------------------------------------------------------------
def _stamp(row: Any, snapshot: Dict[str, Any], names: Dict[UUID, str]) -> Dict[str, Any]:
    return {"version": version_of(snapshot), "updated_at": row.updated_at, "updated_by_name": names.get(row.updated_by)}


def _plans(db: Session) -> List[CarePackagePlan]:
    plans = db.query(CarePackagePlan).all()
    return sorted(plans, key=lambda p: (FAMILY_ORDER.index(p.family), TIER_ORDER.index(p.tier)))


def plan_out(row: CarePackagePlan, names: Dict[UUID, str]) -> Dict[str, Any]:
    return {"id": str(row.id), "family": row.family, "tier": row.tier, **plan_snapshot(row), "summary": plan_summary(row),
            **_stamp(row, plan_snapshot(row), names)}


def addon_out(row: CarePackageAddon, names: Dict[UUID, str]) -> Dict[str, Any]:
    return {"code": row.code, "visit_kind": row.visit_kind, **addon_snapshot(row), **_stamp(row, addon_snapshot(row), names)}


def task_out(row: CarePackageTask, names: Dict[UUID, str]) -> Dict[str, Any]:
    return {"code": row.code, "category": row.category, **task_snapshot(row), **_stamp(row, task_snapshot(row), names)}


def condition_out(row: CarePackageCondition, names: Dict[UUID, str]) -> Dict[str, Any]:
    return {"code": row.code, **condition_snapshot(row), **_stamp(row, condition_snapshot(row), names)}


def discounts_out(rows: Sequence[CarePackageTermDiscount], names: Dict[UUID, str]) -> Dict[str, Any]:
    snap = ladder_snapshot(rows)
    newest = max(rows, key=lambda r: r.updated_at, default=None)
    return {"version": version_of(snap), "tiers": snap["tiers"], "updated_at": newest.updated_at if newest else None,
            "updated_by_name": names.get(newest.updated_by) if newest else None,
            "max_term_months": settings.CARE_PACKAGE_MAX_TERM_MONTHS}


def cut_percent(db: Session) -> int:
    return 100 - booking_policy.current(db).caregiver_visit_share_percent


def plan_shares(db: Session, weights: Dict[str, Any], cut: int) -> List[Dict[str, Any]]:
    """What one package month pays each kind of provider, for every plan, under ``weights`` (the stored ones, or a proposal). One
    row per plan, or per choice for an either/or plan. Uses the same split and the same unit list an order is priced with."""
    out: List[Dict[str, Any]] = []
    for plan in _plans(db):
        either = [e for e in plan.monthly_visits if len(e["kinds"]) > 1]
        for picks in itertools.product(*[e["kinds"] for e in either]):
            resolved = [{"kinds": list(e["kinds"]), "kind": k} for e, k in zip(either, picks)]
            split = care_package_pay.split_month(plan.monthly_price_kobo, cut, _units(plan, resolved), weights)
            grouped: Dict[str, Dict[str, Any]] = {}
            for unit in split.units:
                g = grouped.setdefault(unit["kind"], {"kind": unit["kind"], "label": PAY_LABELS[unit["kind"]], "count": 0,
                                                      "each_kobo": unit["provider_pay_kobo"]})
                g["count"] += 1
            out.append({"plan_id": str(plan.id), "display_name": plan.display_name, "monthly_price_kobo": plan.monthly_price_kobo,
                        "choice": " or ".join(PAY_LABELS[k] for k in picks) if picks else None,
                        "pool_kobo": split.pool_kobo, "platform_kobo": split.platform_kobo, "shares": list(grouped.values())})
    return out


def weights_out(db: Session, rows: Sequence[CarePackagePayWeight], names: Dict[UUID, str]) -> Dict[str, Any]:
    snap = weights_snapshot(rows)
    newest = max(rows, key=lambda r: r.updated_at, default=None)
    cut = cut_percent(db)
    return {"version": version_of(snap), "weights": _weight_list(snap["weights"]), "cut_percent": cut,
            "plan_shares": plan_shares(db, snap["weights"], cut),
            "updated_at": newest.updated_at if newest else None,
            "updated_by_name": names.get(newest.updated_by) if newest else None}


def _weight_list(weights: Dict[str, Any]) -> List[Dict[str, str]]:
    return [{"kind": k, "label": PAY_LABELS[k], "weight": _w3(weights[k])} for k in care_package_pay.PAY_KINDS if k in weights]


def catalogue(db: Session) -> Dict[str, Any]:
    plans = _plans(db)
    addons = db.query(CarePackageAddon).order_by(CarePackageAddon.sort_order, CarePackageAddon.code).all()
    tiers = db.query(CarePackageTermDiscount).order_by(CarePackageTermDiscount.min_months).all()
    tasks = db.query(CarePackageTask).order_by(CarePackageTask.category, CarePackageTask.sort_order, CarePackageTask.code).all()
    conditions = db.query(CarePackageCondition).order_by(CarePackageCondition.sort_order, CarePackageCondition.code).all()
    weights = db.query(CarePackagePayWeight).all()
    names = _names(db, [r.updated_by for r in (*plans, *addons, *tiers, *tasks, *conditions, *weights)])
    return {"plans": [plan_out(r, names) for r in plans], "addons": [addon_out(r, names) for r in addons],
            "discounts": discounts_out(tiers, names), "tasks": [task_out(r, names) for r in tasks],
            "conditions": [condition_out(r, names) for r in conditions], "pay": weights_out(db, weights, names),
            "max_term_months": settings.CARE_PACKAGE_MAX_TERM_MONTHS}


# --- writes ---------------------------------------------------------------------------------------------------------------
def _finish(db: Session, admin: AdminUser, request: Optional[Request], *, action: str, entity_type: str, entity_id: Any,
            before: Dict[str, Any], after: Dict[str, Any], reason: Optional[str]) -> None:
    AuditService(db).record(admin_user_id=admin.id, action=action, entity_type=entity_type, entity_id=entity_id,
                            before=before, after=after, reason=reason, request=request)
    db.commit()
    logger.info("care package catalogue: %s %s changed by admin %s", entity_type, entity_id, admin.id)


def _unchanged(db: Session) -> None:
    db.rollback()  # release the row locks: nothing to write


def _price_pairs(prices: Dict[Tuple[str, str], int], names: Dict[Tuple[str, str], str], edited: Tuple[str, str]) -> None:
    """A higher tier costs more, and at each tier carers < nurses < combo (the combo has both). Only the pairs the edited plan is
    part of are checked, so an old inconsistency elsewhere never blocks an unrelated edit."""
    family, tier = edited
    pairs: List[Tuple[Tuple[str, str], Tuple[str, str]]] = []  # (cheaper, dearer)
    t = TIER_ORDER.index(tier)
    f = FAMILY_ORDER.index(family)
    if t > 0:
        pairs.append(((family, TIER_ORDER[t - 1]), edited))
    if t < len(TIER_ORDER) - 1:
        pairs.append((edited, (family, TIER_ORDER[t + 1])))
    if f > 0:
        pairs.append(((FAMILY_ORDER[f - 1], tier), edited))
    if f < len(FAMILY_ORDER) - 1:
        pairs.append((edited, (FAMILY_ORDER[f + 1], tier)))
    for low, high in pairs:
        if low in prices and high in prices and prices[high] <= prices[low]:
            raise CatalogueError(
                422, "price_order",
                f"{names[high]} must cost more than {names[low]} ({naira(prices[low])} a month). "
                f"A higher tier costs more, and at the same tier Carers cost less than Nurses and Nurses less than the Combo.",
                dearer=names[high], cheaper=names[low])


def update_plan(db: Session, admin: AdminUser, plan_id: UUID, body: PlanWrite, request: Optional[Request] = None) -> Dict[str, Any]:
    if db.get(CarePackagePlan, plan_id) is None:
        raise _not_found("Plan")
    # 9 rows, one lock order. populate_existing: the row read above sits in the session, and a lock that returns a newer committed
    # row must overwrite it, or the version check below would judge the stale copy.
    rows = db.query(CarePackagePlan).order_by(CarePackagePlan.id).populate_existing().with_for_update().all()
    row = next(r for r in rows if r.id == plan_id)
    before = plan_snapshot(row)
    wanted = {"display_name": body.display_name, "description": body.description, "monthly_price_kobo": body.monthly_price_kobo,
              "enabled": body.enabled, "sort_order": body.sort_order}
    if wanted == before:
        _unchanged(db)
        return plan_out(db.get(CarePackagePlan, plan_id), _names(db, [row.updated_by]))
    if body.version != version_of(before):
        db.rollback()
        raise _stale(version_of(before))
    prices = {(r.family, r.tier): (body.monthly_price_kobo if r.id == plan_id else r.monthly_price_kobo) for r in rows}
    labels = {(r.family, r.tier): (body.display_name if r.id == plan_id else r.display_name) for r in rows}
    try:
        _price_pairs(prices, labels, (row.family, row.tier))
    except CatalogueError:
        db.rollback()
        raise
    for field, value in wanted.items():
        setattr(row, field, value)
    row.updated_at, row.updated_by = datetime.utcnow(), admin.id
    _finish(db, admin, request, action="care_package.plan.update", entity_type="care_package_plan", entity_id=row.id,
            before={"family": row.family, "tier": row.tier, **before}, after={"family": row.family, "tier": row.tier, **wanted},
            reason=body.reason)
    db.refresh(row)
    return plan_out(row, _names(db, [row.updated_by]))


def update_addon(db: Session, admin: AdminUser, code: str, body: AddonWrite, request: Optional[Request] = None) -> Dict[str, Any]:
    row = db.query(CarePackageAddon).filter(CarePackageAddon.code == code).with_for_update().first()
    if row is None:
        raise _not_found("Add-on")
    before = addon_snapshot(row)
    wanted = {"display_name": body.display_name, "description": body.description, "monthly_price_kobo": body.monthly_price_kobo,
              "families": list(body.families), "enabled": body.enabled, "sort_order": body.sort_order}
    if wanted == before:
        _unchanged(db)
        return addon_out(db.query(CarePackageAddon).filter(CarePackageAddon.code == code).one(), _names(db, [row.updated_by]))
    if body.version != version_of(before):
        db.rollback()
        raise _stale(version_of(before))
    for field, value in wanted.items():
        setattr(row, field, value)
    row.updated_at, row.updated_by = datetime.utcnow(), admin.id
    _finish(db, admin, request, action="care_package.addon.update", entity_type="care_package_addon", entity_id=code,
            before={"code": code, **before}, after={"code": code, **wanted}, reason=body.reason)
    db.refresh(row)
    return addon_out(row, _names(db, [row.updated_by]))


def update_discounts(db: Session, admin: AdminUser, body: DiscountsWrite, request: Optional[Request] = None) -> Dict[str, Any]:
    # A ladder is replaced as a whole and rows may be added or removed, so a row lock cannot serialise two admins: lock a name.
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('care_package_term_discounts'))"))
    rows = db.query(CarePackageTermDiscount).order_by(CarePackageTermDiscount.min_months).all()
    before = ladder_snapshot(rows)
    tiers = sorted(({"min_months": t.min_months, "discount_kobo": t.discount_kobo} for t in body.tiers), key=lambda t: t["min_months"])
    wanted = {"tiers": tiers}
    if wanted == before:
        _unchanged(db)
        return discounts_out(db.query(CarePackageTermDiscount).all(), _names(db, [r.updated_by for r in rows]))
    if body.version != version_of(before):
        db.rollback()
        raise _stale(version_of(before))
    months = [t["min_months"] for t in tiers]
    if len(set(months)) != len(months):
        db.rollback()
        raise CatalogueError(422, "duplicate_discount_months", "Two discount steps start at the same number of months.")
    over = [m for m in months if m > settings.CARE_PACKAGE_MAX_TERM_MONTHS]
    if over:
        db.rollback()
        raise CatalogueError(422, "discount_beyond_term", f"No package can be bought for {over[0]} months (the most is "
                                                          f"{settings.CARE_PACKAGE_MAX_TERM_MONTHS}), so a discount cannot start there.")
    for low, high in zip(tiers, tiers[1:]):
        if high["discount_kobo"] < low["discount_kobo"]:
            db.rollback()
            raise CatalogueError(422, "discount_order", f"The discount for {high['min_months']} months ({naira(high['discount_kobo'])}) "
                                                        f"must not be smaller than the one for {low['min_months']} months ({naira(low['discount_kobo'])}).")
    by_months = {r.min_months: r for r in rows}
    now = datetime.utcnow()
    for tier in tiers:
        row = by_months.pop(tier["min_months"], None)
        if row is None:
            db.add(CarePackageTermDiscount(min_months=tier["min_months"], discount_kobo=tier["discount_kobo"], updated_by=admin.id))
        elif row.discount_kobo != tier["discount_kobo"]:
            row.discount_kobo, row.updated_at, row.updated_by = tier["discount_kobo"], now, admin.id
    for gone in by_months.values():
        db.delete(gone)
    db.flush()
    _finish(db, admin, request, action="care_package.discounts.update", entity_type="care_package_term_discounts",
            entity_id="ladder", before=before, after=wanted, reason=body.reason)
    fresh = db.query(CarePackageTermDiscount).order_by(CarePackageTermDiscount.min_months).all()
    return discounts_out(fresh, _names(db, [r.updated_by for r in fresh]))


def update_task(db: Session, admin: AdminUser, code: str, body: TaskWrite, request: Optional[Request] = None) -> Dict[str, Any]:
    row = db.query(CarePackageTask).filter(CarePackageTask.code == code).first()
    if row is None:
        raise _not_found("Task")
    # Lock the whole category (stable order) so two admins cannot each switch off "the other" last task.
    siblings = (db.query(CarePackageTask).filter(CarePackageTask.category == row.category)
                .order_by(CarePackageTask.id).populate_existing().with_for_update().all())
    row = next(r for r in siblings if r.code == code)
    before = task_snapshot(row)
    wanted = {"label": body.label, "enabled": body.enabled, "sort_order": body.sort_order}
    if wanted == before:
        _unchanged(db)
        return task_out(db.query(CarePackageTask).filter(CarePackageTask.code == code).one(), _names(db, [row.updated_by]))
    if body.version != version_of(before):
        db.rollback()
        raise _stale(version_of(before))
    if before["enabled"] and not body.enabled and not any(r.enabled for r in siblings if r.code != code):
        db.rollback()
        raise CatalogueError(422, "last_enabled_task", f"At least one {row.category} task must stay on, or patients cannot "
                                                       f"choose a package. Turn on another {row.category} task first.")
    for field, value in wanted.items():
        setattr(row, field, value)
    row.updated_at, row.updated_by = datetime.utcnow(), admin.id
    _finish(db, admin, request, action="care_package.task.update", entity_type="care_package_task", entity_id=code,
            before={"code": code, "category": row.category, **before}, after={"code": code, "category": row.category, **wanted},
            reason=body.reason)
    db.refresh(row)
    return task_out(row, _names(db, [row.updated_by]))


def update_condition(db: Session, admin: AdminUser, code: str, body: ConditionWrite, request: Optional[Request] = None) -> Dict[str, Any]:
    row = db.query(CarePackageCondition).filter(CarePackageCondition.code == code).with_for_update().first()
    if row is None:
        raise _not_found("Condition")
    before = condition_snapshot(row)
    wanted = {"label": body.label, "triggers_combo": body.triggers_combo, "enabled": body.enabled, "sort_order": body.sort_order}
    if wanted == before:
        _unchanged(db)
        return condition_out(db.query(CarePackageCondition).filter(CarePackageCondition.code == code).one(), _names(db, [row.updated_by]))
    if body.version != version_of(before):
        db.rollback()
        raise _stale(version_of(before))
    for field, value in wanted.items():
        setattr(row, field, value)
    row.updated_at, row.updated_by = datetime.utcnow(), admin.id
    _finish(db, admin, request, action="care_package.condition.update", entity_type="care_package_condition", entity_id=code,
            before={"code": code, **before}, after={"code": code, **wanted}, reason=body.reason)
    db.refresh(row)
    return condition_out(row, _names(db, [row.updated_by]))


def _check_weight_set(weights: Dict[str, Decimal]) -> Dict[str, str]:
    kinds = set(care_package_pay.PAY_KINDS)
    if set(weights) != kinds:
        missing, extra = sorted(kinds - set(weights)), sorted(set(weights) - kinds)
        parts = ([f"missing: {', '.join(missing)}"] if missing else []) + ([f"unknown: {', '.join(extra)}"] if extra else [])
        raise CatalogueError(422, "weights_incomplete", "Send a weight for every kind of provider (" + "; ".join(parts) + ").")
    return {kind: _w3(weights[kind]) for kind in care_package_pay.PAY_KINDS}


def preview_pay_weights(db: Session, weights: Dict[str, Decimal]) -> Dict[str, Any]:
    """What the proposed weights would pay, per plan, beside nothing stored: a pure read."""
    proposed = _check_weight_set(weights)
    cut = cut_percent(db)
    return {"cut_percent": cut, "weights": _weight_list(proposed), "plan_shares": plan_shares(db, proposed, cut)}


def update_pay_weights(db: Session, admin: AdminUser, body: PayWeightsWrite, request: Optional[Request] = None) -> Dict[str, Any]:
    rows = db.query(CarePackagePayWeight).order_by(CarePackagePayWeight.kind).with_for_update().all()
    before = weights_snapshot(rows)
    wanted = {"weights": _check_weight_set(body.weights)}
    if wanted == before:
        _unchanged(db)
        fresh = db.query(CarePackagePayWeight).all()
        return weights_out(db, fresh, _names(db, [r.updated_by for r in fresh]))
    if body.version != version_of(before):
        db.rollback()
        raise _stale(version_of(before))
    now = datetime.utcnow()
    for row in rows:
        if _w3(row.weight) != wanted["weights"][row.kind]:
            row.weight, row.updated_at, row.updated_by = Decimal(wanted["weights"][row.kind]), now, admin.id
    _finish(db, admin, request, action="care_package.pay_weights.update", entity_type="care_package_pay_weights",
            entity_id="all", before=before, after=wanted, reason=body.reason)
    fresh = db.query(CarePackagePayWeight).all()
    return weights_out(db, fresh, _names(db, [r.updated_by for r in fresh]))
