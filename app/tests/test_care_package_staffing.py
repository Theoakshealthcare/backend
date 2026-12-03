"""Care package staffing (slice 4a): a paid order gets month-1 slots and one recurring child booking per slot, dispatched through the
ordinary waves; one provider never holds two slots of an order; the slot follows its child; settlement is idempotent and a staffing
failure never undoes a payment.
"""

import threading
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.db.models.booking import (
    Booking, BookingDispatchWave, BookingNotification, BookingStatus, CaregiverLocation, PaymentStatus,
)
from app.db.models.care_package_order import CarePackageOrder, CarePackagePayWeight
from app.db.models.care_package_slot import CarePackageSlot, derive
from app.db.models.caregiver import CaregiverSkill
from app.db.models.dropout import CaregiverDropout
from app.db.session import SessionLocal
from app.schemas.booking import BookingActionRequest
from app.services import care_package_payment as pay
from app.services import care_package_staffing as staffing
from app.services import dispatch
from app.services.booking import BookingActionForbidden, BookingService
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)

API = "/api/v1/packages"
LAT, LON = 6.4474, 3.4723
CARER_TASKS, NURSE_TASKS = ["laundry"], ["wound_dressing"]


@pytest.fixture
def patient(db):
    return make_patient(db)


def candidate(db, i=0, skill="caregiver"):
    """An approved caregiver with the skill, near the patient, with a fresh location."""
    cg = make_caregiver(db, approved=True)
    db.add(CaregiverSkill(caregiver_id=cg.id, service_type=skill))
    db.add(CaregiverLocation(caregiver_id=cg.id, latitude=LAT + 0.002 * (i + 1), longitude=LON, is_active=True, is_available=True,
                             updated_at=datetime.utcnow() - timedelta(minutes=1)))
    db.commit()
    return cg


def checkout(client, user, tasks=CARER_TASKS, conditions=(), tier="basic", term=1, **kw):
    payload = dict(idempotency_key=uuid.uuid4().hex, task_codes=list(tasks), condition_codes=list(conditions), term_months=term,
                   tier=tier, patient_address="12 Placeholder Street, Ikeja", patient_latitude=LAT, patient_longitude=LON,
                   patient_city="Lagos", patient_state="Lagos", booking_for="Myself", **kw)
    r = client.post(f"{API}/orders", json=payload, headers=auth_headers(user))
    assert r.status_code == 201, r.text
    return r.json()


def paid_order(db, client, user, **kw):
    """Create an order and settle it the way the webhook does. Returns the order id."""
    order = checkout(client, user, **kw)
    oid = uuid.UUID(order["id"])
    assert pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    return oid


def reload(db, order_id) -> CarePackageOrder:
    db.expire_all()
    return db.get(CarePackageOrder, order_id)


def slots(db, order_id):
    db.expire_all()
    return staffing.slots_of(db, order_id)


def child(db, slot) -> Booking:
    return db.get(Booking, slot.booking_id)


def accept(db, booking_id, caregiver_id):
    return BookingService(db).handle_booking_action(booking_id, caregiver_id, BookingActionRequest(action="accept"))


# --- what a paid order becomes -----------------------------------------------------------------------------------------------------
def test_a_paid_carer_order_gets_two_slots_each_with_one_recurring_child(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user)
    o = reload(db, oid)
    assert (o.status, o.payment_status) == ("active", "paid")
    rows = slots(db, oid)
    assert [(s.month_index, s.provider_kind, s.ordinal, s.status, s.provider_pay_kobo) for s in rows] == [
        (1, "carer", 1, "open", 6_800_000), (1, "carer", 2, "open", 6_800_000)]  # design section 8: 17,000,000 x 80% / 2
    for s in rows:
        b = child(db, s)
        assert b.package_slot_id == s.id and s.booking_id == b.id
        assert (b.service_type, b.channel, b.patient_id) == ("caregiver", "app", patient.id)
        assert (b.payment_status, b.status, b.dispatch_state) == (PaymentStatus.PAID, BookingStatus.PENDING, "dispatching")
        assert (b.total_amount_kobo, b.service_fee_kobo, b.platform_fee_kobo) == (6_800_000, 6_800_000, 0)
        assert b.earnings_terms["visit_share_percent"] == 100  # the credit at completion IS the share (design section 8)
        assert b.duration_minutes == 240 and s.visit_minutes == 240
        assert b.recurrence["pattern"] == "weekdays" and b.recurrence["visit_days"] == s.visit_days
        assert 20 <= s.visit_days <= 22  # weekdays of a 30-day term (22 from a Monday)
        assert (b.patient_address, b.patient_city, b.booking_for) == ("12 Placeholder Street, Ikeja", "Lagos", "Myself")
        assert b.assistance_type == "Laundry services"
        assert b.recurrence["start_local"] == settings.CARE_PACKAGE_SLOT_START_LOCAL
    assert o.pay_terms["monthly"]["units"][0]["provider_pay_kobo"] == 6_800_000


def test_a_nurse_order_makes_nurse_children_and_a_combo_makes_two_of_each(db, client, patient, fake_paystack):
    nurse = paid_order(db, client, patient.user, tasks=NURSE_TASKS)
    assert [(s.provider_kind, child(db, s).service_type) for s in slots(db, nurse)] == [("nurse", "nurse")] * 2

    combo = paid_order(db, client, patient.user, tasks=CARER_TASKS + NURSE_TASKS, conditions=["stroke"])
    rows = slots(db, combo)
    assert [(s.provider_kind, s.ordinal, child(db, s).service_type) for s in rows] == [
        ("carer", 1, "caregiver"), ("carer", 2, "caregiver"), ("nurse", 1, "nurse"), ("nurse", 2, "nurse")]
    assert {s.provider_pay_kobo for s in rows} == {7_900_000}  # 39,500,000 x 80% / 4 units
    carer_child, nurse_child = child(db, rows[0]), child(db, rows[2])
    assert carer_child.assistance_type == "Laundry services" and nurse_child.assistance_type == "Wound dressing"


def test_the_first_visit_never_starts_before_tomorrow_and_the_term_dates_are_left_as_sold(db, client, patient, fake_paystack):
    today = staffing.orders.home_today(datetime.utcnow())
    oid = paid_order(db, client, patient.user, starts_on=today.isoformat())
    o = reload(db, oid)
    assert o.starts_on == today  # unchanged
    for s in slots(db, oid):
        first = date.fromisoformat(child(db, s).recurrence["start_date"])
        assert first >= today + timedelta(days=1)


def test_first_start_is_the_later_of_starts_on_and_tomorrow():
    class O:  # only starts_on is read
        starts_on = date(2026, 12, 20)
    now = datetime(2026, 12, 1, 10, 0)
    assert staffing.first_start(O, now) == date(2026, 12, 20)
    O.starts_on = date(2026, 11, 28)
    assert staffing.first_start(O, now) == date(2026, 12, 2)


def test_the_schedule_and_the_pay_are_the_ones_the_order_was_sold_with(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    # after the sale: the pattern, the minutes, a pay weight and the cut all change
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_PATTERN", "daily")
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_VISIT_MINUTES", 60)
    db.query(CarePackagePayWeight).filter_by(kind="carer").update({"weight": 3})
    db.commit()
    oid = uuid.UUID(order["id"])
    assert pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    for s in slots(db, oid):
        b = child(db, s)
        assert (b.recurrence["pattern"], b.recurrence["minutes_per_day"], s.visit_minutes, s.provider_pay_kobo) == (
            "weekdays", 240, 240, 6_800_000)


# --- idempotency -------------------------------------------------------------------------------------------------------------------
def test_a_replayed_settlement_verify_or_sweep_never_makes_a_second_set(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    total = order["price"]["total_kobo"]
    assert pay.settle_order_payment(db, oid, total, currency="NGN") == pay.SettleOutcome.PAID
    for _ in range(3):
        assert pay.settle_order_payment(db, oid, total, currency="NGN") == pay.SettleOutcome.ALREADY_PAID
    assert staffing.staff_paid_orders(db) == 0
    assert len(slots(db, oid)) == 2 and db.query(Booking).filter(Booking.package_slot_id.isnot(None)).count() == 2


def test_create_month_slots_called_twice_makes_nothing_the_second_time(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user)
    order = reload(db, oid)
    assert staffing.create_month_slots(db, order, 1, datetime.utcnow()).created == []
    db.commit()
    assert len(slots(db, oid)) == 2


def test_six_simultaneous_settlements_make_two_children_not_twelve(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    oid, total = uuid.UUID(order["id"]), order["price"]["total_kobo"]
    barrier, out = threading.Barrier(6), []

    def run():
        s = SessionLocal()
        try:
            barrier.wait()
            out.append(pay.settle_order_payment(s, oid, total, currency="NGN").value)
        finally:
            s.close()

    threads = [threading.Thread(target=run) for _ in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == ["already_paid"] * 5 + ["paid"]
    assert len(slots(db, oid)) == 2


def test_a_staffing_failure_never_undoes_the_payment_and_the_sweep_staffs_the_order_later(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])

    def boom(*a, **kw):
        raise RuntimeError("staffing bug")

    monkeypatch.setattr(staffing, "create_month_slots", boom)
    assert pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    o = reload(db, oid)
    assert (o.status, o.payment_status, o.paid_kobo) == ("active", "paid", order["price"]["total_kobo"])  # still paid
    assert slots(db, oid) == []

    monkeypatch.undo()
    assert staffing.staff_paid_orders(db) == 1
    assert len(slots(db, oid)) == 2
    assert staffing.staff_paid_orders(db) == 0  # and a second run does nothing


def test_a_failure_halfway_through_staffing_leaves_no_orphan_slot_and_the_order_paid(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    real, calls = staffing.create_recurring_booking, {"n": 0}

    def second_child_fails(*a, **kw):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("database trouble on the second child")  # the first slot and child are already flushed
        return real(*a, **kw)

    monkeypatch.setattr(staffing, "create_recurring_booking", second_child_fails)
    assert pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    o = reload(db, oid)
    assert (o.status, o.payment_status) == ("active", "paid")
    assert slots(db, oid) == [] and db.query(Booking).filter(Booking.package_slot_id.isnot(None)).count() == 0  # all or nothing
    assert db.query(Booking).count() == 0

    monkeypatch.setattr(staffing, "create_recurring_booking", real)
    assert staffing.staff_paid_orders(db) == 1
    assert len(slots(db, oid)) == 2


def test_the_sweep_leaves_unpaid_expired_and_already_staffed_orders_alone(db, client, patient, fake_paystack):
    unpaid = checkout(client, patient.user)
    expired = checkout(client, patient.user)
    db.query(CarePackageOrder).filter(CarePackageOrder.id == uuid.UUID(expired["id"])).update({"status": "expired"})
    db.commit()
    done = paid_order(db, client, patient.user)
    assert staffing.staff_paid_orders(db) == 0
    assert slots(db, uuid.UUID(unpaid["id"])) == [] and slots(db, uuid.UUID(expired["id"])) == []
    assert len(slots(db, done)) == 2


def test_two_sweeps_at_once_staff_an_order_once(db, client, patient, fake_paystack, monkeypatch):
    order = checkout(client, patient.user)
    oid = uuid.UUID(order["id"])
    monkeypatch.setattr(staffing, "create_month_slots", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("down")))
    pay.settle_order_payment(db, oid, order["price"]["total_kobo"], currency="NGN")
    monkeypatch.undo()
    barrier, out = threading.Barrier(2), []

    def run():
        s = SessionLocal()
        try:
            barrier.wait()
            out.append(staffing.staff_paid_orders(s))
        finally:
            s.close()

    threads = [threading.Thread(target=run) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sum(out) == 1 and len(slots(db, oid)) == 2


# --- dispatch ----------------------------------------------------------------------------------------------------------------------
def test_the_children_are_offered_to_matching_caregivers_with_text_that_says_it_is_a_package(db, client, patient, fake_paystack):
    carers = [candidate(db, i) for i in range(3)]
    nurse = candidate(db, 9, skill="nurse")  # the wrong skill for a carer slot
    oid = paid_order(db, client, patient.user, term=6)
    rows = slots(db, oid)
    for s in rows:
        b = child(db, s)
        assert db.query(BookingDispatchWave).filter_by(booking_id=b.id).count() == 1  # wave 1 went out at settlement
        notes = db.query(BookingNotification).filter_by(booking_id=b.id, notification_type="new_booking").all()
        assert {n.caregiver_id for n in notes} == {c.id for c in carers} and nurse.id not in {n.caregiver_id for n in notes}
        assert all(n.title == "New care package slot" for n in notes)
        assert notes[0].message.startswith("Care package: Carer slot, month 1 of 6 (2 carers needed), 4-hour visits from ")


def test_an_ordinary_booking_offer_text_is_unchanged(db):
    from app.tests.factories import make_booking
    booking = make_booking(db, make_patient(db), payment_status=PaymentStatus.PAID)
    assert staffing.offer_label(db, booking) is None
    assert staffing.excluded_caregivers(db, booking) == set()


def test_the_push_names_the_package(db, client, patient, fake_paystack, expo):
    from app.db.models.push_token import PushToken
    cg = candidate(db)
    db.add(PushToken(user_id=cg.user_id, token="ExponentPushToken[pkg-1]", platform="ios"))
    db.commit()
    paid_order(db, client, patient.user)
    assert expo.messages and all(m["title"] == "New care package slot" and m["body"].startswith("Care package: Carer slot") for m in expo.messages)
    assert all(set(m["data"]) == {"type", "booking_id", "area", "scheduled_at"} for m in expo.messages)  # payload unchanged and minimal


# --- one provider, one slot --------------------------------------------------------------------------------------------------------
def test_a_caregiver_who_holds_one_slot_is_not_offered_the_other_and_cannot_accept_it(db, client, patient, fake_paystack):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    assert slots(db, oid)[0].status == "filled" and slots(db, oid)[0].caregiver_id == a.id

    assert a.id in staffing.excluded_caregivers(db, child(db, second)) and b.id not in staffing.excluded_caregivers(db, child(db, second))
    assert a.id not in [c["caregiver_id"] for c in dispatch.find_candidates(db, child(db, second))]
    # a was offered the second slot too (wave 1 went to both before anyone accepted): the server still refuses
    with pytest.raises(BookingActionForbidden) as exc:
        accept(db, second.booking_id, a.id)
    assert exc.value.code == "package_slot_already_held"
    accept(db, second.booking_id, b.id)
    assert [s.caregiver_id for s in slots(db, oid)] == [a.id, b.id]


def test_a_held_slot_drops_the_sibling_slot_offer_from_the_caregivers_home(db, client, patient, fake_paystack):
    # CG-N: wave 1 offers both slots to both candidates; once a holds one, the other leaves a's New Request list (b still sees it)
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)

    def offered(cg):
        r = client.get("/api/v1/caregiver/home", headers=auth_headers(cg.user))
        assert r.status_code == 200, r.text
        return {o["booking_id"] for o in r.json()["open_offers"]}

    assert offered(a) == offered(b) == {str(first.booking_id), str(second.booking_id)}
    accept(db, first.booking_id, a.id)
    assert offered(a) == set()  # the first is hers now (not an offer), the second is a sibling she may not take
    assert offered(b) == {str(second.booking_id)}


def test_a_held_slot_drops_the_sibling_slot_from_new_requests_and_notifications_too(db, client, patient, fake_paystack):
    # Sim pass 2, M-1: CG-N's rule on the two other lists the app shows offers in. Started on a Tuesday (no weekday leaks in).
    from app.tests.test_care_package_unfilled import next_tuesday
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user, starts_on=next_tuesday().isoformat())
    first, second = slots(db, oid)

    def new_requests(cg):
        r = client.get("/api/v1/booking/caregiver/bookings?status=new_requests", headers=auth_headers(cg.user))
        assert r.status_code == 200, r.text
        return {x["id"] for x in r.json()}

    def open_offer_notes(cg):
        r = client.get("/api/v1/booking/caregiver/notifications", headers=auth_headers(cg.user))
        assert r.status_code == 200, r.text
        return {n["booking_id"] for n in r.json() if n["response"] is None}

    both = {str(first.booking_id), str(second.booking_id)}
    assert new_requests(a) == new_requests(b) == open_offer_notes(a) == open_offer_notes(b) == both
    accept(db, first.booking_id, a.id)
    assert new_requests(a) == set() and open_offer_notes(a) == set()
    assert new_requests(b) == open_offer_notes(b) == {str(second.booking_id)}  # b may still take it
    held = client.get("/api/v1/booking/caregiver/notifications", headers=auth_headers(a.user)).json()
    assert [(n["booking_id"], n["response"]) for n in held] == [(str(first.booking_id), "accept")]  # her own slot's offer stays

    # CG-M unchanged: accepting the sibling is still refused with the same sentence
    r = client.post(f"/api/v1/booking/caregiver/action/{second.booking_id}", json={"action": "accept"}, headers=auth_headers(a.user))
    assert (r.status_code, r.json()["detail"]) == (403, "You already hold another slot of this care package")


def test_the_same_caregiver_may_hold_slots_of_two_different_orders(db, client, patient, fake_paystack):
    a = candidate(db)
    one, two = paid_order(db, client, patient.user), paid_order(db, client, patient.user)
    accept(db, slots(db, one)[0].booking_id, a.id)
    accept(db, slots(db, two)[0].booking_id, a.id)
    assert slots(db, one)[0].caregiver_id == slots(db, two)[0].caregiver_id == a.id


def test_two_simultaneous_accepts_of_both_slots_by_one_caregiver_give_it_only_one(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    barrier, out = threading.Barrier(2), []

    def run(booking_id):
        s = SessionLocal()
        try:
            barrier.wait()
            try:
                accept(s, booking_id, a.id)
                out.append("ok")
            except BookingActionForbidden as exc:
                out.append(exc.code)
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(x.booking_id,)) for x in (first, second)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(out) == ["ok", "package_slot_already_held"], out
    assert len([s for s in slots(db, oid) if s.caregiver_id == a.id]) == 1


def test_an_admin_cannot_assign_or_reassign_a_caregiver_to_a_second_slot_of_the_order(db, client, patient, fake_paystack):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    admin = make_admin(db)
    for body in ({"caregiver_id": str(a.id), "reason": "manual", "force": False}, {"caregiver_id": str(a.id), "reason": "manual", "force": True}):
        r = client.post(f"/api/v1/admin/bookings/{second.booking_id}/assign", json=body, headers=auth_headers(admin))
        assert r.status_code == 409, r.text
        assert "already holds another slot" in r.text
    accept(db, second.booking_id, b.id)
    # moving the second slot onto a is the same thing
    r = client.post(f"/api/v1/admin/bookings/{second.booking_id}/reassign", json={"caregiver_id": str(a.id), "reason": "manual"},
                    headers=auth_headers(admin))
    assert r.status_code == 409 and "already holds another slot" in r.text
    assert [s.caregiver_id for s in slots(db, oid)] == [a.id, b.id]


def test_the_database_itself_refuses_one_caregiver_in_two_slots_of_a_month(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    db.query(CarePackageSlot).filter_by(id=first.id).update({"caregiver_id": a.id, "status": "filled"})
    db.commit()
    with pytest.raises(IntegrityError):
        db.query(CarePackageSlot).filter_by(id=second.id).update({"caregiver_id": a.id, "status": "filled"})
        db.commit()
    db.rollback()
    # a finished slot under the same caregiver does not count (see the next test): only FILLED slots are unique
    db.query(CarePackageSlot).filter_by(id=second.id).update({"caregiver_id": a.id, "status": "done"})
    db.commit()


# --- the slot follows the child ----------------------------------------------------------------------------------------------------
def test_derive_covers_every_state_of_a_child():
    def b(**kw):
        base = dict(status=BookingStatus.PENDING, caregiver_id=None, dropout_state=None, dispatch_state="dispatching")
        return Booking(**{**base, **kw})
    cg = uuid.uuid4()
    assert derive(b()) == ("open", None)
    assert derive(b(dispatch_state="unmatched")) == ("unfilled", None)
    assert derive(b(), dropped_out=True) == ("replacing", None)
    assert derive(b(dropout_state="redispatching")) == ("replacing", None)
    assert derive(b(dispatch_state="unmatched"), dropped_out=True) == ("unfilled", None)
    for status in (BookingStatus.ACCEPTED, BookingStatus.EN_ROUTE, BookingStatus.IN_PROGRESS):
        assert derive(b(status=status, caregiver_id=cg, dispatch_state="matched")) == ("filled", cg)
    assert derive(b(status=BookingStatus.COMPLETED, caregiver_id=cg)) == ("done", cg)
    assert derive(b(status=BookingStatus.CANCELLED, caregiver_id=cg)) == ("void", None)  # a cancelled child holds nobody


def test_accept_fills_the_slot_and_a_dispatch_that_ends_unmatched_marks_it_unfilled(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    filled = slots(db, oid)[0]
    assert (filled.status, filled.caregiver_id) == ("filled", a.id) and filled.filled_at is not None

    # nobody is left for the second slot (a holds the first): the next tick ends the dispatch unmatched
    dispatch.dispatch_tick(db, datetime.utcnow() + timedelta(minutes=settings.DISPATCH_WAVE_MINUTES + 1))
    assert slots(db, oid)[1].status == "unfilled"


def test_a_dropout_makes_the_slot_replacing_and_the_replacement_fills_it_again(db, client, patient, fake_paystack):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    accept(db, first.booking_id, a.id)
    BookingService(db).handle_booking_action(first.booking_id, a.id, BookingActionRequest(action="cancel"))
    row = slots(db, oid)[0]
    assert (row.status, row.caregiver_id) == ("replacing", None)
    assert db.query(CaregiverDropout).filter_by(booking_id=first.booking_id).count() == 1
    accept(db, first.booking_id, b.id)
    row = slots(db, oid)[0]
    assert (row.status, row.caregiver_id) == ("filled", b.id)


def test_completion_and_cancellation_of_a_child_reach_its_slot(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    booking = child(db, first)
    booking.status = BookingStatus.COMPLETED
    db.commit()
    assert slots(db, oid)[0].status == "done" and slots(db, oid)[0].caregiver_id == a.id
    other = child(db, second)
    other.status = BookingStatus.CANCELLED
    db.commit()
    assert slots(db, oid)[1].status == "void"


def test_an_admin_force_assignment_fills_the_slot(db, client, patient, fake_paystack):
    cg = candidate(db)
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    r = client.post(f"/api/v1/admin/bookings/{first.booking_id}/assign",
                    json={"caregiver_id": str(cg.id), "reason": "manual", "force": True}, headers=auth_headers(make_admin(db)))
    assert r.status_code == 200, r.text
    assert (slots(db, oid)[0].status, slots(db, oid)[0].caregiver_id) == ("filled", cg.id)


# --- reads -------------------------------------------------------------------------------------------------------------------------
def test_staffing_state_is_derived_for_the_current_month():
    def s(month, status):
        return CarePackageSlot(month_index=month, status=status)
    assert staffing.staffing_state([]) == "unstaffed"
    assert staffing.staffing_state([s(1, "open"), s(1, "open")]) == "unstaffed"
    assert staffing.staffing_state([s(1, "filled"), s(1, "open")]) == "partial"
    assert staffing.staffing_state([s(1, "filled"), s(1, "done")]) == "full"
    assert staffing.staffing_state([s(1, "done"), s(1, "done"), s(2, "open"), s(2, "filled")]) == "partial"  # month 2 is the current one
    assert staffing.staffing_state([s(1, "void"), s(1, "void")]) == "unstaffed"


def test_the_patient_reads_the_staffing_of_a_paid_order_and_nothing_before(db, client, patient, fake_paystack):
    order = checkout(client, patient.user)
    seen = client.get(f"{API}/orders/{order['id']}", headers=auth_headers(patient.user)).json()
    assert seen["staffing"] is None and seen["care_team"] == []

    a = candidate(db)
    pay.settle_order_payment(db, uuid.UUID(order["id"]), order["price"]["total_kobo"], currency="NGN")
    seen = client.get(f"{API}/orders/{order['id']}", headers=auth_headers(patient.user)).json()
    assert seen["staffing"] == "unstaffed" and [(t["provider_kind"], t["ordinal"], t["status"], t["caregiver_name"]) for t in seen["care_team"]] == [
        ("carer", 1, "open", None), ("carer", 2, "open", None)]
    first = slots(db, uuid.UUID(order["id"]))[0]
    accept(db, first.booking_id, a.id)
    seen = client.get(f"{API}/orders/{order['id']}", headers=auth_headers(patient.user)).json()
    assert seen["staffing"] == "partial"
    team = seen["care_team"][0]
    assert (team["status"], team["caregiver_name"], team["booking_id"]) == ("filled", a.full_name, str(first.booking_id))
    assert set(team) == {"month_index", "provider_kind", "ordinal", "status", "caregiver_name", "booking_id"}  # no pay, no caregiver id


def test_the_admin_sees_the_slots_with_the_ones_needing_staff_first(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    accept(db, slots(db, oid)[0].booking_id, a.id)
    admin = make_admin(db)
    detail = client.get(f"/api/v1/admin/packages/orders/{oid}", headers=auth_headers(admin)).json()
    assert detail["staffing"] == "partial"
    assert [(s["ordinal"], s["status"]) for s in detail["slots"]] == [(2, "open"), (1, "filled")]  # open first
    assert detail["slots"][1]["caregiver_id"] == str(a.id) and detail["slots"][0]["provider_pay_kobo"] == 6_800_000


# --- review fixes -----------------------------------------------------------------------------------------------------------------
def test_a_series_that_closes_after_a_dropout_does_not_fail_when_the_caregiver_holds_the_other_slot(db, client, patient, fake_paystack):
    x = candidate(db)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, x.id)
    BookingService(db).handle_booking_action(first.booking_id, x.id, BookingActionRequest(action="cancel"))  # x leaves slot 1 part-way
    assert slots(db, oid)[0].caregiver_id is None
    accept(db, second.booking_id, x.id)  # slot 1 has no holder, so x may take slot 2 (the rule is about holders)
    # slot 1's unstaffed tail closes with x as its last caregiver (visit_days.close_series): must not hit the unique index
    booking = child(db, first)
    booking.caregiver_id, booking.status = x.id, BookingStatus.COMPLETED
    db.commit()
    rows = slots(db, oid)
    assert (rows[0].status, rows[0].caregiver_id) == ("done", x.id) and (rows[1].status, rows[1].caregiver_id) == ("filled", x.id)


def test_a_package_child_is_never_refunded_through_the_booking_refund_paths(db, client, patient, fake_paystack):
    from app.db.models.refund import Refund
    from app.services import refunds
    from app.services.booking_cancellation import flag_refund
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    admin = make_admin(db)

    # admin cancel with a refund is refused; without one it cancels the child and voids its slot
    body = {"reason_code": "other", "reason": "test", "refund": "full"}
    r = client.post(f"/api/v1/admin/bookings/{first.booking_id}/cancel", json=body, headers=auth_headers(admin))
    assert r.status_code == 422 and "package order" in r.text
    assert child(db, first).status == BookingStatus.ACCEPTED
    r = client.post(f"/api/v1/admin/bookings/{first.booking_id}/cancel", json={**body, "refund": "none"}, headers=auth_headers(admin))
    assert r.status_code == 200, r.text
    assert slots(db, oid)[0].status == "void"

    # the shared flag and the refund row creation are inert for a child; a staff-raised refund is refused
    booking = child(db, second)
    flag_refund(booking, "caregiver_cancelled", 6_800_000)
    db.commit()
    db.expire_all()
    booking = child(db, second)
    assert booking.refund_required is False and booking.refund_amount_kobo is None
    assert refunds.open_system_refund(db, booking, "caregiver_cancelled", 6_800_000) is None
    booking.status = BookingStatus.CANCELLED
    db.commit()
    with pytest.raises(refunds.RefundInvalid):
        refunds.request_refund(db, booking_id=booking.id, amount_kobo=1000, reason_code="complaint", note=None, admin=admin)
    assert db.query(Refund).count() == 0


def test_the_patient_never_sees_the_providers_share_as_a_price(db, client, patient, fake_paystack):
    a = candidate(db)
    oid = paid_order(db, client, patient.user)
    first = slots(db, oid)[0]
    accept(db, first.booking_id, a.id)
    mine = auth_headers(patient.user)
    detail = client.get(f"/api/v1/booking/booking/{first.booking_id}", headers=mine).json()
    listed = [b for b in client.get("/api/v1/booking/patient/bookings", headers=mine).json() if b["id"] == str(first.booking_id)][0]
    for view in (detail, listed):
        assert (view["total_amount"], view["service_fee"], view["platform_fee"]) == (0.0, 0.0, 0.0)
    cg = client.get(f"/api/v1/booking/booking/{first.booking_id}", headers=auth_headers(a.user)).json()
    assert cg["service_fee"] == 68000.0  # the caregiver still sees their month's pay


# --- the structured marker the caregiver app badges a package slot with -----------------------------------------------------------------
def _marker(kind="carer", month=1, term=6, needed=2):
    word = kind
    label = f"{word.capitalize()} slot, month {month} of {term} ({needed} {word}{'' if needed == 1 else 's'} needed)"
    return {"kind": kind, "slot_label": label, "month_index": month, "term_months": term,
            "term_label": f"{term} months" if term != 1 else "1 month", "slots_needed": needed}


def test_every_payload_the_caregiver_app_reads_carries_the_package_marker_of_a_child(db, client, patient, fake_paystack):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = paid_order(db, client, patient.user, term=6)
    first, second = slots(db, oid)
    mine, other = auth_headers(a.user), auth_headers(patient.user)
    expected = _marker(term=6)

    notifications = client.get("/api/v1/booking/caregiver/notifications", headers=mine).json()
    assert {n["booking_id"] for n in notifications} == {str(first.booking_id), str(second.booking_id)}
    assert all(n["booking"]["package"] == expected for n in notifications)
    requests = client.get("/api/v1/booking/caregiver/bookings", params={"status": "new_requests"}, headers=mine).json()
    assert len(requests) == 2 and all(r["package"] == expected for r in requests)
    offers = client.get("/api/v1/caregiver/home", headers=mine).json()["open_offers"]
    assert len(offers) == 2 and all(o["package"] == expected for o in offers)

    # the marker is the offer text's own words, so the two cannot drift
    message = notifications[0]["message"]
    assert message.startswith(f"Care package: {expected['slot_label']}, ")

    accepted = client.post(f"/api/v1/booking/caregiver/action/{first.booking_id}", json={"action": "accept"}, headers=mine)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["booking"]["package"] == expected
    detail = client.get(f"/api/v1/booking/booking/{first.booking_id}", headers=mine).json()
    assert detail["package"] == expected
    assert [r for r in client.get("/api/v1/booking/caregiver/bookings", headers=mine).json()
            if r["id"] == str(first.booking_id)][0]["package"] == expected
    home = client.get("/api/v1/caregiver/home", headers=mine).json()
    held = [v for v in home["today_visits"] + home["upcoming_visits"] if v["id"] == str(first.booking_id)]
    assert len(held) == 1 and held[0]["package"] == expected  # the accepted package job on Home carries the badge too
    # another caregiver, still holding only the offer of the second slot, sees the same
    assert client.get("/api/v1/caregiver/home", headers=auth_headers(b.user)).json()["open_offers"][0]["package"] == expected

    patient_view = client.get(f"/api/v1/booking/booking/{first.booking_id}", headers=other).json()
    listed = [x for x in client.get("/api/v1/booking/patient/bookings", headers=other).json() if x["id"] == str(first.booking_id)][0]
    for view in (patient_view, listed):
        assert view["package"] == expected
        assert (view["total_amount"], view["service_fee"], view["platform_fee"]) == (0.0, 0.0, 0.0)
    assert set(expected) == {"kind", "slot_label", "month_index", "term_months", "term_label", "slots_needed"}  # exactly these keys


def test_the_marker_names_the_kind_the_term_and_how_many_are_needed(db, client, patient, fake_paystack):
    candidate(db, 0, skill="nurse")
    oid = paid_order(db, client, patient.user, tasks=NURSE_TASKS, term=1)
    nurse_slots = [s for s in slots(db, oid) if s.provider_kind == "nurse"]
    marker = staffing.package_marker(db, child(db, nurse_slots[0]))
    assert marker is not None
    assert marker["kind"] == "nurse" and (marker["term_months"], marker["term_label"]) == (1, "1 month")
    assert marker["slot_label"] == f"Nurse slot, month 1 of 1 ({marker['slots_needed']} nurse{'' if marker['slots_needed'] == 1 else 's'} needed)"
    assert marker["slots_needed"] == len(nurse_slots)


def test_the_marker_carries_no_money_and_no_identity(db, client, patient, fake_paystack):
    candidate(db)
    oid = paid_order(db, client, patient.user)
    order = reload(db, oid)
    text = str(staffing.package_marker(db, child(db, slots(db, oid)[0])))
    for secret in (order.order_code, str(order.id), str(oid), "68000", "6800000", "provider_pay", "caregiver_id", patient.full_name):
        assert secret not in text


def test_an_ordinary_booking_has_no_marker_on_any_payload_and_costs_no_query(db, client):
    from sqlalchemy import event

    from app.tests.factories import make_booking
    cg = make_caregiver(db)
    patient = make_patient(db)
    booking = make_booking(db, patient, payment_status=PaymentStatus.PAID, dispatch_state="dispatching")
    db.add(BookingNotification(booking_id=booking.id, caregiver_id=cg.id, title="t", message="m", notification_type="new_booking"))
    db.commit()
    mine = auth_headers(cg.user)
    assert staffing.package_marker(db, booking) is None
    seen = []

    def record(conn, cursor, statement, *rest):
        seen.append(statement)

    engine = db.get_bind()
    event.listen(engine, "before_cursor_execute", record)
    try:
        staffing.package_marker(db, booking)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert seen == []  # no slot lookup for an ordinary booking

    assert client.get("/api/v1/booking/caregiver/notifications", headers=mine).json()[0]["booking"]["package"] is None
    assert client.get("/api/v1/booking/caregiver/bookings", params={"status": "new_requests"}, headers=mine).json()[0]["package"] is None
    assert client.get("/api/v1/caregiver/home", headers=mine).json()["open_offers"][0]["package"] is None
    assert client.get(f"/api/v1/booking/booking/{booking.id}", headers=auth_headers(patient.user)).json()["package"] is None
    accepted = client.post(f"/api/v1/booking/caregiver/action/{booking.id}", json={"action": "accept"}, headers=mine)
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["booking"]["package"] is None
    home = client.get("/api/v1/caregiver/home", headers=mine).json()
    visits = home["today_visits"] + home["upcoming_visits"]
    assert [v["id"] for v in visits] == [str(booking.id)] and visits[0]["package"] is None
