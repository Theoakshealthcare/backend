"""Care package visits (slice 5): the specialist and add-on visit rows created at payment, the date an admin sets (which creates and
dispatches a child booking of the visit's service type), the visit following its child, assignment by skill, a drop-out that reopens the
same child, skip and lapse, the money guards, and the patient and admin reads.
"""

import threading
import uuid
from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import Booking, BookingNotification, BookingStatus, PaymentStatus
from app.db.models.care_package_order import CarePackageOrder, CarePackagePayWeight
from app.db.models.care_package_visit import CarePackageVisit, derive
from app.db.models.caregiver import CaregiverSkill, CaregiverTransaction
from app.db.models.dropout import CaregiverDropout
from app.db.models.refund import Refund
from app.db.session import SessionLocal
from app.schemas.booking import BookingActionRequest
from app.services import admin_notify, dispatch
from app.services import care_package_payment as pay
from app.services import care_package_visits as visits
from app.services import email as email_service
from app.services.booking import BookingActionForbidden, BookingService
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_admin_notify import Outbox
from app.tests.test_care_package_staffing import accept, candidate, checkout, paid_order, reload

ADMIN, API = "/api/v1/admin/packages/visits", "/api/v1/packages"
CARER, NURSE = ["laundry"], ["wound_dressing"]
GOLD_PICK = [{"kinds": ["nutritionist", "physiotherapist"], "kind": "physiotherapist"}]  # Carers Gold: ONE of the two each month


@pytest.fixture
def patient(db):
    return make_patient(db)


@pytest.fixture
def boss(db):
    return make_admin(db)


@pytest.fixture
def outbox(monkeypatch):
    box = Outbox()
    import httpx
    monkeypatch.setattr(email_service, "_transport", httpx.MockTransport(box.handler))
    monkeypatch.setattr(settings, "RESEND_KEY", "re_placeholder_not_a_secret")
    monkeypatch.setattr(settings, "EMAILS_FROM_EMAIL", "noreply@example.test")
    monkeypatch.setattr(settings, "ADMIN_NOTIFY_EMAIL", "")
    monkeypatch.setattr(admin_notify, "_send_inline", True)
    return box


def gold_order(db, client, user, term=1, addons=(), pick=GOLD_PICK, **kw):
    """A paid Carers Gold order: two carers and one specialist visit a month (the patient's pick), plus any add-ons."""
    return paid_order(db, client, user, tier="gold", term=term, addon_codes=list(addons), specialist_choices=pick, **kw)


def rows(db, order_id):
    db.expire_all()
    return visits.visits_of(db, order_id)


def at(days, hour=10):
    return (datetime.utcnow() + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)


def date_it(client, admin, visit_id, when):
    return client.put(f"{ADMIN}/{visit_id}", json={"scheduled_for": when.isoformat() + "Z"}, headers=auth_headers(admin))


def child_of(db, visit):
    db.expire_all()
    return db.get(Booking, db.get(CarePackageVisit, visit.id).booking_id)


def fresh(db, visit):
    db.expire_all()
    return db.get(CarePackageVisit, visit.id)


def start_and_complete(db, booking, cg, minutes_on_site=60):
    b = db.get(Booking, booking.id)
    b.status, b.actual_start_time = BookingStatus.IN_PROGRESS, datetime.utcnow() - timedelta(minutes=minutes_on_site)
    db.commit()
    return BookingService(db).handle_booking_action(booking.id, cg.id, BookingActionRequest(action="complete"))


# --- the rows made at payment -------------------------------------------------------------------------------------------------------
def test_a_paid_gold_order_gets_one_pending_visit_with_the_patients_pick_and_its_pay_share(db, client, patient, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    assert (v.month_index, v.kind, v.source, v.ordinal, v.status) == (1, "physiotherapist", "plan", 1, "pending_schedule")
    assert v.provider_pay_kobo == 5_866_666  # design section 8: 17,600,000 / 3 units (2 carers + 1 visit)
    assert (v.booking_id, v.scheduled_for, v.caregiver_id) == (None, None, None) and v.duration_minutes == 60


def test_every_month_of_the_term_gets_its_rows_and_an_addon_is_paid_after_the_cut_not_from_the_pool(db, client, patient, fake_paystack):
    oid = gold_order(db, client, patient.user, term=3, addons=["doctor_visit"])
    got = rows(db, oid)
    assert [(v.month_index, v.kind, v.source) for v in got] == [
        (1, "doctor", "addon"), (1, "physiotherapist", "plan"), (2, "doctor", "addon"), (2, "physiotherapist", "plan"),
        (3, "doctor", "addon"), (3, "physiotherapist", "plan")]
    assert {v.provider_pay_kobo for v in got if v.source == "addon"} == {4_000_000}  # 5,000,000 x 80%
    assert {v.provider_pay_kobo for v in got if v.source == "plan"} == {5_866_666}


def test_a_combo_premium_order_makes_each_of_its_four_specialist_visits(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user, tasks=CARER + NURSE, conditions=["stroke"], tier="premium")
    got = rows(db, oid)
    assert sorted((v.kind, v.ordinal) for v in got) == [("nutritionist", 1), ("nutritionist", 2), ("physiotherapist", 1), ("physiotherapist", 2)]
    assert {v.provider_pay_kobo for v in got} == {4_850_000}  # 38,800,000 / 8 units


def test_a_plan_with_no_visits_makes_no_rows(db, client, patient, fake_paystack):
    assert rows(db, paid_order(db, client, patient.user)) == []  # Carers Basic: two carers, nothing else


def test_the_rows_are_built_from_the_sale_not_from_a_later_weight_or_cut(db, client, patient, fake_paystack):
    order = checkout(client, patient.user, tier="gold", specialist_choices=GOLD_PICK)
    db.query(CarePackagePayWeight).filter_by(kind="physiotherapist").update({"weight": 4})
    db.commit()
    oid = uuid.UUID(order["id"])
    pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN")
    [v] = rows(db, oid)
    assert v.provider_pay_kobo == 5_866_666  # the weight in force at the sale (1.0), not 4


def test_a_replayed_settlement_or_a_second_create_makes_no_second_set(db, client, patient, fake_paystack):
    order = checkout(client, patient.user, tier="gold", term=2, specialist_choices=GOLD_PICK)
    oid, total = uuid.UUID(order["id"]), order["price"]["total_kobo"]
    pay.settle_order_payment(db, oid, total, currency="NGN")
    for _ in range(2):
        pay.settle_order_payment(db, oid, total, currency="NGN")
    assert visits.create_rows(db, reload(db, oid)) == 0
    db.commit()
    assert len(rows(db, oid)) == 2
    assert visits.sweep_missing_rows(db) == 0


def test_a_failure_making_the_rows_never_undoes_the_payment_and_the_sweep_makes_them_later(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user, tier="gold", specialist_choices=GOLD_PICK)
    oid = uuid.UUID(order["id"])
    real = visits.create_rows
    monkeypatch.setattr(visits, "create_rows", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("visit bug")))
    assert pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    o = reload(db, oid)
    assert (o.status, o.payment_status) == ("active", "paid") and rows(db, oid) == []
    assert db.query(Booking).filter(Booking.package_slot_id.isnot(None)).count() == 2  # staffing was not affected either
    monkeypatch.setattr(visits, "create_rows", real)
    assert visits.sweep_missing_rows(db) == 1 and len(rows(db, oid)) == 1
    assert visits.sweep_missing_rows(db) == 0


def test_the_visit_length_is_sixty_minutes_or_the_catalogue_rows_longer_minimum(db):
    assert visits.visit_minutes(db, "physiotherapist") == 60 and visits.visit_minutes(db, "nutritionist") == 60  # its row starts at 30


# --- the patient reads their visits ----------------------------------------------------------------------------------------------------
def test_the_patient_sees_their_visits_without_any_pay_and_nobody_else_can(db, client, patient, fake_paystack):
    oid = gold_order(db, client, patient.user, addons=["doctor_visit"])
    r = client.get(f"{API}/orders/{oid}/visits", headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["order_id"] == str(oid) and [(v["kind"], v["source"], v["status"], v["kind_label"]) for v in body["visits"]] == [
        ("doctor", "addon", "pending_schedule", "Doctor"), ("physiotherapist", "plan", "pending_schedule", "Physiotherapist")]
    assert all(v["scheduled_for"] is None and v["provider_name"] is None and v["booking_id"] is None for v in body["visits"])
    assert "provider_pay_kobo" not in r.text and "pay" not in " ".join(body["visits"][0])
    other = make_patient(db)
    assert client.get(f"{API}/orders/{oid}/visits", headers=auth_headers(other.user)).status_code == 404


def test_an_unpaid_order_has_no_visits_yet(db, client, patient, fake_paystack):
    order = checkout(client, patient.user, tier="gold", specialist_choices=GOLD_PICK)
    assert client.get(f"{API}/orders/{order['id']}/visits", headers=auth_headers(patient.user)).json()["visits"] == []


# --- the admin dates a visit: a child booking, dispatched ------------------------------------------------------------------------------
def test_dating_a_visit_creates_one_paid_child_of_the_visits_service_type_and_offers_it_by_skill(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    physio, nurse_only = candidate(db, 0, "physiotherapist"), candidate(db, 1, "nurse")
    r = date_it(client, boss, v.id, at(3))
    assert r.status_code == 200, r.text
    item = r.json()
    assert (item["status"], item["needs_date"], item["required_skill"], item["booking_id"]) == ("dispatching", False, "physiotherapist", item["booking_id"])
    b = child_of(db, v)
    assert (b.package_visit_id, b.package_slot_id, b.service_type, b.channel, b.patient_id) == (v.id, None, "physiotherapist", "app", patient.id)
    assert (b.status, b.payment_status, b.dispatch_state, b.recurrence) == (BookingStatus.PENDING, PaymentStatus.PAID, "dispatching", None)
    assert (b.total_amount_kobo, b.service_fee_kobo, b.platform_fee_kobo) == (5_866_666, 5_866_666, 0)
    assert b.earnings_terms["visit_share_percent"] == 100 and b.duration_minutes == 60
    assert (b.patient_address, b.patient_city, b.booking_for) == ("12 Placeholder Street, Ikeja", "Lagos", "Myself")
    assert fresh(db, v).scheduled_for == b.scheduled_date
    offers = db.query(BookingNotification).filter_by(booking_id=b.id, notification_type="new_booking").all()
    assert [o.caregiver_id for o in offers] == [physio.id]  # only a physiotherapist is offered it, not a nurse
    assert offers[0].title == "New care package slot" and offers[0].message.startswith("Care package: Physiotherapist visit for PKG-")
    code = reload(db, oid).order_code
    assert code in offers[0].message
    assert nurse_only.id not in {o.caregiver_id for o in offers}


def test_the_date_must_be_ahead_inside_the_months_window_and_the_visit_pending(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user, term=2)
    [m1, m2] = rows(db, oid)
    soon = date_it(client, boss, m1.id, datetime.utcnow() + timedelta(minutes=5))
    assert (soon.status_code, soon.json()["detail"]["code"]) == (422, "date_in_past")
    past = date_it(client, boss, m1.id, at(-2))
    assert (past.status_code, past.json()["detail"]["code"]) == (422, "date_in_past")
    early = date_it(client, boss, m2.id, at(3))  # month 2 starts a month after the term
    assert (early.status_code, early.json()["detail"]["code"]) == (422, "date_outside_month")
    late = date_it(client, boss, m1.id, at(45))
    assert (late.status_code, late.json()["detail"]["code"]) == (422, "date_outside_month")
    assert "month 1" in late.json()["detail"]["message"]
    assert db.query(Booking).filter(Booking.package_visit_id.isnot(None)).count() == 0  # nothing was created by any refusal
    assert date_it(client, boss, m1.id, at(3)).status_code == 200
    again = date_it(client, boss, m1.id, at(4))
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "visit_not_schedulable")
    assert db.query(Booking).filter(Booking.package_visit_id.isnot(None)).count() == 1


def test_only_an_admin_who_may_dispatch_can_date_and_only_one_who_may_cancel_can_skip(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    support = make_admin(db, roles=("support",))
    assert date_it(client, support, v.id, at(3)).status_code == 403
    assert client.post(f"{ADMIN}/{v.id}/skip", json={"reason": "patient away"}, headers=auth_headers(support)).status_code == 403
    assert client.get(ADMIN, headers=auth_headers(support)).status_code == 200  # reading needs bookings.read only
    assert client.get(ADMIN, headers=auth_headers(patient.user)).status_code in (401, 403)
    assert date_it(client, boss, uuid.uuid4(), at(3)).json()["detail"]["code"] == "visit_not_found"


def test_an_unpaid_or_inactive_order_cannot_have_a_visit_dated(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update({"status": "cancelled"})
    db.commit()
    r = date_it(client, boss, v.id, at(3))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "order_not_active")


def test_two_admins_dating_the_same_visit_at_once_make_one_child(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    barrier, out = threading.Barrier(2), []

    def run(day):
        s = SessionLocal()
        try:
            barrier.wait()
            try:
                visits.set_date(s, v.id, at(day), s.get(type(boss), boss.id))
                out.append("ok")
            except visits.VisitError as exc:
                out.append(exc.code)
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(d,)) for d in (3, 4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == ["ok", "visit_not_schedulable"]
    assert db.query(Booking).filter(Booking.package_visit_id == v.id).count() == 1


# --- the visit follows its child ---------------------------------------------------------------------------------------------------------
def test_accept_schedules_the_visit_and_completing_credits_exactly_the_share_through_the_existing_earnings(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    cg = candidate(db, 0, "physiotherapist")
    date_it(client, boss, v.id, at(3))
    b = child_of(db, v)
    accept(db, b.id, cg.id)
    got = fresh(db, v)
    assert (got.status, got.caregiver_id) == ("scheduled", cg.id) and got.filled_at is not None
    start_and_complete(db, b, cg)
    done = fresh(db, v)
    assert (done.status, done.caregiver_id) == ("done", cg.id)
    [tx] = db.query(CaregiverTransaction).filter_by(booking_id=b.id, type="earning").all()
    assert tx.amount == 5_866_666  # the share, whole: visit_share_percent 100 on a service_fee equal to the share
    assert db.query(Refund).count() == 0


def test_a_visit_nobody_accepts_becomes_unfilled_and_an_admin_assigns_one_with_the_skill(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))  # nobody holds the skill: wave 1 offers no one
    dispatch.dispatch_tick(db, datetime.utcnow() + timedelta(minutes=settings.DISPATCH_ESCALATE_MINUTES + 1))
    assert fresh(db, v).status == "unfilled"
    q = client.get(ADMIN, headers=auth_headers(boss)).json()
    assert [(i["status"], i["booking_id"] is not None) for i in q["items"]] == [("unfilled", True)]

    b = child_of(db, v)
    nurse_cg = candidate(db, 0, "nurse")
    wrong = client.post(f"/api/v1/admin/bookings/{b.id}/assign", json={"caregiver_id": str(nurse_cg.id), "reason": "try", "force": True},
                        headers=auth_headers(boss))
    assert wrong.status_code == 409 and "physiotherapist" in wrong.json()["detail"]  # skill checked, forced or not
    physio = candidate(db, 1, "physiotherapist")
    ok = client.post(f"/api/v1/admin/bookings/{b.id}/assign", json={"caregiver_id": str(physio.id), "reason": "manual", "force": True},
                     headers=auth_headers(boss))
    assert ok.status_code == 200, ok.text
    got = fresh(db, v)
    assert (got.status, got.caregiver_id) == ("scheduled", physio.id)


def test_the_provider_dropping_out_reopens_the_same_visit_for_a_replacement_with_no_refund(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    first, second = candidate(db, 0, "physiotherapist"), candidate(db, 1, "physiotherapist")
    date_it(client, boss, v.id, at(3))
    b = child_of(db, v)
    accept(db, b.id, first.id)
    assert fresh(db, v).status == "scheduled"
    BookingService(db).handle_booking_action(b.id, first.id, BookingActionRequest(action="cancel"))
    db.expire_all()
    b = db.get(Booking, b.id)
    assert (b.status, b.caregiver_id, b.dispatch_state, b.refund_required, b.dropout_state) == (BookingStatus.PENDING, None, "dispatching", False, None)
    got = fresh(db, v)
    assert (got.status, got.caregiver_id, got.booking_id) == ("dispatching", None, b.id)  # the same child: "dispatching again"
    assert db.query(Refund).count() == 0 and db.query(CaregiverDropout).filter_by(booking_id=b.id, caregiver_id=first.id).count() == 1
    accept(db, b.id, second.id)
    assert fresh(db, v).caregiver_id == second.id and fresh(db, v).status == "scheduled"
    with pytest.raises(BookingActionForbidden):
        accept(db, b.id, first.id)  # the dropped-out provider is not offered it again
    assert reload(db, oid).status == "active"  # the order is untouched


# --- skip -----------------------------------------------------------------------------------------------------------------------------------
def test_skipping_a_dated_visit_cancels_its_child_with_no_charge_or_refund_and_is_final(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    cg = candidate(db, 0, "physiotherapist")
    date_it(client, boss, v.id, at(3))
    b = child_of(db, v)
    accept(db, b.id, cg.id)
    r = client.post(f"{ADMIN}/{v.id}/skip", json={"reason": "patient is away that week"}, headers=auth_headers(boss))
    assert r.status_code == 200, r.text
    assert (r.json()["status"], r.json()["skipped_reason"]) == ("skipped", "patient is away that week")
    db.expire_all()
    b = db.get(Booking, b.id)
    assert (b.status, b.cancel_reason, b.refund_required) == (BookingStatus.CANCELLED, "package_visit_skipped", False)
    assert db.query(Refund).count() == 0 and db.query(CaregiverTransaction).count() == 0
    assert db.query(BookingNotification).filter_by(booking_id=b.id, caregiver_id=cg.id, title="Visit cancelled").count() == 1
    assert fresh(db, v).status == "skipped" and fresh(db, v).recorded_by_admin_id == boss.id
    again = client.post(f"{ADMIN}/{v.id}/skip", json={"reason": "again"}, headers=auth_headers(boss))
    assert (again.status_code, again.json()["detail"]["code"]) == (409, "visit_already_closed")
    redate = date_it(client, boss, v.id, at(4))
    assert (redate.status_code, redate.json()["detail"]["code"]) == (409, "visit_not_schedulable")


def test_a_visit_with_no_date_can_be_skipped_and_one_in_progress_or_done_cannot(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user, term=2)
    [m1, m2] = rows(db, oid)
    assert client.post(f"{ADMIN}/{m2.id}/skip", json={"reason": "no need this month"}, headers=auth_headers(boss)).status_code == 200
    assert fresh(db, m2).status == "skipped" and fresh(db, m2).booking_id is None
    cg = candidate(db, 0, "physiotherapist")
    date_it(client, boss, m1.id, at(3))
    b = child_of(db, m1)
    accept(db, b.id, cg.id)
    bb = db.get(Booking, b.id)
    bb.status, bb.actual_start_time = BookingStatus.IN_PROGRESS, datetime.utcnow()
    db.commit()
    r = client.post(f"{ADMIN}/{m1.id}/skip", json={"reason": "too late"}, headers=auth_headers(boss))
    assert (r.status_code, r.json()["detail"]["code"]) == (409, "visit_in_progress")


def test_an_admin_cancelling_the_child_in_the_booking_console_frees_the_visit_for_a_new_date_and_the_old_child_stays_guarded(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))
    old = child_of(db, v)
    r = client.post(f"/api/v1/admin/bookings/{old.id}/cancel", json={"reason": "wrong day", "reason_code": "other", "refund": "none"},
                    headers=auth_headers(boss))
    assert r.status_code == 200, r.text
    got = fresh(db, v)
    assert (got.status, got.booking_id, got.scheduled_for) == ("pending_schedule", None, None)
    refused = client.post(f"/api/v1/admin/bookings/{old.id}/cancel", json={"reason": "x", "reason_code": "other", "refund": "full"},
                          headers=auth_headers(boss))
    assert refused.status_code in (409, 422)
    assert date_it(client, boss, v.id, at(5)).status_code == 200
    new = child_of(db, v)
    assert new.id != old.id and fresh(db, v).status == "dispatching"
    assert db.query(Booking).filter(Booking.package_visit_id == v.id).count() == 2
    assert db.get(Booking, old.id).package_visit_id == v.id  # the old child keeps its link, so every guard still covers it


# --- lapse at month end ------------------------------------------------------------------------------------------------------------------
def test_a_visit_nobody_took_lapses_after_its_month_with_an_admin_mail_and_nothing_is_refunded_or_credited(db, client, patient, boss, outbox, fake_paystack):
    oid = gold_order(db, client, patient.user, term=2)
    [m1, m2] = rows(db, oid)
    date_it(client, boss, m1.id, at(3))  # offered, nobody holds the skill
    order = reload(db, oid)
    end = visits.month_ends_at(order, 1)
    assert visits.lapse_due(db, end - timedelta(minutes=5)) == 0  # not over yet (month end plus six hours)
    assert fresh(db, m1).status == "dispatching"

    assert visits.lapse_due(db, end + timedelta(minutes=5)) == 1  # month 1 only: month 2 has not ended
    one, two = fresh(db, m1), fresh(db, m2)
    assert (one.status, two.status) == ("lapsed", "pending_schedule") and one.lapsed_at is not None
    b = db.get(Booking, one.booking_id)
    assert (b.status, b.cancel_reason, b.refund_required) == (BookingStatus.CANCELLED, "package_visit_lapsed", False)
    assert db.query(Refund).count() == 0 and db.query(CaregiverTransaction).count() == 0
    assert reload(db, oid).status == "active"
    assert visits.lapse_due(db, end + timedelta(days=1)) == 0  # idempotent: a lapsed visit is final
    assert fresh(db, m1).status == "lapsed"


def test_an_undated_visit_lapses_too_and_the_admins_who_assign_are_mailed_the_order_code_only(db, client, patient, boss, outbox, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    order = reload(db, oid)
    assert visits.lapse_due(db, visits.month_ends_at(order, 1) + timedelta(hours=1)) == 1
    assert fresh(db, v).status == "lapsed" and fresh(db, v).booking_id is None
    [mail] = outbox.mails
    assert boss.email.lower() in str(mail).lower()
    text = str(mail)
    assert order.order_code in text and "12 Placeholder" not in text and patient.full_name not in text


def test_a_visit_a_provider_accepted_is_not_lapsed_by_the_sweep(db, client, patient, boss, outbox, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    cg = candidate(db, 0, "physiotherapist")
    date_it(client, boss, v.id, at(3))
    accept(db, child_of(db, v).id, cg.id)
    assert visits.lapse_due(db, visits.month_ends_at(reload(db, oid), 1) + timedelta(days=2)) == 0
    assert fresh(db, v).status == "scheduled" and outbox.mails == []


def test_two_lapse_sweeps_at_once_lapse_a_visit_once(db, client, patient, boss, outbox, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))
    when = visits.month_ends_at(reload(db, oid), 1) + timedelta(hours=1)
    barrier, out = threading.Barrier(2), []

    def run():
        s = SessionLocal()
        try:
            barrier.wait()
            out.append(visits.lapse_due(s, when))
        finally:
            s.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(out) == 1 and len(outbox.mails) == 1


def test_month_windows_follow_the_term_and_the_last_month_ends_on_the_orders_end_date(db, client, patient, fake_paystack):
    oid = gold_order(db, client, patient.user, term=3)
    o = reload(db, oid)
    (s1, e1), (s2, e2), (s3, e3) = (visits.month_window(o, k) for k in (1, 2, 3))
    assert s1 == o.starts_on and s2 == e1 + timedelta(days=1) and s3 == e2 + timedelta(days=1) and e3 == o.ends_on


# --- the money and booking guards ----------------------------------------------------------------------------------------------------------
def test_the_patient_cannot_cancel_or_move_a_visit_and_sees_no_amount_on_it(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))
    b = child_of(db, v)
    h = auth_headers(patient.user)
    cancel = client.post(f"/api/v1/booking/{b.id}/cancel", headers=h)
    assert cancel.status_code == 409 and cancel.json()["detail"]["code"] == "package_booking", cancel.text
    move = client.post(f"/api/v1/booking/{b.id}/reschedule", json={"new_scheduled_date": at(6).isoformat() + "Z"}, headers=h)
    assert move.status_code == 409 and move.json()["detail"]["code"] == "package_booking", move.text
    got = client.get(f"/api/v1/booking/booking/{b.id}", headers=h).json()
    assert (got["total_amount"], got["service_fee"], got["platform_fee"]) == (0, 0, 0)  # the provider's share is never shown as a price
    listed = [r for r in client.get("/api/v1/booking/patient/bookings", headers=h).json() if r["id"] == str(b.id)]
    assert len(listed) == 1 and (listed[0]["total_amount"], listed[0]["service_fee"], listed[0]["platform_fee"]) == (0.0, 0.0, 0.0)


def test_a_visit_child_never_reaches_the_booking_refund_paths(db, client, patient, boss, fake_paystack):
    from app.services import booking_cancellation, earnings, refunds
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))
    b = child_of(db, v)
    assert b.is_package_child
    booking_cancellation.flag_refund(b, "caregiver_cancelled", 100)
    assert b.refund_required is False and refunds.open_system_refund(db, b, "caregiver_cancelled", 100) is None
    assert earnings.credit_late_cancel(db, b, 1_000_000) is None
    with pytest.raises(refunds.RefundInvalid):
        refunds.request_refund(db, booking_id=b.id, amount_kobo=100, reason_code="other", note=None, admin=boss)
    full = client.post(f"/api/v1/admin/bookings/{b.id}/cancel", json={"reason": "x", "reason_code": "other", "refund": "full"},
                       headers=auth_headers(boss))
    assert full.status_code == 422 and db.query(Refund).count() == 0


def test_the_whatsapp_booking_list_never_shows_a_visit_child(db, client, patient, boss, fake_paystack):
    from app.channels.whatsapp import my_bookings
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))
    b = child_of(db, v)
    from sqlalchemy import select
    shown = db.execute(select(Booking.id).where(my_bookings._visible_filter(db, patient.user_id))).scalars().all()
    assert b.id not in shown


# --- the admin queue --------------------------------------------------------------------------------------------------------------------------
def test_the_queue_lists_what_needs_an_admin_first_filters_and_masks_the_patient(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user, term=2, addons=["doctor_visit"])
    got = rows(db, oid)
    dated = next(v for v in got if v.month_index == 1 and v.kind == "doctor")
    date_it(client, boss, dated.id, at(3))
    q = client.get(ADMIN, headers=auth_headers(boss)).json()
    assert q["total"] == 4 and [i["status"] for i in q["items"]] == ["pending_schedule", "pending_schedule", "pending_schedule", "dispatching"]
    assert all(i["order_code"] == reload(db, oid).order_code for i in q["items"])
    first = q["items"][0]
    assert first["needs_date"] and first["booking_id"] is None and first["month_starts_on"] <= first["month_ends_on"]
    assert first["patient"]["masked"] is False
    only_doctor = client.get(ADMIN, params={"kind": "doctor", "status": "dispatching"}, headers=auth_headers(boss)).json()
    assert [i["id"] for i in only_doctor["items"]] == [str(dated.id)] and only_doctor["items"][0]["dispatch_state"] == "dispatching"
    assert client.get(ADMIN, params={"order_id": str(uuid.uuid4())}, headers=auth_headers(boss)).json()["total"] == 0
    assert client.get(ADMIN, params={"status": "bogus"}, headers=auth_headers(boss)).status_code == 422
    support = make_admin(db, roles=("support",))
    masked = client.get(ADMIN, headers=auth_headers(support)).json()["items"][0]["patient"]
    assert masked["masked"] is True and masked["full_name"] != patient.full_name


# --- the pure derive -------------------------------------------------------------------------------------------------------------------------
def test_derive_maps_a_child_to_the_visit_status():
    b = Booking(status=BookingStatus.PENDING, caregiver_id=None, dispatch_state="dispatching")
    assert derive(b) == ("dispatching", None, False)
    b.dispatch_state = "unmatched"
    assert derive(b)[0] == "unfilled"
    cg = uuid.uuid4()
    b.status, b.caregiver_id = BookingStatus.ACCEPTED, cg
    assert derive(b) == ("scheduled", cg, False)
    b.status = BookingStatus.COMPLETED
    assert derive(b) == ("done", cg, False)
    b.status = BookingStatus.CANCELLED
    assert derive(b) == ("pending_schedule", None, True)


# --- review fixes -------------------------------------------------------------------------------------------------------------------------
def test_two_addons_of_one_kind_get_their_own_ordinals():
    class O:
        pay_terms = {"monthly": {"units": []}, "addon_visits": [
            {"visit_kind": "doctor", "provider_pay_kobo": 4_000_000}, {"visit_kind": "doctor", "provider_pay_kobo": 3_000_000},
            {"visit_kind": "nurse", "provider_pay_kobo": 2_400_000}]}
    assert [(u["kind"], u["ordinal"], u["pay"]) for u in visits._units_of(O)] == [
        ("doctor", 1, 4_000_000), ("doctor", 2, 3_000_000), ("nurse", 1, 2_400_000)]


def test_a_provider_who_lost_the_skill_after_the_offer_cannot_accept_a_visit(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    cg = candidate(db, 0, "physiotherapist")
    date_it(client, boss, v.id, at(3))
    db.query(CaregiverSkill).filter_by(caregiver_id=cg.id, service_type="physiotherapist").delete()
    db.commit()
    with pytest.raises(BookingActionForbidden) as exc:
        accept(db, child_of(db, v).id, cg.id)
    assert exc.value.code == "package_skill_missing"


def test_the_patients_verify_payment_never_shows_the_providers_share_for_a_visit(db, client, patient, boss, fake_paystack):
    oid = gold_order(db, client, patient.user)
    [v] = rows(db, oid)
    date_it(client, boss, v.id, at(3))
    r = client.post(f"/api/v1/booking/booking/{child_of(db, v).id}/verify-payment", headers=auth_headers(patient.user))
    assert r.status_code == 200 and r.json()["amount_paid"] == 0, r.text


def test_the_sweep_leaves_a_carer_only_order_and_an_ended_one_alone(db, client, patient, fake_paystack):
    paid_order(db, client, patient.user)  # Carers Basic: owes no visit
    assert visits.sweep_missing_rows(db) == 0
    oid = gold_order(db, client, patient.user)
    db.query(CarePackageVisit).filter(CarePackageVisit.order_id == oid).delete()
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update({"starts_on": datetime.utcnow().date() - timedelta(days=60),
                                                                          "ends_on": datetime.utcnow().date() - timedelta(days=30)})
    db.commit()
    assert visits.sweep_missing_rows(db) == 0 and rows(db, oid) == []
