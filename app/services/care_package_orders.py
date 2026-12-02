"""Care package orders (slice 3): create one (re-priced on the server and snapshotted) and read them. Design sections 3.2, 4, 6, 8.

The rules that matter, in the order the code applies them:

* **The server prices.** The order is priced by ``care_packages.quote`` (the very function ``POST /packages/quote`` calls) with the
  live catalogue, and the result is copied onto the order. The request carries no price, patient or plan id (the schema refuses any
  extra field); ``expected_total_kobo`` is only a guard: a total the patient was shown that is no longer the server's is
  ``409 price_changed`` and nothing is created.
* **The patient is the signed-in patient.** There is no way to name another patient, so an order always belongs to (and is paid by) the
  person whose token made it; reading, paying or verifying another patient's order is a 404.
* **One order per checkout.** ``(patient, idempotency_key)`` is unique. The same key and the same request returns the first order;
  the same key with a different request is ``409 idempotency_key_reused``. Two requests racing on one key insert once (the unique
  constraint decides) and the loser reads the winner's row.
* **Pay terms are snapshotted.** The platform cut (``booking_policies``) and the pay weights are copied, and each provider unit's
  monthly pay is computed (``care_package_pay``) and stored on the order, so a later change reaches new orders only.

Nothing here pays, refunds or credits anyone, and no slot, visit or child booking is created.

**Renewal (slice 7).** A renewal is an ordinary order with ``renews_order_id`` set, made by the same ``_create`` (so it is priced, snapshotted
and paid exactly like any order) with three differences: its term starts the day after the order it renews ends (no gap, no overlap), it
can be paid until that moment and not a day longer, and its first month's positions are offered to last month's carers first
(``care_package_staffing``). ``care_package_renewal`` makes them on a cron; a patient who wants a different tier or term sends
``renews_order_id`` with the normal checkout.
"""

import calendar
import hashlib
import json
import logging
import secrets
import string
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, object_session

from app.core.config import settings
from app.core.security import decrypt, encrypt
from app.db.models.admin import AdminUser
from app.db.models.care_package import CarePackageAddon, CarePackagePlan
from app.db.models.care_package_order import CarePackageOrder, CarePackagePayWeight
from app.db.models.patient import Patient
from app.db.models.user import User
from app.schemas.care_package import OrderCreateIn
from app.services import booking_policy, care_package_pay, care_packages

logger = logging.getLogger(__name__)

MAX_START_LEAD_DAYS = 60
STATUS_PENDING_PAYMENT, STATUS_ACTIVE, STATUS_EXPIRED = "pending_payment", "active", "expired"
STATUS_COMPLETED, STATUS_CANCELLED = "completed", "cancelled"
AUTO_RENEWAL_KEY_PREFIX = "renewal-"  # the idempotency key of a renewal the cron made: one per order, and how the cron's own are told apart
LIVE_RENEWAL_STATUSES = (STATUS_PENDING_PAYMENT, STATUS_ACTIVE, STATUS_COMPLETED)  # the statuses the one-live-renewal index covers
PAYMENT_PENDING, PAYMENT_PAID = "pending", "paid"


class OrderError(Exception):
    """A request that cannot be served. The endpoint answers ``status_code`` with ``detail = {code, message, **extra}``."""

    def __init__(self, status_code: int, code: str, message: str, **extra: Any):
        super().__init__(message)
        self.status_code, self.code, self.message, self.extra = status_code, code, message, extra


def patient_of(db: Session, user: User) -> Patient:
    patient = db.query(Patient).filter(Patient.user_id == user.id).first()
    if patient is None:
        raise OrderError(404, "patient_profile_not_found", "We could not find your patient profile.")
    return patient


# --- dates ------------------------------------------------------------------------------------------------------------------------
def home_today(now: datetime) -> date:
    """What "today" is in ``HOME_TIMEZONE`` for a naive UTC ``now``."""
    return now.replace(tzinfo=timezone.utc).astimezone(ZoneInfo(settings.HOME_TIMEZONE)).date()


def add_months(day: date, months: int) -> date:
    year, month0 = divmod(day.month - 1 + months, 12)
    year, month = day.year + year, month0 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def term_dates(starts_on: Optional[date], term_months: int, now: datetime) -> Tuple[date, date]:
    today = home_today(now)
    start = starts_on or today + timedelta(days=1)
    if not today <= start <= today + timedelta(days=MAX_START_LEAD_DAYS):
        raise OrderError(422, "invalid_start_date",
                         f"The start date must be between today and {MAX_START_LEAD_DAYS} days from today.")
    return start, add_months(start, term_months) - timedelta(days=1)


def renewal_opens_on(order: CarePackageOrder) -> date:
    """The first day a renewal of this order may exist: ``CARE_PACKAGE_RENEWAL_LEAD_DAYS`` before its last day."""
    return order.ends_on - timedelta(days=settings.CARE_PACKAGE_RENEWAL_LEAD_DAYS)


def renewal_expiry(order: CarePackageOrder) -> datetime:
    """The moment the order's term ends (midnight Lagos after its last day) as a naive UTC time: an unpaid renewal expires then, and the
    package simply ends with its last month."""
    end = datetime.combine(order.ends_on + timedelta(days=1), time.min, tzinfo=ZoneInfo(settings.HOME_TIMEZONE))
    return end.astimezone(timezone.utc).replace(tzinfo=None)


# --- the request ------------------------------------------------------------------------------------------------------------------
def request_hash(body: OrderCreateIn) -> str:
    """A fingerprint of everything the patient asked for except the key itself, so a replay can be told from a reused key."""
    canonical = json.dumps(body.model_dump(mode="json", exclude={"idempotency_key"}), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _resolve_choices(plan: CarePackagePlan, picks: Sequence[Any]) -> List[Dict[str, Any]]:
    """The patient's pick for every either/or visit of the plan, in the plan's order. Nothing missing, nothing extra."""
    required = [entry for entry in plan.monthly_visits if len(entry["kinds"]) > 1]
    remaining = list(picks)
    resolved: List[Dict[str, Any]] = []
    for entry in required:
        match = next((p for p in remaining if set(p.kinds) == set(entry["kinds"])), None)
        names = " or ".join(entry["kinds"])
        if match is None:
            raise OrderError(422, "choice_required", f"Choose one of: {names}.", kinds=list(entry["kinds"]))
        if match.kind not in entry["kinds"]:
            raise OrderError(422, "invalid_choice", f"Choose one of: {names}.", kinds=list(entry["kinds"]))
        remaining.remove(match)
        resolved.append({"kinds": list(entry["kinds"]), "kind": match.kind})
    if remaining:
        raise OrderError(422, "choice_not_needed", "A choice was sent for a visit this package does not ask you to choose.")
    return resolved


def _units(plan: CarePackagePlan, resolved: Sequence[Dict[str, Any]]) -> List[Tuple[str, str]]:
    """Every provider slot, then every plan specialist visit of one month (an either/or entry is the picked kind)."""
    units = [(care_package_pay.UNIT_SLOT, slot["kind"]) for slot in plan.provider_slots for _ in range(slot["count"])]
    picks = iter(resolved)
    for entry in plan.monthly_visits:
        kind = next(picks)["kind"] if len(entry["kinds"]) > 1 else entry["kinds"][0]
        units.extend((care_package_pay.UNIT_VISIT, kind) for _ in range(entry["count"]))
    return units


def _pay_terms(db: Session, plan: CarePackagePlan, monthly_package_kobo: int, resolved: Sequence[Dict[str, Any]],
               addons: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """The pay shares, from the prices the patient is being CHARGED (the quote's), never from a second read of the catalogue: an
    admin price edit between the quote and this snapshot cannot make the shares sum to a different price than the one paid."""
    weights = {row.kind: row.weight for row in db.query(CarePackagePayWeight)}
    cut = 100 - booking_policy.current(db).caregiver_visit_share_percent
    try:
        split = care_package_pay.split_month(monthly_package_kobo, cut, _units(plan, resolved), weights)
        addon_visits = [{"code": a["code"], "visit_kind": a["visit_kind"], "monthly_price_kobo": a["monthly_price_kobo"],
                         "provider_pay_kobo": care_package_pay.addon_visit_pay(a["monthly_price_kobo"], cut)} for a in addons]
    except care_package_pay.PayError as exc:
        logger.error("Care package pay terms could not be computed: %s", exc)
        raise OrderError(503, "pay_terms_unavailable", "This package cannot be ordered right now. Please try again later.")
    return {"cut_percent": cut, "weights": {k: str(v) for k, v in sorted(weights.items())},
            "monthly": {"package_kobo": monthly_package_kobo, "pool_kobo": split.pool_kobo, "platform_kobo": split.platform_kobo,
                        "units": split.units},
            "addon_visits": addon_visits}


def slot_schedule(plan: CarePackagePlan) -> Dict[str, Any]:
    """The schedule of each provider slot as it is RESOLVED today (the settings of the slot-schedule work, plus any per-plan override):
    the pattern, the minutes of a visit, the term in calendar days and the visit days that gives. Copied onto the order so that
    changing ``CARE_PACKAGE_SLOT_PATTERN`` (or the minutes or days) later never changes an order already sold; staffing (slice 4)
    builds each slot's recurrence from this, not from the live settings."""
    return {"pattern": settings.CARE_PACKAGE_SLOT_PATTERN, "confirmed": settings.CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED,
            "slots": [{"kind": s["kind"], "count": s["count"], "visit_minutes": care_packages.slot_minutes(s),
                       "term_days": care_packages.slot_term_days(s), "visit_days": care_packages.slot_visit_days(s)}
                      for s in plan.provider_slots]}


def _order_code(db: Session) -> str:
    while True:
        code = "PKG-" + "".join(secrets.choice(string.ascii_uppercase + string.digits) for _ in range(8))
        if db.query(CarePackageOrder.id).filter(CarePackageOrder.order_code == code).first() is None:
            return code


def _by_key(db: Session, patient_id: uuid.UUID, key: str) -> Optional[CarePackageOrder]:
    return (db.query(CarePackageOrder)
            .filter(CarePackageOrder.patient_id == patient_id, CarePackageOrder.idempotency_key == key)
            .populate_existing().first())


def _replay(order: CarePackageOrder, fingerprint: str) -> CarePackageOrder:
    if order.request_hash != fingerprint:
        raise OrderError(409, "idempotency_key_reused",
                         "That idempotency key was already used for a different order. Make a new key for a new checkout.")
    return order


def _renewable(db: Session, patient: Patient, body: OrderCreateIn, now: datetime) -> CarePackageOrder:
    """The order a checkout renews, LOCKED (it stays locked until the new order commits, so two renewals of one order serialise). The
    order must be the patient's own, running and paid, inside its renewal window; a renewal that is not paid yet is superseded (it
    expires: a late payment on its link is flagged ``refund_required`` like any payment after expiry), a paid one is final."""
    old = (db.query(CarePackageOrder).filter(CarePackageOrder.id == body.renews_order_id, CarePackageOrder.patient_id == patient.id)
           .with_for_update().populate_existing().first())
    if old is None:
        raise OrderError(404, "order_not_found", "We could not find that order.")
    today = home_today(now)
    if old.status != STATUS_ACTIVE or old.payment_status != PAYMENT_PAID or today > old.ends_on:
        raise OrderError(409, "order_not_renewable", "Only a package that is paid and still running can be renewed.")
    if today < renewal_opens_on(old):
        raise OrderError(409, "renewal_not_open", f"You can renew from {renewal_opens_on(old):%d %b %Y}.",
                         opens_on=renewal_opens_on(old).isoformat())
    if body.starts_on is not None and body.starts_on != old.ends_on + timedelta(days=1):
        raise OrderError(422, "invalid_start_date", "A renewal starts the day after your current package ends.",
                         starts_on=(old.ends_on + timedelta(days=1)).isoformat())
    live = (db.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == old.id,
                                              CarePackageOrder.status.in_(LIVE_RENEWAL_STATUSES)).with_for_update().first())
    if live is not None:
        if live.payment_status == PAYMENT_PAID:
            raise OrderError(409, "already_renewed", "This package has already been renewed.", renewal_order_id=str(live.id))
        live.status = STATUS_EXPIRED
        live.payment_expires_at = min(live.payment_expires_at, now)
        db.flush()  # frees the one-live-renewal slot before the new order is inserted
    return old


def _settle_unpaid_renewal_first(db: Session, patient: Patient, old_id: uuid.UUID) -> None:
    """Before an unpaid renewal is replaced, ask Paystack whether the patient already paid it (a late webhook): if so it is settled, and the
    caller then finds a paid renewal (409 ``already_renewed``) instead of expiring money that is already at Paystack. Paystack not
    answering refuses (503): not knowing is not "unpaid". Runs with no row lock held."""
    live = (db.query(CarePackageOrder.id).join(Patient, Patient.id == CarePackageOrder.patient_id)
            .filter(CarePackageOrder.renews_order_id == old_id, CarePackageOrder.patient_id == patient.id,
                    CarePackageOrder.status == STATUS_PENDING_PAYMENT, CarePackageOrder.payment_status == PAYMENT_PENDING).scalar())
    db.rollback()
    if live is None:
        return
    from app.services import care_package_payment  # local: that module imports this one
    if care_package_payment.verify_and_settle(db, live) == care_package_payment.SettleOutcome.UNREACHABLE:
        raise OrderError(503, "payment_check_unavailable",
                         "We could not check your payment with our payment provider. Please try again in a moment.")


def create_order(db: Session, user: User, body: OrderCreateIn, now: Optional[datetime] = None) -> Tuple[CarePackageOrder, bool]:
    """Create the order, committed as ``pending_payment`` with no payment link yet (the caller starts the payment).
    Returns ``(order, created)``: ``created`` is False for a replay of an earlier request with the same key. With ``renews_order_id`` it
    is the renewal of that order (see the module doc)."""
    now = now or datetime.utcnow()
    if body.idempotency_key.startswith(AUTO_RENEWAL_KEY_PREFIX):  # those keys are the server's own (one per automatic renewal)
        raise OrderError(422, "invalid_idempotency_key", f"An idempotency key may not start with {AUTO_RENEWAL_KEY_PREFIX!r}.")
    patient = patient_of(db, user)
    fingerprint = request_hash(body)
    earlier = _by_key(db, patient.id, body.idempotency_key)
    if earlier is not None:
        return _replay(earlier, fingerprint), False
    if body.renews_order_id is not None:
        _settle_unpaid_renewal_first(db, patient, body.renews_order_id)
    renews = _renewable(db, patient, body, now) if body.renews_order_id is not None else None
    return _create(db, patient, body, fingerprint, now, renews)


def _create(db: Session, patient: Patient, body: OrderCreateIn, fingerprint: str, now: datetime,
            renews: Optional[CarePackageOrder] = None) -> Tuple[CarePackageOrder, bool]:
    try:
        quoted = care_packages.quote(db, task_codes=body.task_codes, condition_codes=body.condition_codes,
                                     term_months=body.term_months, addon_codes=body.addon_codes, tier=body.tier)
    except care_packages.QuoteError as exc:
        raise OrderError(422, exc.code, exc.message)
    price = quoted["selected"]["price"]
    if body.expected_total_kobo is not None and body.expected_total_kobo != price["total_kobo"]:
        raise OrderError(409, "price_changed", "The price changed since you last saw it. Please review the new total.",
                         current_total_kobo=price["total_kobo"], expected_total_kobo=body.expected_total_kobo)

    plan = next(p for p in care_packages.plans_of(db, quoted["family"]) if p.tier == body.tier)
    kinds = {a.code: a.visit_kind for a in db.query(CarePackageAddon).filter(CarePackageAddon.code.in_([a["code"] for a in quoted["addons"]]))}
    # name, price and kind of each add-on as QUOTED (the prices the patient is charged); only the static visit kind is read again
    addons = [{"code": a["code"], "display_name": a["display_name"], "visit_kind": kinds[a["code"]],
               "monthly_price_kobo": a["monthly_price_kobo"]} for a in quoted["addons"]]
    resolved = _resolve_choices(plan, body.specialist_choices)
    if renews is None:
        starts_on, ends_on = term_dates(body.starts_on, body.term_months, now)
        expires_at = now + timedelta(hours=settings.CARE_PACKAGE_PAYMENT_WINDOW_HOURS)
    else:  # the new term begins the day the old one ends, and the offer lapses at that moment
        starts_on = renews.ends_on + timedelta(days=1)
        ends_on = add_months(starts_on, body.term_months) - timedelta(days=1)
        expires_at = renewal_expiry(renews)
    pay_terms = _pay_terms(db, plan, price["monthly_package_kobo"], resolved, addons)

    code = _order_code(db)
    order = CarePackageOrder(
        order_code=code, patient_id=patient.id, plan_id=plan.id, family=plan.family, tier=plan.tier,
        plan_snapshot={"display_name": plan.display_name, "provider_slots": plan.provider_slots,
                       "monthly_visits": plan.monthly_visits, "slot_schedule": slot_schedule(plan)},
        term_months=body.term_months, starts_on=starts_on, ends_on=ends_on,
        monthly_package_kobo=price["monthly_package_kobo"],
        addons=addons,
        monthly_addons_kobo=price["monthly_addons_kobo"], subtotal_kobo=price["subtotal_kobo"],
        discount_kobo=price["discount_kobo"], total_kobo=price["total_kobo"],
        task_codes=list(body.task_codes),
        condition_codes_encrypted=encrypt(json.dumps(list(body.condition_codes))) if body.condition_codes else None,
        specialist_choices=resolved,
        patient_address=body.patient_address, patient_latitude=body.patient_latitude, patient_longitude=body.patient_longitude,
        patient_city=body.patient_city, patient_state=body.patient_state, booking_for=body.booking_for,
        status=STATUS_PENDING_PAYMENT, payment_status=PAYMENT_PENDING,
        paystack_reference=f"PKG_{code[4:]}_{patient.id.hex[:8]}",
        payment_expires_at=expires_at, renews_order_id=renews.id if renews is not None else None,
        idempotency_key=body.idempotency_key, request_hash=fingerprint, pay_terms=pay_terms)
    db.add(order)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = _by_key(db, patient.id, body.idempotency_key)  # a request with the same key got in first
        if winner is None:
            raise
        return _replay(winner, fingerprint), False
    db.refresh(order)
    logger.info("Care package order %s created (%s %s, %s months, %s kobo)%s", order.order_code, order.family, order.tier,
                order.term_months, order.total_kobo, f", renewing {renews.order_code}" if renews is not None else "")
    return order, True


def create_renewal(db: Session, old: CarePackageOrder, now: datetime) -> Tuple[CarePackageOrder, bool]:
    """The cron's renewal of ``old`` (the caller holds its row lock): the same selection, tier, term, add-ons, choices and address, priced
    by TODAY's catalogue. ``created`` is False when one already exists for the key. Raises ``OrderError`` when the quote refuses
    (a plan or add-on that is no longer sold): nothing is created and a person decides what to offer the patient."""
    patient = db.get(Patient, old.patient_id)
    if patient is None or old.patient_address is None or old.patient_latitude is None or old.patient_longitude is None:
        raise OrderError(409, "order_not_renewable", "The patient's account was erased.")
    from app.schemas.care_package import SpecialistChoiceIn  # local: the schema module imports nothing from here
    body = OrderCreateIn(
        idempotency_key=AUTO_RENEWAL_KEY_PREFIX + old.id.hex, task_codes=list(old.task_codes), condition_codes=_conditions(old),
        term_months=old.term_months, addon_codes=[a["code"] for a in old.addons], tier=old.tier,
        specialist_choices=[SpecialistChoiceIn(kinds=c["kinds"], kind=c["kind"]) for c in old.specialist_choices],
        patient_address=old.patient_address, patient_latitude=old.patient_latitude, patient_longitude=old.patient_longitude,
        patient_city=old.patient_city, patient_state=old.patient_state, booking_for=old.booking_for, renews_order_id=old.id)
    earlier = _by_key(db, patient.id, body.idempotency_key)
    fingerprint = request_hash(body)
    if earlier is not None:
        return _replay(earlier, fingerprint), False
    return _create(db, patient, body, fingerprint, now, old)


# --- reads ------------------------------------------------------------------------------------------------------------------------
def get_own(db: Session, user: User, order_id: uuid.UUID, *, lock: bool = False) -> CarePackageOrder:
    """The patient's own order; anyone else's (or none) is the same 404, so an id never reveals that an order exists."""
    patient = patient_of(db, user)
    query = db.query(CarePackageOrder).filter(CarePackageOrder.id == order_id, CarePackageOrder.patient_id == patient.id)
    order = (query.with_for_update() if lock else query).populate_existing().first()
    if order is None:
        raise OrderError(404, "order_not_found", "We could not find that order.")
    return order


def list_own(db: Session, user: User, limit: int, offset: int) -> Tuple[List[CarePackageOrder], int]:
    patient = patient_of(db, user)
    query = db.query(CarePackageOrder).filter(CarePackageOrder.patient_id == patient.id)
    items = query.order_by(CarePackageOrder.created_at.desc(), CarePackageOrder.id).offset(offset).limit(limit).all()
    return items, query.count()


def is_payable(order: CarePackageOrder, now: datetime) -> bool:
    # an order with an unmatched payment (refund_required) is not payable again: its reference has already been charged
    return (order.status == STATUS_PENDING_PAYMENT and order.payment_status == PAYMENT_PENDING
            and order.payment_expires_at > now and not order.refund_required)


def _conditions(order: CarePackageOrder) -> List[str]:
    return json.loads(decrypt(order.condition_codes_encrypted)) if order.condition_codes_encrypted else []


def _price(order: CarePackageOrder) -> Dict[str, int]:
    return {"monthly_package_kobo": order.monthly_package_kobo, "monthly_addons_kobo": order.monthly_addons_kobo,
            "subtotal_kobo": order.subtotal_kobo, "discount_kobo": order.discount_kobo, "total_kobo": order.total_kobo}


def _monthly_total(order: CarePackageOrder) -> int:
    return order.monthly_package_kobo + order.monthly_addons_kobo


def _renewal_fields(session: Optional[Session], order: CarePackageOrder, now: datetime) -> Dict[str, Any]:
    """The renewal links of an order: ``renews_order_id`` and ``renewal_of`` (a renewal's view of what it renews and what moved in the
    price), ``renewal`` (the order's latest renewal, whatever its status) and ``renewal_opens_on`` (a paid running order only)."""
    running = order.status == STATUS_ACTIVE and order.payment_status == PAYMENT_PAID
    out: Dict[str, Any] = {"renews_order_id": str(order.renews_order_id) if order.renews_order_id else None, "renewal_of": None,
                           "renewal": None, "renewal_opens_on": renewal_opens_on(order) if running else None}
    if session is None:
        return out
    if order.renews_order_id is not None:
        old = session.get(CarePackageOrder, order.renews_order_id)
        if old is not None:
            change = _monthly_total(order) - _monthly_total(old)
            out["renewal_of"] = {"order_id": str(old.id), "order_code": old.order_code, "previous_term_months": old.term_months,
                                 "previous_monthly_total_kobo": _monthly_total(old), "monthly_total_kobo": _monthly_total(order),
                                 "monthly_change_kobo": change, "price_changed": change != 0,
                                 "previous_total_kobo": old.total_kobo, "total_kobo": order.total_kobo}
    latest = (session.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == order.id)
              .order_by(CarePackageOrder.created_at.desc(), CarePackageOrder.id).first())
    if latest is not None:
        ok = is_payable(latest, now)
        out["renewal"] = {"id": str(latest.id), "order_code": latest.order_code, "status": latest.status,
                          "payment_status": latest.payment_status, "term_months": latest.term_months, "starts_on": latest.starts_on,
                          "ends_on": latest.ends_on, "total_kobo": latest.total_kobo, "payment_expires_at": latest.payment_expires_at,
                          "payment_url": latest.paystack_authorization_url if ok else None}
    return out


def _cancellation(session: Optional[Session], order: CarePackageOrder) -> Optional[Dict[str, Any]]:
    if session is None:
        return None
    from app.services import care_package_cancel  # local: that module imports this one
    return care_package_cancel.cancellation_view(session, order)


def view(order: CarePackageOrder, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The order as its patient reads it. The pay terms and the Paystack bookkeeping are never in it."""
    now = now or datetime.utcnow()
    payable = is_payable(order, now)
    from app.services import care_package_staffing  # local: staffing imports this module
    session = object_session(order)
    team = (care_package_staffing.patient_care_team(session, order) if session is not None
            else {"staffing": None, "care_team": []})
    return {
        **team, **_renewal_fields(session, order, now), "cancellation": _cancellation(session, order), "id": str(order.id), "order_code": order.order_code, "status": order.status, "payment_status": order.payment_status,
        "family": order.family, "tier": order.tier,
        "plan": {"display_name": order.plan_snapshot["display_name"], "provider_slots": order.plan_snapshot["provider_slots"],
                 "monthly_visits": order.plan_snapshot["monthly_visits"]},
        "term_months": order.term_months, "starts_on": order.starts_on, "ends_on": order.ends_on, "price": _price(order),
        "addons": order.addons, "task_codes": order.task_codes, "condition_codes": _conditions(order),
        "specialist_choices": order.specialist_choices,
        "patient_address": order.patient_address, "patient_latitude": order.patient_latitude,
        "patient_longitude": order.patient_longitude, "patient_city": order.patient_city, "patient_state": order.patient_state,
        "booking_for": order.booking_for, "paystack_reference": order.paystack_reference,
        "payment_url": order.paystack_authorization_url if payable else None,
        "payment_access_code": order.paystack_access_code if payable else None,
        "payment_expires_at": order.payment_expires_at, "paid_at": order.paid_at, "paid_kobo": order.paid_kobo,
        "refund_required": bool(order.refund_required), "created_at": order.created_at, "extension_days": int(order.extension_days or 0)}


# --- admin reads ------------------------------------------------------------------------------------------------------------------
def _patient_name(name: Optional[str], admin: AdminUser) -> Tuple[Optional[str], bool]:
    """The patient's name as this admin may read it, and whether it was shortened: exactly the rule of the admin booking endpoints
    (``admin_bookings._party``): the full name only with ``people.pii``, otherwise "Ada O."."""
    from app.services.admin_bookings import mask_name  # local: admin_bookings imports the staffing service, which imports this module
    if name is None or "people.pii" in admin.permissions:
        return name, False
    return mask_name(name), True


def _admin_row(order: CarePackageOrder, patient_name: Optional[str], admin: AdminUser) -> Dict[str, Any]:
    name, masked = _patient_name(patient_name, admin)
    return {"id": str(order.id), "order_code": order.order_code, "patient_id": str(order.patient_id), "patient_name": name,
            "patient_masked": masked,
            "family": order.family, "tier": order.tier, "term_months": order.term_months, "total_kobo": order.total_kobo,
            "status": order.status, "payment_status": order.payment_status, "paid_at": order.paid_at,
            "refund_required": bool(order.refund_required), "created_at": order.created_at, "ends_on": order.ends_on,
            "renews_order_id": str(order.renews_order_id) if order.renews_order_id else None}


def admin_list(db: Session, admin: AdminUser, *, status: Optional[str], payment_status: Optional[str], refund_required: Optional[bool],
               patient_id: Optional[uuid.UUID], q: Optional[str], limit: int, offset: int, is_renewal: Optional[bool] = None,
               ends_within_days: Optional[int] = None, now: Optional[datetime] = None) -> Dict[str, Any]:
    query = db.query(CarePackageOrder, Patient.full_name).join(Patient, Patient.id == CarePackageOrder.patient_id)
    if status:
        query = query.filter(CarePackageOrder.status == status)
    if payment_status:
        query = query.filter(CarePackageOrder.payment_status == payment_status)
    if refund_required is not None:
        query = query.filter(CarePackageOrder.refund_required.is_(refund_required))
    if patient_id:
        query = query.filter(CarePackageOrder.patient_id == patient_id)
    if is_renewal is not None:
        query = query.filter(CarePackageOrder.renews_order_id.isnot(None) if is_renewal else CarePackageOrder.renews_order_id.is_(None))
    if ends_within_days is not None:  # a running term that ends within that many days (today included)
        today = home_today(now or datetime.utcnow())
        query = query.filter(CarePackageOrder.status == STATUS_ACTIVE, CarePackageOrder.ends_on >= today,
                             CarePackageOrder.ends_on <= today + timedelta(days=ends_within_days))
    if q:
        query = query.filter(CarePackageOrder.order_code.ilike(q.strip().upper() + "%"))
    total = query.count()
    rows = query.order_by(CarePackageOrder.created_at.desc(), CarePackageOrder.id).offset(offset).limit(limit).all()
    return {"items": [_admin_row(order, name, admin) for order, name in rows], "total": total, "limit": limit, "offset": offset}


def admin_detail(db: Session, order_id: uuid.UUID, admin: AdminUser) -> Dict[str, Any]:
    row = (db.query(CarePackageOrder, Patient.full_name).join(Patient, Patient.id == CarePackageOrder.patient_id)
           .filter(CarePackageOrder.id == order_id).first())
    if row is None:
        raise OrderError(404, "order_not_found", "We could not find that order.")
    order, name = row
    from app.services import care_package_staffing  # local: staffing imports this module
    slots = care_package_staffing.slots_of(db, order.id)
    staffed = care_package_staffing.staffed_months(slots)
    see_address = "bookings.address" in admin.permissions  # as on a booking: the area is always shown, the street and coordinates only with it
    return {**_admin_row(order, name, admin),
            "address_visible": see_address,
            "staffing": care_package_staffing.staffing_state(slots) if order.payment_status == PAYMENT_PAID else None,
            "staffed_months": staffed, "refund_needs_finance_review": bool(staffed),
            "slots": care_package_staffing.admin_slots(db, order.id, pii="people.pii" in admin.permissions),
            "plan": {"display_name": order.plan_snapshot["display_name"], "provider_slots": order.plan_snapshot["provider_slots"],
                     "monthly_visits": order.plan_snapshot["monthly_visits"]},
            "starts_on": order.starts_on, "ends_on": order.ends_on, "price": _price(order), "addons": order.addons,
            "task_codes": order.task_codes, "specialist_choices": order.specialist_choices,
            "patient_address": order.patient_address if see_address else None,
            "patient_city": order.patient_city, "patient_state": order.patient_state,
            "booking_for": order.booking_for, "paystack_reference": order.paystack_reference,
            "payment_expires_at": order.payment_expires_at, "paid_kobo": order.paid_kobo,
            "paystack_fee_kobo": order.paystack_fee_kobo, "payment_failure_reason": order.payment_failure_reason,
            "refund_required_reason": order.refund_required_reason, "pay_terms": order.pay_terms,
            "cancellation": _cancellation(db, order), "refund_kobo": int(order.refund_kobo or 0),
            "cancelled_by_admin_id": str(order.cancelled_by_admin_id) if order.cancelled_by_admin_id else None,
            "idempotency_key": order.idempotency_key, "extension_days": int(order.extension_days or 0)}
