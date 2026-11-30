"""Paying a care package order: the webhook, the verify (reconcile) call, the pay-link, the expiry, and every money rule.

The rules under test: the one settlement function marks an order paid once (a replayed or simultaneous callback never processes
twice), the amount must equal the snapshot exactly, every transition runs under the order's row lock, a payment for an order that
cannot take it is flagged and never refunded or credited from here, and another patient can never read, pay or verify the order.
"""

import hashlib
import hmac
import json
import threading
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from app.core.config import settings
from app.db.models.care_package_order import CarePackageOrder
from app.db.session import SessionLocal
from app.services import care_package_payment as pay
from app.services.care_package_payment import SettleOutcome
from app.services.paystack import PaystackService
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)

API = "/api/v1/packages"
WEBHOOK = "/api/v1/payment/paystack/webhook"
TOTAL = 17_000_000


@pytest.fixture
def patient(db):
    return make_patient(db)


def checkout(client, user, **kw):
    payload = dict(idempotency_key=uuid.uuid4().hex, task_codes=["laundry"], term_months=1, tier="basic",
                   patient_address="12 Placeholder Street, Ikeja", patient_latitude=6.6018, patient_longitude=3.3515,
                   patient_city="Lagos", patient_state="Lagos", booking_for="Myself", **kw)
    r = client.post(f"{API}/orders", json=payload, headers=auth_headers(user))
    assert r.status_code == 201, r.text
    return r.json()


def reload(db, order_id) -> CarePackageOrder:
    db.expire_all()
    return db.get(CarePackageOrder, uuid.UUID(order_id))


def snapshot(o: CarePackageOrder):
    return (o.status, o.payment_status, o.paid_at, o.paid_kobo, o.paystack_fee_kobo, o.payment_failure_reason, o.refund_required,
            o.refund_required_reason, o.updated_at)


def charge(client, reference, amount=TOTAL, event="charge.success", signed=True, **data):
    data = {"currency": "NGN", **data}
    body = json.dumps({"event": event, "data": {"reference": reference, "amount": amount, "status": "success", **data}}).encode()
    sig = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest() if signed else "bad"
    return client.post(WEBHOOK, content=body, headers={"x-paystack-signature": sig})


def code(r) -> str:
    return r.json()["detail"]["code"]


def race(*jobs):
    barrier, results = threading.Barrier(len(jobs)), {}

    def run(i, job):
        s = SessionLocal()
        try:
            barrier.wait()
            try:
                results[i] = job(s)
            except Exception as exc:  # noqa: BLE001 - the outcome is what the test inspects
                results[i] = exc
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(i, j)) for i, j in enumerate(jobs)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return [results[i] for i in range(len(jobs))]


# --- the webhook settles an order, once ---------------------------------------------------------------------------------------------
def test_a_successful_charge_marks_the_order_paid_and_active(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    assert charge(client, order["paystack_reference"], fees=25_000).status_code == 200
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_kobo, o.paystack_fee_kobo) == ("active", "paid", TOTAL, 25_000)
    assert o.paid_at is not None and o.payment_failure_reason is None and o.refund_required is False
    seen = client.get(f"{API}/orders/{order['id']}", headers=auth_headers(patient.user)).json()
    assert (seen["status"], seen["payment_status"], seen["paid_kobo"], seen["payment_url"]) == ("active", "paid", TOTAL, None)


def test_a_replayed_webhook_changes_nothing(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    assert charge(client, order["paystack_reference"]).status_code == 200
    before = snapshot(reload(db, order["id"]))
    for _ in range(3):
        assert charge(client, order["paystack_reference"], fees=1).status_code == 200
    assert snapshot(reload(db, order["id"])) == before  # same paid_at, same fee, same updated_at: not processed again


def test_a_bad_signature_is_refused_and_touches_nothing(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    assert charge(client, order["paystack_reference"], signed=False).status_code == 400
    assert reload(db, order["id"]).payment_status == "pending"


def test_a_charge_for_a_reference_we_do_not_know_is_ignored(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    assert charge(client, "PKG_ZZZZZZZZ_deadbeef").status_code == 200
    assert reload(db, order["id"]).payment_status == "pending"


def test_two_simultaneous_callbacks_pay_the_order_once(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    out = race(*[(lambda s: pay.settle_order_payment(s, oid, TOTAL, currency="NGN")) for _ in range(6)])
    assert sorted(o.value for o in out) == ["already_paid"] * 5 + ["paid"], out
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_kobo) == ("active", "paid", TOTAL)


def test_the_webhook_and_the_verify_call_arriving_together_pay_it_once(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    fake_paystack.paid.add(order["paystack_reference"])
    out = race(lambda s: pay.settle_order_payment(s, oid, TOTAL, currency="NGN"), lambda s: pay.verify_and_settle(s, oid))
    assert [o for o in out if o == SettleOutcome.PAID] and all(o in (SettleOutcome.PAID, SettleOutcome.ALREADY_PAID) for o in out), out
    assert sum(o == SettleOutcome.PAID for o in out) == 1


def test_settlement_waits_for_the_order_row_lock(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    holder = SessionLocal()
    holder.execute(text("SELECT 1 FROM care_package_orders WHERE id = :i FOR UPDATE"), {"i": oid})  # someone else is mid-transition
    done, result = threading.Event(), {}

    def settle():
        s = SessionLocal()
        try:
            result["outcome"] = pay.settle_order_payment(s, oid, TOTAL, currency="NGN")
        finally:
            s.close()
            done.set()

    t = threading.Thread(target=settle)
    t.start()
    assert not done.wait(0.6)  # blocked on the row lock, not racing past it
    holder.rollback()
    holder.close()
    assert done.wait(10)
    t.join()
    assert result["outcome"] == SettleOutcome.PAID


# --- the amount must be the snapshot's ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("amount", [TOTAL - 1, TOTAL + 1, 0, 1, TOTAL * 100, None, str(TOTAL), True, float(TOTAL)])
def test_a_payment_of_any_other_amount_does_not_pay_the_order(db, client, patient, fake_paystack, amount):
    order = checkout(client, patient.user)
    assert charge(client, order["paystack_reference"], amount=amount).status_code == 200
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_at, o.paid_kobo) == ("pending_payment", "pending", None, None)
    assert o.payment_failure_reason.startswith(f"Amount mismatch: expected {TOTAL} kobo")
    assert (o.refund_required, o.refund_required_reason) == (True, "payment_amount_mismatch")  # Finance can see the unmatched money
    assert charge(client, order["paystack_reference"]).status_code == 200  # the right amount still settles it afterwards
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_kobo, o.payment_failure_reason) == ("active", "paid", TOTAL, None)
    assert o.refund_required is True  # a person clears the flag; settling never hides unmatched money


def test_the_amount_is_checked_against_the_snapshot_not_the_live_price(db, client, patient, fake_paystack):
    from app.db.models.care_package import CarePackagePlan

    order = checkout(client, patient.user)
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    plan.monthly_price_kobo = 20_000_000
    db.commit()
    charge(client, order["paystack_reference"], amount=20_000_000)
    assert reload(db, order["id"]).payment_status == "pending"
    charge(client, order["paystack_reference"], amount=TOTAL)
    assert reload(db, order["id"]).payment_status == "paid"


def test_a_failed_charge_records_why_and_leaves_the_order_payable(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    assert charge(client, order["paystack_reference"], event="charge.failed", gateway_response="Declined").status_code == 200
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.payment_failure_reason) == ("pending_payment", "pending", "Declined")
    assert charge(client, order["paystack_reference"]).status_code == 200
    assert reload(db, order["id"]).payment_status == "paid"
    assert charge(client, order["paystack_reference"], event="charge.failed", gateway_response="Declined").status_code == 200
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.payment_failure_reason) == ("active", "paid", None)  # a paid order is never touched


# --- the verify (reconcile) call ----------------------------------------------------------------------------------------------------
def verify(client, user, order_id):
    return client.post(f"{API}/orders/{order_id}/verify-payment", headers=auth_headers(user))


def test_verify_says_pending_until_paystack_says_paid_then_settles_once(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    r = verify(client, patient.user, order["id"])
    assert r.status_code == 200 and r.json()["outcome"] == "pending" and r.json()["order"]["payment_status"] == "pending"
    fake_paystack.paid.add(order["paystack_reference"])
    r = verify(client, patient.user, order["id"])
    assert r.json()["outcome"] == "paid" and r.json()["order"]["status"] == "active" and r.json()["order"]["paid_kobo"] == TOTAL
    before = snapshot(reload(db, order["id"]))
    asked = len(fake_paystack.verified)
    r = verify(client, patient.user, order["id"])
    assert r.json()["outcome"] == "already_paid" and snapshot(reload(db, order["id"])) == before
    assert len(fake_paystack.verified) == asked  # a paid order is not even sent to Paystack again


def test_verify_after_the_webhook_is_a_no_op(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    charge(client, order["paystack_reference"])
    assert verify(client, patient.user, order["id"]).json()["outcome"] == "already_paid"


def test_verify_when_paystack_cannot_be_asked_is_a_503_not_a_no(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {"status": False, "unreachable": True})
    r = verify(client, patient.user, order["id"])
    assert r.status_code == 503 and code(r) == "payment_check_unavailable"
    assert reload(db, order["id"]).payment_status == "pending"


def test_verify_reports_a_mismatch_for_review_and_never_pays(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {
        "status": True, "data": {"status": "success", "amount_kobo": TOTAL - 100, "fees_kobo": None}})
    r = verify(client, patient.user, order["id"])
    assert r.status_code == 200 and r.json()["outcome"] == "amount_mismatch" and r.json()["order"]["payment_status"] == "pending"
    assert reload(db, order["id"]).payment_failure_reason.startswith("Amount mismatch")


# --- a payment the order can no longer take ----------------------------------------------------------------------------------------
def expire(db, order_id):
    o = reload(db, order_id)
    o.payment_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    assert pay.expire_unpaid_orders(db) == 1


def money_tables(db):
    return (db.execute(text("SELECT count(*) FROM refunds")).scalar(), db.execute(text("SELECT count(*) FROM patient_transactions")).scalar(),
            db.execute(text("SELECT count(*) FROM patient_refund_requests")).scalar())


def test_money_arriving_after_the_order_expired_is_recorded_and_flagged_never_refunded(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    expire(db, order["id"])
    assert reload(db, order["id"]).status == "expired"
    assert charge(client, order["paystack_reference"], fees=10).status_code == 200
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_kobo, o.refund_required, o.refund_required_reason) == (
        "expired", "paid", TOTAL, True, "paid_after_expiry")  # not reinstated; a person must decide
    assert money_tables(db) == (0, 0, 0)  # nothing refunded, credited or queued from here
    seen = client.get(f"{API}/orders/{order['id']}", headers=auth_headers(patient.user)).json()
    assert seen["refund_required"] is True and seen["status"] == "expired" and seen["payment_url"] is None
    before = snapshot(reload(db, order["id"]))
    assert charge(client, order["paystack_reference"]).status_code == 200
    assert snapshot(reload(db, order["id"])) == before


def test_money_for_an_order_that_cannot_take_it_by_verify_says_paid_after_expiry(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    expire(db, order["id"])
    fake_paystack.paid.add(order["paystack_reference"])
    r = verify(client, patient.user, order["id"])
    assert r.json()["outcome"] == "paid_after_expiry" and r.json()["order"]["refund_required"] is True
    assert money_tables(db) == (0, 0, 0)


def test_a_cancelled_order_that_gets_paid_is_flagged_not_reactivated(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    o = reload(db, order["id"])
    o.status = "cancelled"
    db.commit()
    charge(client, order["paystack_reference"])
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.refund_required, o.refund_required_reason) == ("cancelled", "paid", True, "paid_after_cancellation")


# --- expiry ------------------------------------------------------------------------------------------------------------------------
def test_only_unpaid_orders_past_their_window_expire_and_a_second_run_does_nothing(db, client, patient, fake_paystack):
    late, fresh, paid = (checkout(client, patient.user) for _ in range(3))
    charge(client, paid["paystack_reference"])
    for o in (late, paid):
        row = reload(db, o["id"])
        row.payment_expires_at = datetime.utcnow() - timedelta(hours=1)
        db.commit()
    assert pay.expire_unpaid_orders(db) == 1
    assert [reload(db, o["id"]).status for o in (late, fresh, paid)] == ["expired", "pending_payment", "active"]
    assert pay.expire_unpaid_orders(db) == 0


def test_an_order_paid_just_before_the_sweep_is_left_alone(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    row = reload(db, order["id"])
    row.payment_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    assert pay.settle_order_payment(db, row.id, TOTAL, currency="NGN") == SettleOutcome.PAID  # the payment won
    assert pay.expire_unpaid_orders(db) == 0
    assert reload(db, order["id"]).status == "active"


def test_the_sweep_skips_an_order_someone_else_holds_the_lock_on(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    row = reload(db, order["id"])
    row.payment_expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit()
    holder = SessionLocal()
    holder.execute(text("SELECT 1 FROM care_package_orders WHERE id = :i FOR UPDATE"), {"i": row.id})
    try:
        assert pay.expire_unpaid_orders(db) == 0
    finally:
        holder.rollback()
        holder.close()
    assert pay.expire_unpaid_orders(db) == 1


# --- the pay-link --------------------------------------------------------------------------------------------------------------------
def link(client, user, order_id, **kw):
    return client.post(f"{API}/orders/{order_id}/payment-link", headers=auth_headers(user), **kw)


def test_the_pay_link_is_the_stored_one_and_makes_no_second_paystack_transaction(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    r = link(client, patient.user, order["id"])
    assert r.status_code == 200 and r.json()["payment_url"] == order["payment_url"]
    assert r.json()["payment_access_code"] == order["payment_access_code"]
    assert len(fake_paystack.initialised) == 1 and fake_paystack.verified == [order["paystack_reference"]]  # asked first whether it was paid
    assert link(client, patient.user, order["id"], json={"channels": ["card"]}).json()["payment_url"] == order["payment_url"]  # first link wins


def test_an_order_with_no_stored_link_gets_one_made_and_kept(db, client, patient, fake_paystack):
    fake_paystack.fail_init = "down"
    order = checkout(client, patient.user)
    assert order["payment_url"] is None
    fake_paystack.fail_init = None
    r = link(client, patient.user, order["id"], json={"channels": ["bank_transfer"]})
    assert r.status_code == 200 and r.json()["payment_url"]
    assert fake_paystack.initialised[-1]["channels"] == ["bank_transfer"] and fake_paystack.initialised[-1]["amount"] == TOTAL
    assert reload(db, order["id"]).paystack_authorization_url == r.json()["payment_url"]


def test_paystack_refusing_the_link_is_a_503_and_changes_nothing(db, client, patient, fake_paystack):
    fake_paystack.fail_init = "down"
    order = checkout(client, patient.user)
    before = snapshot(reload(db, order["id"]))
    r = link(client, patient.user, order["id"])
    assert r.status_code == 503 and code(r) == "payment_link_unavailable"
    assert snapshot(reload(db, order["id"])) == before


def test_an_order_paid_with_a_late_webhook_is_settled_and_told_so_instead_of_offering_another_link(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    fake_paystack.paid.add(order["paystack_reference"])
    r = link(client, patient.user, order["id"])
    assert r.status_code == 409 and code(r) == "order_already_paid"
    assert reload(db, order["id"]).payment_status == "paid"


def test_the_pay_link_is_refused_once_paid_expired_or_past_the_window(db, client, patient, fake_paystack):
    paid, expired, lapsed = (checkout(client, patient.user) for _ in range(3))
    charge(client, paid["paystack_reference"])
    r = link(client, patient.user, paid["id"])
    assert r.status_code == 409 and code(r) == "order_already_paid"
    expire(db, expired["id"])
    r = link(client, patient.user, expired["id"])
    assert r.status_code == 409 and code(r) == "order_not_payable"
    row = reload(db, lapsed["id"])
    row.payment_expires_at = datetime.utcnow() - timedelta(minutes=1)  # past the window, the sweep has not run yet
    db.commit()
    r = link(client, patient.user, lapsed["id"])
    assert r.status_code == 409 and code(r) == "payment_window_expired"


def test_the_pay_link_when_paystack_cannot_be_asked_issues_nothing(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {"status": False, "unreachable": True})
    r = link(client, patient.user, order["id"])
    assert r.status_code == 503 and code(r) == "payment_check_unavailable"


def test_a_second_link_request_while_the_first_is_running_is_told_to_retry(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    holder = SessionLocal()
    key = pay._lock_key(uuid.UUID(order["id"]))
    holder.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": key})
    try:
        r = link(client, patient.user, order["id"])
        assert r.status_code == 409 and code(r) == "payment_link_in_progress"
    finally:
        holder.rollback()
        holder.close()
    assert link(client, patient.user, order["id"]).status_code == 200


def test_simultaneous_link_requests_never_make_a_second_reference_or_a_stray_order(db, client, patient, fake_paystack):
    fake_paystack.fail_init = "down"
    order = checkout(client, patient.user)
    fake_paystack.fail_init = None
    user_id = patient.user.id
    from app.db.models.user import User

    def job(s):
        return pay.issue_link(s, s.get(User, user_id), uuid.UUID(order["id"]))

    out = race(*[job for _ in range(5)])
    won = [r for r in out if isinstance(r, CarePackageOrder)]
    assert won and all(getattr(e, "code", None) == "payment_link_in_progress" for e in out if not isinstance(e, CarePackageOrder)), out
    assert {p["reference"] for p in fake_paystack.initialised} == {order["paystack_reference"]} and len(fake_paystack.initialised) == 1
    assert db.query(CarePackageOrder).count() == 1


# --- another patient -----------------------------------------------------------------------------------------------------------------
def test_another_patient_can_neither_see_pay_link_nor_verify_an_order(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    stranger = make_patient(db)
    for r in (client.get(f"{API}/orders/{order['id']}", headers=auth_headers(stranger.user)), link(client, stranger.user, order["id"]),
              verify(client, stranger.user, order["id"])):
        assert r.status_code == 404 and code(r) == "order_not_found"
    assert make_caregiver(db) and link(client, make_caregiver(db).user, order["id"]).status_code == 403
    assert fake_paystack.verified == []  # a stranger's request never reaches Paystack
    fake_paystack.paid.add(order["paystack_reference"])
    assert verify(client, patient.user, order["id"]).json()["outcome"] == "paid"
    assert reload(db, order["id"]).patient_id == patient.id


def test_a_payment_settles_only_the_order_it_is_for(db, client, patient, fake_paystack):
    mine, other = checkout(client, patient.user), checkout(client, make_patient(db).user)
    charge(client, mine["paystack_reference"])
    assert (reload(db, mine["id"]).payment_status, reload(db, other["id"]).payment_status) == ("paid", "pending")


# --- an unmatched payment stays visible to Finance ---------------------------------------------------------------------------------
def test_a_mismatched_payment_flags_the_order_hides_the_link_and_survives_expiry(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    charge(client, order["paystack_reference"], amount=TOTAL - 1)
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_kobo, o.refund_required, o.refund_required_reason) == (
        "pending_payment", "pending", None, True, "payment_amount_mismatch")
    seen = client.get(f"{API}/orders/{order['id']}", headers=auth_headers(patient.user)).json()
    assert seen["refund_required"] is True and seen["payment_url"] is None  # its reference was already charged: no link to pay again
    r = link(client, patient.user, order["id"])
    assert r.status_code == 409 and code(r) == "payment_under_review" and fake_paystack.verified == []
    expire(db, order["id"])  # the sweep expires it, but Finance still sees it
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.refund_required, o.refund_required_reason) == ("expired", "pending", True, "payment_amount_mismatch")
    assert "Amount mismatch" in o.payment_failure_reason
    assert money_tables(db) == (0, 0, 0)  # still nothing refunded or credited from here
    admin = client.get("/api/v1/admin/packages/orders?refund_required=true", headers=auth_headers(make_admin(db, ("finance",)))).json()
    assert [i["id"] for i in admin["items"]] == [order["id"]]


@pytest.mark.parametrize("currency", ["USD", "ngn", "", None])
def test_a_charge_in_another_currency_is_a_mismatch_even_for_the_right_number(db, client, patient, fake_paystack, currency):
    order = checkout(client, patient.user)
    assert charge(client, order["paystack_reference"], currency=currency).status_code == 200
    o = reload(db, order["id"])
    assert (o.status, o.payment_status, o.paid_at, o.refund_required, o.refund_required_reason) == (
        "pending_payment", "pending", None, True, "payment_amount_mismatch")
    assert f"paystack reported {TOTAL} {currency}" in o.payment_failure_reason


def test_a_charge_with_no_currency_field_at_all_is_a_mismatch(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    body = json.dumps({"event": "charge.success", "data": {"reference": order["paystack_reference"], "amount": TOTAL, "status": "success"}}).encode()
    sig = hmac.new(settings.PAYSTACK_SECRET_KEY.encode(), body, hashlib.sha512).hexdigest()
    assert client.post(WEBHOOK, content=body, headers={"x-paystack-signature": sig}).status_code == 200
    assert reload(db, order["id"]).payment_status == "pending" and reload(db, order["id"]).refund_required is True


def test_verify_checks_the_currency_too(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {
        "status": True, "data": {"status": "success", "amount_kobo": TOTAL, "currency": "USD", "fees_kobo": None}})
    r = verify(client, patient.user, order["id"])
    assert r.json()["outcome"] == "amount_mismatch" and r.json()["order"]["payment_status"] == "pending"
    assert reload(db, order["id"]).refund_required is True


def test_the_pay_link_checks_the_currency_of_a_payment_it_finds(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {
        "status": True, "data": {"status": "success", "amount_kobo": TOTAL, "currency": "USD", "fees_kobo": None}})
    r = link(client, patient.user, order["id"])
    assert r.status_code == 409 and code(r) == "payment_under_review" and reload(db, order["id"]).payment_status == "pending"
