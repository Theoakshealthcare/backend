"""A care package slot nobody fills (design 11, question 6): the admin alert after the grace days, the term extended by the unstaffed days with
make-up care on the position's last-month child, and the patient's option, after 14 days, to cancel the place (or the whole order when every
place is empty) for a refund REQUEST that Finance approves. Integer kobo, nothing counted twice, never more than was paid, race-safe.
"""

import threading
from datetime import date, datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import Booking, BookingStatus
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.care_package_slot import CarePackageSlot
from app.db.models.notification import Notification
from app.db.models.refund import Refund
from app.db.models.visit_day import BookingVisitDay
from app.db.session import SessionLocal
from app.services import admin_notify
from app.services import care_package_cancel as cancel_svc
from app.services import care_package_orders as orders
from app.services import care_package_payment as pay
from app.services import care_package_rollover as rollover
from app.services import care_package_unfilled as unfilled
from app.services import care_package_visits as visits
from app.tests.factories import auth_headers, make_admin, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_care_package_renewal import CHOICE
from app.tests.test_care_package_visits import boss, outbox  # noqa: F401  (fixtures)
from app.db.models.booking import BookingNotification
from app.tests.test_care_package_staffing import API, candidate, reload, slots
from app.tests.test_care_package_staffing import paid_order as _paid_order
from app.tests.test_care_package_staffing import accept as _accept

ADMIN = "/api/v1/admin/packages/orders"


@pytest.fixture
def patient(db):
    return make_patient(db)


@pytest.fixture
def mails(monkeypatch):
    sent = []
    monkeypatch.setattr(admin_notify, "notify_package_order", lambda event, order_id, code: sent.append((event, order_id, code)))
    return sent


@pytest.fixture
def clock(monkeypatch):
    """Pin "today" (Lagos) for the endpoints, which read the real clock: ``clock(day)``."""
    real = orders.home_today

    def pin(day: date):
        monkeypatch.setattr(orders, "home_today", lambda now=None: day)

    yield pin
    monkeypatch.setattr(orders, "home_today", real)


def offer(db, booking_id, caregiver_id):
    """Record the dispatch offer a caregiver needs before accepting (the candidates are made after the order, so wave 1 missed them)."""
    db.add(BookingNotification(booking_id=booking_id, caregiver_id=caregiver_id, title="Offer", message="Care package slot",
                               notification_type="new_booking"))
    db.commit()


def accept(db, booking_id, caregiver_id):
    offer(db, booking_id, caregiver_id)
    return _accept(db, booking_id, caregiver_id)


def at(day, hour=9):
    return datetime.combine(day, datetime.min.time()) + timedelta(hours=hour)


def first_day(db, oid):
    return reload(db, oid).starts_on


def child(db, slot):
    db.expire_all()
    return db.get(Booking, slot.booking_id)


def day_rows(db, booking_id):
    db.expire_all()
    return db.query(BookingVisitDay).filter_by(booking_id=booking_id).order_by(BookingVisitDay.day_index).all()


def month1(db, oid):
    return [s for s in slots(db, oid) if s.month_index == 1]


def refund_rows(db, oid):
    db.expire_all()
    return db.query(Refund).filter(Refund.order_id == oid).order_by(Refund.created_at).all()


def notices(db, user_id):
    db.expire_all()
    return db.query(Notification).filter_by(user_id=user_id, type="package_staffing").order_by(Notification.created_at).all()


def run(db, day):
    return unfilled.sweep(db, at(day))


def next_tuesday() -> date:
    """The first Tuesday from tomorrow (Lagos), by whatever "today" is now (the real one, or the one ``clock`` pinned)."""
    tomorrow = orders.home_today(datetime.utcnow()) + timedelta(days=1)
    return tomorrow + timedelta(days=(1 - tomorrow.weekday()) % 7)


def paid_order(db, client, user, **kw):
    """A paid order that starts on a TUESDAY, whatever day the suite runs on. Without a start date an order starts tomorrow, and the slots
    visit on weekdays only, so the weekday of the run leaked into the counts: a Saturday or Sunday start moves the first visit to Monday
    (every count from the first visit day, the 14 days before the refund option, the extension, came out one or two days short), and a
    last visit that falls on a weekend ends the recipe on the Friday before. A Tuesday start keeps the first visit on the start day and
    the sold last day, plus up to five make-up days, on a weekday."""
    kw.setdefault("starts_on", next_tuesday().isoformat())
    return _paid_order(db, client, user, **kw)


def gold(db, client, user, term=3):
    return paid_order(db, client, user, term=term, tier="gold", addon_codes=[], specialist_choices=[CHOICE])


# --- the pure rules --------------------------------------------------------------------------------------------------------------------
D = date(2026, 12, 7)


@pytest.mark.parametrize("filled, today, expected", [
    (None, D, 0),                          # the first visit day itself is not over
    (None, D + timedelta(days=1), 1),
    (None, D + timedelta(days=5), 5),
    (D, D + timedelta(days=9), 0),         # filled on the first day: nothing lost
    (D + timedelta(days=4), D + timedelta(days=9), 4),  # the fill day counts as staffed
    (None, D + timedelta(days=60), 30),    # never past month 1's last day (D + 29)
    (D + timedelta(days=45), D + timedelta(days=60), 30),
    (None, D - timedelta(days=2), 0),      # before it starts
])
def test_lost_days_counts_whole_days_up_to_the_fill_or_today(filled, today, expected):
    assert unfilled.lost_days(D, filled, D + timedelta(days=29), today) == expected


class _O:  # the order fields the money rules read
    def __init__(self, term, monthly, discount, units, addons=0):
        self.term_months, self.monthly_package_kobo, self.monthly_addons_kobo = term, monthly, addons
        self.subtotal_kobo = (monthly + addons) * term
        self.discount_kobo = min(discount, self.subtotal_kobo)
        self.total_kobo = self.subtotal_kobo - self.discount_kobo
        self.order_code = "PKG-TEST"
        self.pay_terms = {"monthly": {"units": units}}


def _units(slots_, visits_=0, w="1"):
    return ([{"unit": "slot", "kind": "carer", "ordinal": i, "weight": w} for i in range(1, slots_ + 1)]
            + [{"unit": "visit", "kind": "physiotherapist", "ordinal": i, "weight": "1"} for i in range(1, visits_ + 1)])


def test_position_value_and_refund_worked_examples():
    basic = _O(1, 17_000_000, 0, _units(2))
    assert unfilled.position_value(basic, "carer", 1) == 8_500_000
    assert unfilled.position_refund(basic, 0, 8_500_000) == 8_500_000
    gold3 = _O(3, 22_000_000, 500_000, _units(2, 1))  # Carers Gold, 3 months, paid 65,500,000
    v = unfilled.position_value(gold3, "carer", 2)
    assert v == 7_333_333  # floor(22,000,000 / 3)
    assert unfilled.total_without(gold3, 0) == 65_500_000
    assert unfilled.position_refund(gold3, 0, v) == 21_999_999  # 3 x 7,333,333: the flat discount still applies to what is left
    assert unfilled.position_refund(gold3, v, v) == 21_999_999
    heavier = _O(1, 22_000_000, 0, _units(2, 1, w="1.5"))
    assert unfilled.position_value(heavier, "carer", 1) == 8_250_000  # 22,000,000 x 1.5 / 4


def test_a_refund_never_takes_the_rest_below_zero_and_never_exceeds_what_was_paid():
    tiny = _O(3, 1_000, 2_500, _units(2))  # the discount is larger than what is left once a place goes
    assert unfilled.total_without(tiny, 0) == 500
    first = unfilled.position_refund(tiny, 0, 500)
    second = unfilled.position_refund(tiny, 500, 500)
    assert first + second == 500 and min(first, second) >= 0


def test_the_whole_order_refund_and_the_top_up():
    assert cancel_svc.unfilled_refund(17_000_000, 1, 0, 0) == 17_000_000  # Carers Basic: nothing but carers
    assert cancel_svc.unfilled_refund(22_000_000, 1, 7_333_334, 0) == 14_666_666  # Carers Gold: the visit's share is kept
    assert cancel_svc.unfilled_refund(22_000_000, 1, 7_333_334, 20_000_000) == 0  # never below zero
    one, three = _O(1, 17_000_000, 0, _units(2)), _O(3, 17_000_000, 0, _units(2))
    assert unfilled.makeup_pay(one, 6_800_000, 9, 30) == 0  # a 1-month order: the same child carries its own days
    assert unfilled.makeup_pay(three, 6_800_000, 9, 30) == 2_040_000
    assert unfilled.makeup_pay(three, 6_800_000, 7, 30) == 1_586_666  # floored


# --- alert, extension, make-up ---------------------------------------------------------------------------------------------------------
def test_the_alert_fires_once_after_the_grace_days_to_the_admins_and_the_patient(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user)
    d0 = first_day(db, oid)
    run(db, d0 + timedelta(days=settings.CARE_PACKAGE_STAFFING_GRACE_DAYS - 1))
    assert mails == [] and notices(db, patient.user_id) == []
    run(db, d0 + timedelta(days=settings.CARE_PACKAGE_STAFFING_GRACE_DAYS))
    run(db, d0 + timedelta(days=settings.CARE_PACKAGE_STAFFING_GRACE_DAYS))  # a re-run sends nothing again
    assert [m[0] for m in mails] == ["package_slot_unfilled", "package_slot_unfilled"]  # one per unfilled place
    assert len(notices(db, patient.user_id)) == 2
    assert all(s.unstaffed_alerted_at is not None for s in month1(db, oid))


def test_the_admin_mail_names_the_order_code_only_and_goes_to_the_admins_who_assign(db, client, patient, fake_paystack, boss, outbox):
    oid = paid_order(db, client, patient.user)
    run(db, first_day(db, oid) + timedelta(days=settings.CARE_PACKAGE_STAFFING_GRACE_DAYS))
    mails = outbox.mails
    assert len(mails) == 2  # one per unfilled place
    text = str(mails[0])
    code = reload(db, oid).order_code
    assert boss.email.lower() in text.lower() and code in text and "still unfilled" in text
    assert "12 Placeholder" not in text and patient.full_name not in text


def test_the_term_is_extended_by_the_unstaffed_days_and_the_unfilled_child_carries_them(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user)
    o = reload(db, oid)
    sold_end, d0 = o.ends_on, o.starts_on
    a, b = month1(db, oid)
    cg = candidate(db)
    accept(db, a.booking_id, cg.id)  # place 1 filled on its first day; place 2 nobody takes
    before = len(day_rows(db, b.booking_id))
    sold_recipe_end = date.fromisoformat(child(db, b).recurrence["end_date"])
    run(db, d0 + timedelta(days=5))
    run(db, d0 + timedelta(days=5))  # twice the same day: nothing more
    o = reload(db, oid)
    assert (o.extension_days, o.ends_on) == (5, sold_end + timedelta(days=5))
    assert visits.month_window(o, 1) == (d0, sold_end + timedelta(days=5))
    b = [s for s in month1(db, oid) if s.ordinal == 2][0]
    assert (b.unstaffed_days, b.makeup_days, b.makeup_pay_kobo) == (5, 5, 0)  # 1-month order: no top-up, the same child
    assert date.fromisoformat(child(db, b).recurrence["end_date"]) == sold_recipe_end + timedelta(days=5)
    assert len(day_rows(db, b.booking_id)) > before
    assert child(db, b).service_fee_kobo == b.provider_pay_kobo  # no money moved
    filled = [s for s in month1(db, oid) if s.ordinal == 1][0]
    assert (filled.unstaffed_days, filled.makeup_days) == (0, 0)  # the place that was staffed gets nothing extra
    run(db, d0 + timedelta(days=6))
    assert reload(db, oid).extension_days == 6


def test_the_count_stops_on_the_day_the_place_is_filled(db, client, patient, fake_paystack, mails, monkeypatch):
    oid = paid_order(db, client, patient.user)
    d0 = first_day(db, oid)
    a, b = month1(db, oid)
    run(db, d0 + timedelta(days=3))
    cg1, cg2 = candidate(db, 0), candidate(db, 1)
    accept(db, a.booking_id, cg1.id)
    accept(db, b.booking_id, cg2.id)
    for s in month1(db, oid):  # the fill happened on d0 + 4 (Lagos)
        s.first_filled_at = at(d0 + timedelta(days=4))
    db.commit()
    for k in (5, 9, 20):
        run(db, d0 + timedelta(days=k))
    assert [s.unstaffed_days for s in month1(db, oid)] == [4, 4]
    assert reload(db, oid).extension_days == 4


def test_a_three_month_order_moves_its_end_and_the_last_month_gets_the_make_up_with_a_top_up(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user, term=3)
    o = reload(db, oid)
    sold_end = o.ends_on
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    accept(db, b.booking_id, candidate(db, 1).id)
    for s in month1(db, oid):
        s.first_filled_at = at(o.starts_on + (timedelta(days=9) if s.ordinal == 2 else timedelta(0)))
    db.commit()
    run(db, o.starts_on + timedelta(days=12))
    o = reload(db, oid)
    assert (o.extension_days, o.ends_on) == (9, sold_end + timedelta(days=9))
    month3_start, month3_end = visits.month_window(o, 3)
    assert month3_end == sold_end + timedelta(days=9)
    for k in (2, 3):
        rollover.rollover_due_orders(db, at(visits.month_window(reload(db, oid), k)[0] - timedelta(days=3)))
    last = {s.ordinal: s for s in slots(db, oid) if s.month_index == 3}
    assert (last[1].makeup_days, last[1].makeup_pay_kobo) == (0, 0)
    assert last[2].makeup_days == 9 and last[2].makeup_pay_kobo == 6_800_000 * 9 // 30
    c1, c2 = child(db, last[1]), child(db, last[2])
    assert c2.service_fee_kobo == 6_800_000 + 6_800_000 * 9 // 30 and c1.service_fee_kobo == 6_800_000
    end1, end2 = date.fromisoformat(c1.recurrence["end_date"]), date.fromisoformat(c2.recurrence["end_date"])
    assert end2 <= month3_end and (date.fromisoformat(c2.recurrence["start_date"]) + timedelta(days=30 + 9 - 1)) >= end2 > end1
    run(db, o.starts_on + timedelta(days=40))  # a later run adds nothing more
    assert child(db, last[2]).service_fee_kobo == c2.service_fee_kobo


def test_the_make_up_reaches_an_existing_last_month_child_later(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user, term=2)
    o = reload(db, oid)
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    rollover.rollover_due_orders(db, at(visits.month_window(o, 2)[0] - timedelta(days=3)))  # month 2 exists while place 2 waits
    run(db, visits.month_window(o, 2)[0] - timedelta(days=2))
    last = [s for s in slots(db, oid) if s.month_index == 2 and s.ordinal == 2][0]
    o = reload(db, oid)
    assert o.extension_days > 20 and last.makeup_days == o.extension_days
    assert child(db, last).service_fee_kobo == last.provider_pay_kobo + last.makeup_pay_kobo > last.provider_pay_kobo


def test_an_unpaid_renewal_moves_with_the_term_and_a_paid_one_freezes_it(db, client, patient, fake_paystack, mails):
    from app.services import care_package_renewal
    oid = paid_order(db, client, patient.user)
    o = reload(db, oid)
    care_package_renewal.renew_due_orders(db, at(o.ends_on - timedelta(days=5)))
    renewal = db.query(CarePackageOrder).filter_by(renews_order_id=oid).one()
    run(db, o.starts_on + timedelta(days=26))
    o, renewal = reload(db, oid), reload(db, renewal.id)
    assert o.extension_days == 26
    assert renewal.starts_on == o.ends_on + timedelta(days=1) and renewal.payment_expires_at == orders.renewal_expiry(o)
    assert renewal.ends_on == orders.add_months(renewal.starts_on, renewal.term_months) - timedelta(days=1)
    assert pay.settle_order_payment(db, renewal.id, renewal.total_kobo, currency="NGN") == pay.SettleOutcome.PAID
    run(db, o.starts_on + timedelta(days=28))
    assert reload(db, oid).extension_days == 26  # the next term is paid and starts the day after: frozen


# --- the patient's option --------------------------------------------------------------------------------------------------------------
def test_the_refund_option_opens_after_14_days_with_a_notice_and_a_place_can_be_cancelled(db, client, patient, fake_paystack, mails, clock):
    oid = paid_order(db, client, patient.user, term=3)
    d0 = first_day(db, oid)
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    clock(d0 + timedelta(days=13))
    view = client.get(f"{API}/orders/{oid}/unfilled-slots", headers=auth_headers(patient.user)).json()
    place2 = [p for p in view["positions"] if p["ordinal"] == 2][0]
    assert place2["can_cancel"] is False and place2["blocked_code"] == "option_not_open"
    r = client.post(f"{API}/orders/{oid}/slots/{b.id}/cancel", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "option_not_open"
    clock(d0 + timedelta(days=14))
    run(db, d0 + timedelta(days=14))
    assert "package_slot_refund_option" in [m[0] for m in mails]
    view = client.get(f"{API}/orders/{oid}/unfilled-slots", headers=auth_headers(patient.user)).json()
    place1 = [p for p in view["positions"] if p["ordinal"] == 1][0]
    place2 = [p for p in view["positions"] if p["ordinal"] == 2][0]
    assert place1["blocked_code"] == "slot_filled" and place2["can_cancel"] is True
    assert place2["refund_kobo"] == 3 * 8_500_000  # Carers Basic, 3 months: 2 x 8,500,000 a month, discount 500,000 kept on the rest
    assert view["extension_days"] == 14 and view["whole_order"]["blocked_code"] == "slot_filled"
    r = client.post(f"{API}/orders/{oid}/slots/{b.id}/cancel", json={"reason": "waited too long"}, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["outcome"] == "cancelled" and body["suggested_refund_kobo"] == 25_500_000
    (refund,) = refund_rows(db, oid)
    assert (refund.status, refund.reason_code, refund.origin, refund.suggested_amount_kobo) == (
        "pending_approval", "no_caregiver_found", "system", 25_500_000)
    assert "₦255,000" in refund.note and "kobo" not in refund.note  # ADM2-08: naira for Finance
    gone = [s for s in slots(db, oid) if s.ordinal == 2]
    assert all(s.status == "void" for s in gone) and gone[0].position_cancelled_at is not None
    assert child(db, gone[0]).status == BookingStatus.CANCELLED
    o = reload(db, oid)
    assert o.extension_days == 0 and o.status == "active"  # the cancelled place no longer extends the term
    again = client.post(f"{API}/orders/{oid}/slots/{b.id}/cancel", json={}, headers=auth_headers(patient.user))
    assert again.status_code == 200 and again.json()["outcome"] == "already_cancelled" and len(refund_rows(db, oid)) == 1
    clock(visits.month_window(o, 2)[0] - timedelta(days=3))
    rollover.rollover_due_orders(db, at(visits.month_window(o, 2)[0] - timedelta(days=3)))
    assert sorted((s.month_index, s.ordinal) for s in slots(db, oid) if s.status != "void") == [(1, 1), (2, 1)]  # never made again


def test_the_last_place_must_go_through_the_whole_order_and_a_second_request_waits_for_the_first(db, client, patient, fake_paystack, mails, clock):
    oid = paid_order(db, client, patient.user)
    d0 = first_day(db, oid)
    a, b = month1(db, oid)
    clock(d0 + timedelta(days=15))
    r = client.post(f"{API}/orders/{oid}/slots/{a.id}/cancel", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 200 and r.json()["suggested_refund_kobo"] == 8_500_000
    r = client.post(f"{API}/orders/{oid}/slots/{b.id}/cancel", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "last_position"
    r = client.post(f"{API}/orders/{oid}/cancel-unfilled", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "refund_in_progress"


def test_the_whole_order_when_every_place_is_empty_refunds_everything_but_the_visits_of_the_started_month(db, client, patient, fake_paystack,
                                                                                                         mails, clock):
    basic = paid_order(db, client, patient.user)
    clock(first_day(db, basic) + timedelta(days=14))
    view = client.get(f"{API}/orders/{basic}/unfilled-slots", headers=auth_headers(patient.user)).json()
    assert view["whole_order"]["can_cancel"] is True and view["whole_order"]["refund_kobo"] == 17_000_000
    assert all(p["blocked_code"] is None for p in view["positions"])
    r = client.post(f"{API}/orders/{basic}/cancel-unfilled", json={"reason": "nobody came"}, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    assert r.json()["order"]["status"] == "cancelled"
    # carers only, nobody ever came: nothing continues, so it ends today (not at the extended month end)
    assert r.json()["order"]["cancellation"]["effective_on"] == (first_day(db, basic) + timedelta(days=14)).isoformat()
    assert "No carer could be found" in [n.body for n in db.query(Notification).filter_by(user_id=patient.user_id, type="package_cancelled")][0]
    (refund,) = refund_rows(db, basic)
    assert (refund.suggested_amount_kobo, refund.reason_code) == (17_000_000, "no_caregiver_found")
    assert "suggested ₦170,000" in refund.note and "kobo" not in refund.note  # ADM2-08 (the sim pass quoted this note)
    assert all(s.status == "void" for s in slots(db, basic))
    again = client.post(f"{API}/orders/{basic}/cancel-unfilled", json={}, headers=auth_headers(patient.user))
    assert again.status_code == 200 and again.json()["outcome"] == "already_cancelled" and len(refund_rows(db, basic)) == 1

    golden = gold(db, client, patient.user, term=1)
    sold_end = reload(db, golden).ends_on
    clock(first_day(db, golden) + timedelta(days=14))
    run(db, first_day(db, golden) + timedelta(days=14))
    assert reload(db, golden).extension_days == 14
    r = client.post(f"{API}/orders/{golden}/cancel-unfilled", json={}, headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    # its visit may still happen, but only until the end as SOLD: the extension was owed to the carer places, now refunded
    assert reload(db, golden).extension_days == 0 and reload(db, golden).ends_on == sold_end
    assert r.json()["order"]["cancellation"]["effective_on"] == sold_end.isoformat()
    assert refund_rows(db, golden)[0].suggested_amount_kobo == 22_000_000 - (22_000_000 - 2 * 7_333_333)  # the visit's share is kept


def test_a_package_cancel_after_a_place_was_refunded_never_refunds_it_twice(db, client, patient, fake_paystack, mails, clock):
    oid = paid_order(db, client, patient.user, term=3)  # Carers Basic, 3 months: paid 50,500,000
    d0 = first_day(db, oid)
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    out = unfilled.cancel_position(db, oid, b.id, by="patient", reason=None, patient_id=patient.id, now=at(d0 + timedelta(days=14)))
    assert out["suggested_refund_kobo"] == 25_500_000
    (first,) = refund_rows(db, oid)
    first.status = "rejected"  # Finance decides it (here: no) so the order has no open refund; the money rule must still hold
    db.commit()
    month2 = visits.month_window(reload(db, oid), 2)[0]
    preview = cancel_svc.preview(db, reload(db, oid), at(month2 + timedelta(days=1)))
    assert preview["monthly_list_kobo"] == 8_500_000  # without the cancelled place
    # Finance rejected the place's refund, so the package cancel suggests it again with the unused month of the remaining place
    assert preview["refund_kobo"] == 25_500_000 + (8_500_000 - 500_000)
    first.status, first.amount_kobo = "succeeded", 25_500_000  # paid in full instead: never suggested twice
    db.commit()
    preview = cancel_svc.preview(db, reload(db, oid), at(month2 + timedelta(days=1)))
    assert preview["refund_kobo"] == 8_500_000 - 500_000  # one unused month of the remaining place, the discount clawed back
    first.amount_kobo = 20_000_000  # Finance approved less: the difference is suggested again
    db.commit()
    preview = cancel_svc.preview(db, reload(db, oid), at(month2 + timedelta(days=1)))
    assert preview["refund_kobo"] == 5_500_000 + 8_000_000


# --- admin ---------------------------------------------------------------------------------------------------------------------------
def test_the_admin_queue_flags_and_filters_the_overdue_places_and_an_admin_cancels_one_as_staff(db, client, patient, fake_paystack, mails,
                                                                                               clock):
    oid = paid_order(db, client, patient.user, term=3)
    d0 = first_day(db, oid)
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    run(db, d0 + timedelta(days=4))
    boss = make_admin(db)
    q = client.get("/api/v1/admin/packages/staffing-queue", params={"overdue": True}, headers=auth_headers(boss)).json()
    assert [(i["slot_id"], i["overdue"], i["unstaffed_days"], i["refund_option_open"]) for i in q["items"]] == [(str(b.id), True, 4, False)]
    detail = client.get(f"{ADMIN}/{oid}", headers=auth_headers(boss)).json()
    assert detail["extension_days"] == 4
    assert [s["unstaffed_days"] for s in detail["slots"] if s["month_index"] == 1 and s["ordinal"] == 2] == [4]
    clock(d0 + timedelta(days=14))
    view = client.get(f"{ADMIN}/{oid}/unfilled-slots", headers=auth_headers(boss)).json()
    assert [p["can_cancel"] for p in view["positions"]] == [False, True]
    r = client.post(f"{ADMIN}/{oid}/slots/{b.id}/cancel", json={"reason": "patient asked by phone"}, headers=auth_headers(boss))
    assert r.status_code == 200, r.text
    (refund,) = refund_rows(db, oid)
    assert (refund.origin, refund.requested_by_admin_id) == ("staff", boss.id)  # a different admin approves (RF-D11)


def test_another_patients_order_is_not_found(db, client, patient, fake_paystack):
    oid = paid_order(db, client, patient.user)
    stranger = make_patient(db)
    slot = month1(db, oid)[0]
    for method, path in (("get", f"{API}/orders/{oid}/unfilled-slots"), ("post", f"{API}/orders/{oid}/slots/{slot.id}/cancel"),
                         ("post", f"{API}/orders/{oid}/cancel-unfilled")):
        r = getattr(client, method)(path, headers=auth_headers(stranger.user))
        assert r.status_code == 404, (path, r.text)


# --- races -----------------------------------------------------------------------------------------------------------------------------
def _together(*jobs):
    barrier = threading.Barrier(len(jobs))
    results, errors = [None] * len(jobs), []

    def wrap(i, job):
        s = SessionLocal()
        try:
            barrier.wait()
            results[i] = job(s)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
            results[i] = exc
        finally:
            s.close()

    threads = [threading.Thread(target=wrap, args=(i, j)) for i, j in enumerate(jobs)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    return results, errors


def test_a_carer_accepting_at_the_moment_the_patient_cancels_the_place_one_wins_cleanly(db, client, patient, fake_paystack, mails):
    for _ in range(3):
        oid = paid_order(db, client, patient.user, term=3)
        d0 = first_day(db, oid)
        a, b = month1(db, oid)
        cg = candidate(db, 2)
        offer(db, b.booking_id, cg.id)
        now = at(d0 + timedelta(days=14))
        pid, cgid, sid, bid = patient.id, cg.id, b.id, b.booking_id  # plain values: the threads must never touch this test's session
        db.rollback()
        results, _ = _together(
            lambda s: unfilled.cancel_position(s, oid, sid, by="patient", reason=None, patient_id=pid, now=now),
            lambda s: _accept(s, bid, cgid))
        db.expire_all()
        slot = db.get(CarePackageSlot, sid)
        cancelled = isinstance(results[0], dict) and results[0]["outcome"] == "cancelled"
        if cancelled:
            assert isinstance(results[1], Exception) and slot.status == "void" and len(refund_rows(db, oid)) == 1
        else:
            assert isinstance(results[0], orders.OrderError) and results[0].code == "slot_filled"
            assert slot.status == "filled" and refund_rows(db, oid) == []


def test_the_sweep_running_while_the_patient_cancels_never_double_counts_or_leaves_a_stale_extension(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user, term=3)
    d0 = first_day(db, oid)
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    run(db, d0 + timedelta(days=10))
    now = at(d0 + timedelta(days=14))
    pid, sid = patient.id, b.id
    db.rollback()
    results, errors = _together(
        lambda s: unfilled.sweep(s, now),
        lambda s: unfilled.cancel_position(s, oid, sid, by="patient", reason=None, patient_id=pid, now=now),
        lambda s: unfilled.sweep(s, now))
    assert errors == [] and results[1]["outcome"] == "cancelled"
    run(db, d0 + timedelta(days=15))  # whatever order they ran in, the next run settles the same state
    o = reload(db, oid)
    gone = [s for s in month1(db, oid) if s.ordinal == 2][0]
    assert gone.position_cancelled_at is not None and o.extension_days == 0 and len(refund_rows(db, oid)) == 1
    assert o.ends_on == orders.add_months(o.starts_on, 3) - timedelta(days=1)


def test_two_sweeps_at_once_extend_once(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user)
    d0 = first_day(db, oid)
    sold = reload(db, oid).ends_on
    db.rollback()
    _, errors = _together(*[(lambda s: unfilled.sweep(s, at(d0 + timedelta(days=6)))) for _ in range(3)])
    assert errors == []
    run(db, d0 + timedelta(days=6))
    o = reload(db, oid)
    assert (o.extension_days, o.ends_on) == (6, sold + timedelta(days=6))
    assert sorted(s.makeup_days for s in month1(db, oid)) == [6, 6]
    assert len(notices(db, patient.user_id)) == 2  # one alert per place, never doubled


def test_the_sweep_a_cancel_and_an_accept_all_at_once_leave_one_consistent_state(db, client, patient, fake_paystack, mails):
    for _ in range(3):
        oid = paid_order(db, client, patient.user, term=3)
        d0 = first_day(db, oid)
        a, b = month1(db, oid)
        accept(db, a.booking_id, candidate(db).id)
        cg = candidate(db, 3)
        offer(db, b.booking_id, cg.id)
        now = at(d0 + timedelta(days=15))
        pid, cgid, sid, bid = patient.id, cg.id, b.id, b.booking_id
        db.rollback()
        results, _ = _together(
            lambda s: unfilled.sweep(s, now),
            lambda s: unfilled.cancel_position(s, oid, sid, by="patient", reason=None, patient_id=pid, now=now),
            lambda s: _accept(s, bid, cgid))
        run(db, d0 + timedelta(days=15))
        o = reload(db, oid)
        slot = db.get(CarePackageSlot, sid)
        if isinstance(results[1], dict) and results[1]["outcome"] == "cancelled":
            assert slot.status == "void" and isinstance(results[2], Exception) and len(refund_rows(db, oid)) == 1
            assert o.extension_days == 0
        else:
            assert results[1].code == "slot_filled" and slot.status == "filled" and refund_rows(db, oid) == []
            # the accept stamps the real clock (before this test's simulated day 0), so the count is what the sweep saw first: 15 or 0,
            # never more, and the term moves by exactly that
            assert slot.unstaffed_days in (0, 15) and o.extension_days == slot.unstaffed_days


def test_cancelling_a_place_after_the_sold_end_never_moves_the_end_into_the_past(db, client, patient, fake_paystack, mails):
    oid = paid_order(db, client, patient.user)
    o = reload(db, oid)
    d0, sold_end = o.starts_on, o.ends_on
    a, b = month1(db, oid)
    accept(db, a.booking_id, candidate(db).id)
    run(db, d0 + timedelta(days=20))  # the cron runs every day of month 1 ...
    run(db, d0 + timedelta(days=33))  # ... place 2 lost the whole month (capped at its length)
    assert reload(db, oid).extension_days == (unfilled.month1_end(o) - d0).days + 1  # the whole of month 1, never more
    today = d0 + timedelta(days=33)
    unfilled.cancel_position(db, oid, b.id, by="patient", reason=None, patient_id=patient.id, now=at(today))
    o = reload(db, oid)
    assert o.ends_on == today and o.extension_days == (today - sold_end).days  # not back to the sold end, which is already past
