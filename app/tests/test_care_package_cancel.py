"""Care package cancel and refund (slice 8): a cancel ends the package with the month that has started, voids the later months, and creates a
refund REQUEST for the unused months (the upfront discount clawed back) that a person approves through the existing refund flow. Nothing
is automatic, nothing is refunded twice, and never more than was paid.
"""

import threading
import uuid
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import Booking, BookingNotification, BookingStatus
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_slot import CarePackageSlot
from app.db.models.care_package_visit import CarePackageVisit
from app.db.models.notification import Notification
from app.db.models.refund import Refund, RefundAttempt
from app.db.session import SessionLocal
from app.services import care_package_cancel as cancel_svc
from app.services import care_package_orders as orders
from app.services import care_package_payment as pay
from app.services import care_package_pricing as pricing
from app.services import care_package_rollover as rollover
from app.services import care_package_visits as visits
from app.services import refunds
from app.tests.factories import auth_headers, make_admin, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_care_package_renewal import CHOICE
from app.tests.test_care_package_staffing import API, accept, candidate, checkout, paid_order, reload, slots

ADMIN = "/api/v1/admin/packages/orders"
TIERS = [pricing.DiscountTier(3, 500_000), pricing.DiscountTier(6, 1_000_000), pricing.DiscountTier(9, 1_500_000)]


@pytest.fixture
def patient(db):
    return make_patient(db)


def refund_rows(db, order_id):
    db.expire_all()
    return db.query(Refund).filter(Refund.order_id == order_id).order_by(Refund.created_at).all()


def month_start(db, oid, k):
    return visits.month_window(reload(db, oid), k)[0]


def at(day, hour=9):
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=hour)


def three_months(db, client, user, **kw):
    return paid_order(db, client, user, term=3, **kw)


# --- the money rule (pure) ------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("term", [1, 2, 3, 5, 6, 8, 9, 12])
@pytest.mark.parametrize("addons", [(), (5_000_000, 3_000_000)])
def test_the_formula_at_every_term_boundary_for_every_number_of_months_used(term, addons):
    monthly_pkg = 17_000_000
    price = pricing.price_package(monthly_package_kobo=monthly_pkg, addon_monthly_kobos=addons, term_months=term, discount_tiers=TIERS)
    monthly = monthly_pkg + sum(addons)
    for used in range(0, term + 1):
        q = cancel_svc.quote(term, used, monthly, price.discount_kobo, price.total_kobo)
        expected = price.total_kobo if used == 0 else max(0, price.total_kobo - used * monthly)  # the design's formula, written independently
        assert q.refund_kobo == expected, (term, used)
        assert q.refund_kobo <= price.total_kobo  # never more than paid
        assert q.unused_value_kobo == (term - used) * monthly and q.months_unused == term - used
        if used:
            assert q.refund_kobo == q.unused_value_kobo - q.discount_clawed_back_kobo  # the discount comes back out of the unused months
        else:
            assert q.discount_clawed_back_kobo == 0  # nothing used: the discount stands, everything is refunded


def test_worked_examples_of_the_design():
    # Nurses Gold, 6 months, paid 173,000,000 (the design's section 11): cancel in month 3 (3 months used) refunds 86,000,000
    assert cancel_svc.quote(6, 3, 29_000_000, 1_000_000, 173_000_000).refund_kobo == 86_000_000
    # a discount bigger than the unused months is never taken from the used ones: the refund floors at zero
    assert cancel_svc.quote(3, 2, 100_000, 150_000, 150_000).refund_kobo == 0
    assert cancel_svc.quote(1, 1, 17_000_000, 0, 17_000_000).refund_kobo == 0  # the only month is used


@pytest.mark.parametrize("bad", [dict(monthly_list_kobo=True), dict(discount_kobo=-1), dict(paid_kobo=1.5)])
def test_the_formula_refuses_anything_that_is_not_whole_kobo(bad):
    args = dict(monthly_list_kobo=100, discount_kobo=0, paid_kobo=300)
    args.update(bad)
    with pytest.raises(ValueError):
        cancel_svc.quote(3, 1, **args)
    with pytest.raises(ValueError):
        cancel_svc.quote(3, 4, 100, 0, 300)


# --- before the term starts: everything is refunded -----------------------------------------------------------------------------------------
def test_the_preview_before_the_start_says_everything_is_refunded_and_changes_nothing(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    r = client.get(f"{API}/orders/{oid}/cancellation-preview", headers=auth_headers(patient.user))
    assert r.status_code == 200
    out = r.json()
    assert (out["can_cancel"], out["kind"], out["months_used"], out["months_unused"], out["refund_kobo"], out["needs_approval"]) == (
        True, "paid", 0, 3, 50_500_000, True)
    assert (out["discount_clawed_back_kobo"], out["paid_kobo"], out["monthly_list_kobo"]) == (0, 50_500_000, 17_000_000)
    assert out["voids"] == {"slots": 2, "visits": 0}
    assert reload(db, oid).status == "active" and refund_rows(db, oid) == []


def test_cancelling_before_the_start_voids_everything_and_asks_for_the_whole_payment_back_without_moving_money(db, client, patient, fake_paystack):
    a = candidate(db, 0)
    oid = three_months(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    r = client.post(f"{API}/orders/{oid}/cancel", json={"reason": "Changed my mind"}, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["outcome"] == "cancelled" and out["order"]["status"] == "cancelled"
    c = out["order"]["cancellation"]
    assert (c["months_used"], c["cancelled_by"], c["reason"]) == (0, "patient", "Changed my mind")
    assert c["refund"]["status"] == "pending_approval" and c["refund"]["suggested_kobo"] == 50_500_000 and c["refund"]["refunded_kobo"] == 0
    rows = refund_rows(db, oid)
    assert len(rows) == 1
    (row,) = rows
    assert (row.booking_id, row.order_id, row.origin, row.reason_code, row.status, row.suggested_amount_kobo, row.amount_kobo) == (
        None, oid, "system", "cancelled_by_booker", "pending_approval", 50_500_000, None)
    assert db.query(RefundAttempt).count() == 0 and fake_paystack.refunds == {}  # a request, never money
    for s in slots(db, oid):
        assert s.status == "void" and db.get(Booking, s.booking_id).status == BookingStatus.CANCELLED
    note = db.query(BookingNotification).filter_by(booking_id=first.booking_id, caregiver_id=a.id, title="Visit cancelled").one()
    assert "cancelled" in note.message  # the carer who had accepted is told, and released
    assert db.query(Notification).filter_by(user_id=patient.user_id, type="package_cancelled").count() == 1


def test_a_repeat_returns_the_first_result_and_makes_no_second_refund(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    one = client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    two = client.post(f"{API}/orders/{oid}/cancel", json={"reason": "again"}, headers=auth_headers(patient.user))
    assert (one.json()["outcome"], two.json()["outcome"]) == ("cancelled", "already_cancelled")
    assert two.json()["order"]["cancellation"]["reason"] is None  # the first request's record stands
    assert len(refund_rows(db, oid)) == 1
    assert db.query(Notification).filter_by(type="package_cancelled").count() == 1


def test_three_cancels_at_once_make_one_cancellation_and_one_refund(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    pid = patient.id  # read here: the patient object belongs to this thread's session
    results, errors = [], []

    def worker():
        s = SessionLocal()
        try:
            results.append(cancel_svc.cancel(s, oid, by="patient", reason=None, patient_id=pid)["outcome"])
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            s.close()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and sorted(results) == ["already_cancelled", "already_cancelled", "cancelled"]
    assert len(refund_rows(db, oid)) == 1


def test_another_patients_order_is_not_found_and_nothing_changes(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    stranger = make_patient(db)
    for method, path in (("get", f"{API}/orders/{oid}/cancellation-preview"), ("post", f"{API}/orders/{oid}/cancel")):
        r = getattr(client, method)(path, headers=auth_headers(stranger.user))
        assert r.status_code == 404 and r.json()["detail"]["code"] == "order_not_found"
    assert reload(db, oid).status == "active" and refund_rows(db, oid) == []


# --- mid term: the month that started is used, later months are void --------------------------------------------------------------------------
def staffed_three(db, client, user):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, user, term=3, tier="gold", addon_codes=[], specialist_choices=[CHOICE])
    first, second = [s for s in slots(db, oid) if s.month_index == 1]
    accept(db, first.booking_id, a.id)
    accept(db, second.booking_id, b.id)
    return oid, a, b


def test_cancelling_in_month_two_keeps_months_one_and_two_voids_month_three_and_refunds_the_unused_month_less_the_discount(db, client, patient, fake_paystack):
    oid, a, b = staffed_three(db, client, patient.user)
    paid = reload(db, oid).paid_kobo  # Carers Gold x 3 = 66,000,000 less 500,000
    rollover.rollover_due_orders(db, at(month_start(db, oid, 3) - timedelta(days=7)))  # month 3 is created ahead, as it is in life
    three = [s for s in slots(db, oid) if s.month_index == 3]
    assert len(three) == 2 and all(s.booking_id for s in three)
    now = at(month_start(db, oid, 3) - timedelta(days=3))  # month 2 is running
    preview = cancel_svc.preview(db, reload(db, oid), now)
    assert (preview["months_used"], preview["months_unused"], preview["unused_value_kobo"], preview["discount_clawed_back_kobo"],
            preview["refund_kobo"]) == (2, 1, 22_000_000, 500_000, 21_500_000)
    assert preview["effective_on"] == visits.month_window(reload(db, oid), 2)[1]
    assert preview["voids"] == {"slots": 2, "visits": 1}

    result = cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=now)
    assert result["outcome"] == "cancelled"
    order = reload(db, oid)
    assert (order.status, order.cancel_months_used, order.cancel_effective_on, order.paid_kobo) == (
        "cancelled", 2, visits.month_window(order, 2)[1], paid)
    by_month = {}
    for s in slots(db, oid):
        by_month.setdefault(s.month_index, []).append(s.status)
    assert by_month[3] == ["void", "void"]  # later months are void...
    assert all(st != "void" for st in by_month[1] + by_month[2])  # ...used months keep running
    for s in slots(db, oid):
        child = db.get(Booking, s.booking_id)
        assert (child.status == BookingStatus.CANCELLED) == (s.month_index == 3)
    vs = {v.month_index: v.status for v in db.query(CarePackageVisit).filter_by(order_id=oid)}
    assert vs[3] == "skipped" and vs[1] == "pending_schedule" and vs[2] == "pending_schedule"
    (row,) = refund_rows(db, oid)
    assert (row.suggested_amount_kobo, row.status) == (21_500_000, "pending_approval") and "2 of 3 months used" in row.note
    assert "₦215,000" in row.note and "kobo" not in row.note  # ADM2-08: Finance reads naira, never raw kobo
    assert row.amount_kobo is None  # Finance decides the amount
    # month 3's carers were pre-assigned before it was voided: it never ran, so Finance is not shown it as a worked month
    admin = make_admin(db)
    detail = client.get(f"/api/v1/admin/refunds/{row.id}", headers=auth_headers(admin)).json()
    assert detail["order"]["staffed_months"] == [1, 2] and detail["order"]["months_used"] == 2


def test_a_child_that_has_started_or_finished_is_never_touched(db, client, patient, fake_paystack):
    oid, a, b = staffed_three(db, client, patient.user)
    rollover.rollover_due_orders(db, at(month_start(db, oid, 3) - timedelta(days=7)))
    month3 = [s for s in slots(db, oid) if s.month_index == 3]
    db.query(Booking).filter(Booking.id == month3[0].booking_id).update({"status": BookingStatus.IN_PROGRESS})
    db.query(Booking).filter(Booking.id == month3[1].booking_id).update({"status": BookingStatus.COMPLETED})
    db.commit()
    cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, oid, 3) - timedelta(days=3)))
    db.expire_all()
    assert db.get(Booking, month3[0].booking_id).status == BookingStatus.IN_PROGRESS
    assert db.get(Booking, month3[1].booking_id).status == BookingStatus.COMPLETED


def test_a_used_months_specialist_visit_can_still_be_dated_but_a_voided_one_cannot(db, client, patient, fake_paystack):
    oid, a, b = staffed_three(db, client, patient.user)
    cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, oid, 2) + timedelta(days=2)))
    vs = {v.month_index: v for v in db.query(CarePackageVisit).filter_by(order_id=oid)}
    assert (vs[3].status, vs[2].status) == ("skipped", "pending_schedule")
    admin = make_admin(db)
    with pytest.raises(visits.VisitError) as gone:
        visits.set_date(db, vs[3].id, datetime.utcnow() + timedelta(days=1), admin)
    assert gone.value.code == "visit_not_schedulable"  # a voided month's visit is skipped, final
    order = reload(db, oid)
    start2, end2 = visits.month_window(order, 2)
    # month 2 had started: its visit is still datable on a cancelled order (the guard only refuses what is outside a used month)
    assert order.status == "cancelled" and order.cancel_months_used == 2
    done = visits.set_date(db, vs[2].id, at(start2 + timedelta(days=1), 10), admin)
    assert done.status == "dispatching"  # the used month's visit is still served
    assert reload(db, oid).cancel_months_used == 2


def test_months_after_a_cancel_are_never_created_and_the_order_is_never_renewed(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, oid, 2) + timedelta(days=1)))
    assert rollover.rollover_due_orders(db, at(month_start(db, oid, 3) - timedelta(days=7))) == 0
    assert [s.month_index for s in slots(db, oid) if s.status != "void"] == [1, 1]  # no month 3 appears
    from app.services import care_package_renewal
    assert care_package_renewal.renew_due_orders(db, at(reload(db, oid).ends_on - timedelta(days=5))) == 0


# --- never more than paid ---------------------------------------------------------------------------------------------------------------
def test_the_suggestion_is_capped_by_what_is_left_after_refunds_already_made(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    order = reload(db, oid)
    db.add(Refund(order_id=oid, patient_id=patient.id, reason_code="complaint", origin="staff", status="succeeded", amount_kobo=20_000_000,
                  suggested_amount_kobo=20_000_000, destination="original_method"))
    db.commit()
    preview = cancel_svc.preview(db, reload(db, oid))
    assert preview["already_refunded_kobo"] == 20_000_000 and preview["refund_kobo"] == 30_500_000  # 50,500,000 - 20,000,000
    cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id)
    open_row = [r for r in refund_rows(db, oid) if r.status == "pending_approval"][0]
    assert open_row.suggested_amount_kobo == 30_500_000
    assert order.paid_kobo == 50_500_000


def test_nothing_left_to_refund_creates_no_request(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    db.add(Refund(order_id=oid, patient_id=patient.id, reason_code="complaint", origin="staff", status="succeeded", amount_kobo=50_500_000,
                  suggested_amount_kobo=50_500_000, destination="original_method"))
    db.commit()
    out = client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user)).json()
    assert out["order"]["status"] == "cancelled" and len(refund_rows(db, oid)) == 1  # only the earlier one
    assert out["order"]["cancellation"]["refund"]["status"] == "succeeded"


def test_the_last_month_has_nothing_to_cancel(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user)  # one month
    now = at(month_start(db, oid, 1) + timedelta(days=3))
    assert cancel_svc.preview(db, reload(db, oid), now)["blocked_code"] == "nothing_to_cancel"
    with pytest.raises(orders.OrderError) as exc:
        cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=now)
    assert exc.value.code == "nothing_to_cancel" and reload(db, oid).status == "active"


# --- unpaid ---------------------------------------------------------------------------------------------------------------------------
def test_cancelling_an_unpaid_order_closes_it_with_no_refund(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    r = client.post(f"{API}/orders/{order['id']}/cancel", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 200 and r.json()["order"]["status"] == "cancelled" and r.json()["order"]["cancellation"]["refund"] is None
    assert refund_rows(db, uuid.UUID(order["id"])) == []
    assert r.json()["order"]["payment_url"] is None
    late = pay.settle_order_payment(db, uuid.UUID(order["id"]), order["price"]["total_kobo"], currency="NGN")
    assert late == pay.SettleOutcome.PAID_NOT_ACTIVATED  # a payment made on the old link is flagged, not applied
    o = reload(db, uuid.UUID(order["id"]))
    assert (o.status, o.refund_required, o.refund_required_reason) == ("cancelled", True, "paid_after_cancellation")


def test_an_unpaid_order_that_was_in_fact_paid_at_paystack_is_settled_first_and_then_cancelled_as_a_paid_one(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    fake_paystack.paid.add(order["paystack_reference"])  # the webhook has not arrived
    r = client.post(f"{API}/orders/{order['id']}/cancel", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    o = reload(db, uuid.UUID(order["id"]))
    assert (o.status, o.payment_status) == ("cancelled", "paid")
    (row,) = refund_rows(db, o.id)
    assert row.suggested_amount_kobo == o.paid_kobo  # before the start: everything


def test_an_unpaid_renewal_is_expired_not_cancelled(db, client, patient, fake_paystack):
    from app.services import care_package_renewal
    oid = paid_order(db, client, patient.user)
    care_package_renewal.renew_due_orders(db, at(reload(db, oid).ends_on - timedelta(days=5)))
    new = db.query(CarePackageOrder).filter_by(renews_order_id=oid).one()
    r = client.post(f"{API}/orders/{new.id}/cancel", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 200 and r.json()["order"]["status"] == "expired" and refund_rows(db, new.id) == []


# --- renewals ---------------------------------------------------------------------------------------------------------------------------------
def test_cancelling_a_package_expires_its_unpaid_renewal_and_a_paid_renewal_must_be_cancelled_first(db, client, patient, fake_paystack):
    from app.services import care_package_renewal
    one = three_months(db, client, patient.user)
    day = reload(db, one).ends_on - timedelta(days=5)
    care_package_renewal.renew_due_orders(db, at(day))
    unpaid = db.query(CarePackageOrder).filter_by(renews_order_id=one).one()
    cancel_svc.cancel(db, one, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, one, 2) + timedelta(days=1)))
    assert reload(db, unpaid.id).status == "expired"

    two = three_months(db, client, patient.user)
    care_package_renewal.renew_due_orders(db, at(reload(db, two).ends_on - timedelta(days=5)))
    paid_renewal = db.query(CarePackageOrder).filter_by(renews_order_id=two).one()
    pay.settle_order_payment(db, paid_renewal.id, paid_renewal.total_kobo, currency="NGN")
    with pytest.raises(orders.OrderError) as exc:
        cancel_svc.cancel(db, two, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, two, 2) + timedelta(days=1)))
    assert exc.value.code == "renewal_paid" and reload(db, two).status == "active"
    out = cancel_svc.cancel(db, paid_renewal.id, by="patient", reason=None, patient_id=patient.id)  # the renewal has not started: everything back
    assert out["outcome"] == "cancelled"
    (row,) = refund_rows(db, paid_renewal.id)
    assert row.suggested_amount_kobo == reload(db, paid_renewal.id).paid_kobo
    cancel_svc.cancel(db, two, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, two, 2) + timedelta(days=1)))  # now it may be
    assert reload(db, two).status == "cancelled"


# --- admin ---------------------------------------------------------------------------------------------------------------------------------
def test_an_admin_cancels_for_the_patient_audited_and_a_different_admin_must_approve_the_refund(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    support = make_admin(db, ["support"])
    r = client.post(f"{ADMIN}/{oid}/cancel", json={"reason": "Patient phoned"}, headers=auth_headers(support))
    assert r.status_code == 403  # no `bookings.cancel`
    admin = make_admin(db, ["super_admin"])
    assert client.post(f"{ADMIN}/{oid}/cancel", json={}, headers=auth_headers(admin)).status_code == 422  # a reason is required
    r = client.post(f"{ADMIN}/{oid}/cancel", json={"reason": "Patient phoned"}, headers=auth_headers(admin))
    assert r.status_code == 200, r.text
    detail = r.json()["order"]
    assert detail["cancellation"]["cancelled_by"] == "admin" and detail["cancelled_by_admin_id"] == str(admin.id)
    (row,) = refund_rows(db, oid)
    assert (row.origin, row.reason_code, row.requested_by_admin_id) == ("staff", "admin_cancelled", admin.id)
    from app.db.models.audit import AdminAuditLog
    audit = db.query(AdminAuditLog).filter_by(action="package_order.cancel", entity_id=str(oid)).one()
    assert audit.reason == "Patient phoned" and audit.admin_user_id == admin.id
    own = client.post(f"/api/v1/admin/refunds/{row.id}/approve", json={}, headers=auth_headers(admin))
    assert own.status_code == 403  # RF-D11: the admin who raised it cannot approve it
    other = make_admin(db, ["super_admin"])
    ok = client.post(f"/api/v1/admin/refunds/{row.id}/approve", json={}, headers=auth_headers(other))
    assert ok.status_code == 200, ok.text
    assert ok.json()["order"]["code"] == reload(db, oid).order_code and ok.json()["booking"] is None


def test_the_admin_preview_matches_the_patients(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    admin = make_admin(db, ["super_admin"])
    mine = client.get(f"{API}/orders/{oid}/cancellation-preview", headers=auth_headers(patient.user)).json()
    theirs = client.get(f"{ADMIN}/{oid}/cancellation-preview", headers=auth_headers(admin)).json()
    assert {k: mine[k] for k in ("refund_kobo", "months_used", "effective_on")} == {k: theirs[k] for k in ("refund_kobo", "months_used", "effective_on")}


# --- the refund goes through the existing flow, end to end -----------------------------------------------------------------------------------
def test_finance_approves_it_paystack_sends_it_and_the_order_records_what_left_exactly_once(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    order = reload(db, oid)
    fake_paystack.paid.add(order.paystack_reference)
    client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    (row,) = refund_rows(db, oid)
    admin = make_admin(db, ["super_admin"])  # 50,500,000 kobo is above Finance's own limit, so it needs a Super Admin (existing rule)
    r = client.post(f"/api/v1/admin/refunds/{row.id}/approve", json={"amount_naira": 504000}, headers=auth_headers(admin))  # Finance may lower it
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "approved" and r.json()["amount_naira"] == 504000.0
    assert refunds.dispatch_due(db) == 1
    assert len(fake_paystack.refunds) == 1
    (sent,) = fake_paystack.refunds.values()
    assert (sent["transaction_reference"], int(sent["amount"])) == (order.paystack_reference, 50_400_000)  # the order's own reference, the approved amount
    assert refunds.dispatch_due(db) == 0  # never sent twice
    body = fake_paystack.settle_refund(sent["id"], "processed")
    result = refunds.apply_refund_event(db, status="processed", transaction_reference=order.paystack_reference,
                                        paystack_refund_id=str(sent["id"]), amount_kobo=int(body["data"]["amount"]))
    assert result == "applied"
    again = refunds.apply_refund_event(db, status="processed", transaction_reference=order.paystack_reference,
                                       paystack_refund_id=str(sent["id"]), amount_kobo=int(body["data"]["amount"]))
    assert again == "duplicate"
    o, r2 = reload(db, oid), db.get(Refund, row.id)
    assert (r2.status, o.refund_kobo, o.payment_status, o.paid_kobo) == ("succeeded", 50_400_000, "paid", 50_500_000)
    kinds = sorted(n.type for n in db.query(Notification).filter_by(user_id=patient.user_id) if n.type.startswith("refund"))
    assert kinds == ["refund_completed", "refund_started"]  # the patient is told, once each
    view = client.get(f"{API}/orders/{oid}", headers=auth_headers(patient.user)).json()["cancellation"]["refund"]
    assert (view["status"], view["approved_kobo"], view["refunded_kobo"]) == ("succeeded", 50_400_000, 50_400_000)


def test_approving_more_than_the_order_paid_is_refused_and_a_second_open_refund_is_impossible(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    (row,) = refund_rows(db, oid)
    admin = make_admin(db, ["super_admin"])
    r = client.post(f"/api/v1/admin/refunds/{row.id}/approve", json={"amount_naira": 505001}, headers=auth_headers(admin))
    assert r.status_code == 422 and "left to refund" in r.json()["detail"]
    assert refunds.open_order_refund(db, reload(db, oid), reason_code="complaint", origin="staff", suggested_kobo=1) is None  # one open at a time
    from sqlalchemy.exc import IntegrityError
    db.add(Refund(order_id=oid, patient_id=patient.id, reason_code="other", origin="system", status="pending_approval", suggested_amount_kobo=1))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()


def test_a_wallet_refund_or_a_caregiver_take_back_is_refused_for_a_package(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    (row,) = refund_rows(db, oid)
    admin = make_admin(db, ["super_admin"])
    tb = client.post(f"/api/v1/admin/refunds/{row.id}/approve", json={"take_back_from_caregiver": True, "take_back_reason": "x"}, headers=auth_headers(admin))
    assert tb.status_code == 422 and "caregiver share" in tb.json()["detail"]
    settings.REFUND_WALLET_CREDIT_ENABLED = True
    try:
        w = client.post(f"/api/v1/admin/refunds/{row.id}/approve", json={"destination": "wallet"}, headers=auth_headers(admin))
    finally:
        settings.REFUND_WALLET_CREDIT_ENABLED = False
    assert w.status_code == 422 and "original payment method" in w.json()["detail"]
    assert db.get(Refund, row.id).status == "pending_approval"


def test_an_order_refund_shows_in_the_admin_queue_with_its_order_not_a_booking(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    admin = make_admin(db, ["super_admin"])
    items = client.get("/api/v1/admin/refunds", headers=auth_headers(admin)).json()["items"]
    mine = [i for i in items if i["order_id"] == str(oid)]
    assert len(mine) == 1 and mine[0]["booking_id"] is None and mine[0]["order_code"] == reload(db, oid).order_code
    assert mine[0]["suggested_amount_naira"] == 505000.0 and "approve" in mine[0]["available_actions"]
    detail = client.get(f"/api/v1/admin/refunds/{mine[0]['id']}", headers=auth_headers(admin)).json()
    assert detail["booking"] is None and detail["order"]["total_naira"] == 505000.0 and detail["order"]["months_used"] == 0
    assert detail["take_back_preview_naira"] is None and detail["needs_super_admin"] is False
    assert client.get(f"/api/v1/admin/refunds?order_id={oid}", headers=auth_headers(admin)).json()["total"] == 1


def test_a_cancelled_package_blocks_account_erasure_until_its_last_day(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, oid, 2) + timedelta(days=1)))
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update(
        {"cancel_effective_on": orders.home_today(datetime.utcnow()) + timedelta(days=3)})  # still serving its running month
    db.commit()
    db.query(Booking).filter(Booking.patient_id == patient.id).update({"status": BookingStatus.COMPLETED})  # the running visits are over: only the order itself is left to block
    db.commit()
    r = client.delete("/api/v1/auth/profile", headers=auth_headers(patient.user))
    assert r.status_code == 409 and "care package" in r.json()["detail"]
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update(
        {"cancel_effective_on": orders.home_today(datetime.utcnow()) - timedelta(days=2)})  # its last day has passed (two days: clear of the Lagos/UTC date edge)
    db.commit()
    assert "care package" not in str(client.delete("/api/v1/auth/profile", headers=auth_headers(patient.user)).json().get("detail", ""))


# --- review findings ------------------------------------------------------------------------------------------------------------------------
def test_a_cancelled_order_still_serves_its_used_months_and_its_dropouts_show_in_the_staffing_queue(db, client, patient, fake_paystack):
    oid, a, b = staffed_three(db, client, patient.user)
    cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, oid, 2) + timedelta(days=1)))
    first = [s for s in slots(db, oid) if s.month_index == 1][0]
    db.query(CarePackageSlot).filter(CarePackageSlot.id == first.id).update({"status": "unfilled"})  # a used month's position lost its carer
    db.commit()
    admin = make_admin(db)
    queue = client.get("/api/v1/admin/packages/staffing-queue", headers=auth_headers(admin)).json()["items"]
    assert any(i["slot_id"] == str(first.id) for i in queue)


def test_an_unpaid_renewal_that_was_in_fact_paid_is_settled_before_the_cancel_so_it_blocks_it(db, client, patient, fake_paystack):
    from app.services import care_package_renewal
    oid = three_months(db, client, patient.user)
    care_package_renewal.renew_due_orders(db, at(reload(db, oid).ends_on - timedelta(days=5)))
    renewal_order = db.query(CarePackageOrder).filter_by(renews_order_id=oid).one()
    fake_paystack.paid.add(renewal_order.paystack_reference)  # paid at Paystack, webhook not yet here
    with pytest.raises(orders.OrderError) as exc:
        cancel_svc.cancel(db, oid, by="patient", reason=None, patient_id=patient.id, now=at(month_start(db, oid, 2) + timedelta(days=1)))
    assert exc.value.code == "renewal_paid"
    assert reload(db, renewal_order.id).status == "active" and reload(db, oid).status == "active"  # nothing was expired


def test_a_payment_that_arrived_after_cancellation_can_be_refunded_by_staff_through_the_same_flow(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN")  # money on the old link, after the cancel
    o = reload(db, oid)
    assert (o.status, o.refund_required, o.payment_status) == ("cancelled", True, "paid")
    raiser, approver = make_admin(db), make_admin(db)
    body = {"amount_kobo": o.paid_kobo, "reason_code": "paid_after_cancellation", "note": "late payment"}
    assert client.post(f"{ADMIN}/{oid}/refund-request", json={**body, "amount_kobo": o.paid_kobo + 1}, headers=auth_headers(raiser)).status_code == 422
    r = client.post(f"{ADMIN}/{oid}/refund-request", json=body, headers=auth_headers(raiser))
    assert r.status_code == 201, r.text
    assert client.post(f"{ADMIN}/{oid}/refund-request", json=body, headers=auth_headers(raiser)).status_code == 409  # one open at a time
    assert client.post(f"/api/v1/admin/refunds/{r.json()['refund_id']}/approve", json={}, headers=auth_headers(raiser)).status_code == 403
    assert client.post(f"/api/v1/admin/refunds/{r.json()['refund_id']}/approve", json={}, headers=auth_headers(approver)).status_code == 200
    fake_paystack.paid.add(o.paystack_reference)
    assert refunds.dispatch_due(db) == 1
    (sent,) = fake_paystack.refunds.values()
    event = fake_paystack.settle_refund(sent["id"], "processed")
    refunds.apply_refund_event(db, status="processed", transaction_reference=o.paystack_reference, paystack_refund_id=str(sent["id"]),
                               amount_kobo=int(event["data"]["amount"]))
    done = reload(db, oid)
    assert (done.refund_kobo, done.refund_required) == (o.paid_kobo, False)  # all of it went back: the queue marker is cleared


def test_a_running_order_cannot_be_refunded_by_hand_and_the_wallet_is_not_offered_for_a_package(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    admin = make_admin(db)
    r = client.post(f"{ADMIN}/{oid}/refund-request", json={"amount_kobo": 1, "reason_code": "complaint"}, headers=auth_headers(admin))
    assert r.status_code == 422 and "cancelling" in r.json()["detail"]["message"]
    client.post(f"{API}/orders/{oid}/cancel", json={}, headers=auth_headers(patient.user))
    db.query(Refund).filter(Refund.order_id == oid).update({"status": "failed", "amount_kobo": 1000, "destination": "original_method"})
    db.commit()
    (item,) = [i for i in client.get(f"/api/v1/admin/refunds?status=failed&order_id={oid}", headers=auth_headers(admin)).json()["items"]]
    assert "switch_to_wallet" not in item["available_actions"]


def test_money_paystack_processed_outside_oakly_shows_in_the_orders_refunded_total(db, client, patient, fake_paystack):
    oid = three_months(db, client, patient.user)
    order = reload(db, oid)
    s = SessionLocal()
    try:
        subject = refunds.OrderPayment(s.get(CarePackageOrder, oid))
        refunds._record_outside_refund(s, subject, "777", 1_000_000, datetime.utcnow())
        s.commit()
    finally:
        s.close()
    assert reload(db, oid).refund_kobo == 1_000_000 and order.paid_kobo == 50_500_000
