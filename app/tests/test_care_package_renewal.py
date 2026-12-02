"""Care package renewal (slice 7): the renewal order is made a week before the term ends from what was sold, priced at today's catalogue,
offered with a payment link and a notice (once), expires unpaid at the old end with nothing charged, starts the day the old term ends
when paid, offers the same carers first, and the patient can change tier or term through the checkout. The cron is idempotent and race-safe.
"""

import threading
import uuid
from datetime import datetime, timedelta

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.security import decrypt
from app.db.models.booking import Booking, BookingNotification, BookingStatus
from app.db.models.care_package import CarePackagePlan
from app.db.models.care_package_order import CarePackageOrder
from app.db.models.caregiver import Caregiver
from app.db.models.notification import Notification
from app.db.models.user import User
from app.db.session import SessionLocal
from app.services import care_package_orders as orders
from app.services import care_package_payment as pay
from app.services import care_package_renewal as renewal
from app.tests.factories import auth_headers, make_admin, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_care_package_staffing import API, CARER_TASKS, LAT, LON, accept, candidate, checkout, paid_order, reload, slots

CHOICE = {"kinds": ["nutritionist", "physiotherapist"], "kind": "physiotherapist"}


@pytest.fixture
def patient(db):
    return make_patient(db)


@pytest.fixture
def told(monkeypatch):
    """What the patient was told: pushes and e-mails, captured instead of sent."""
    sent = {"push": [], "mail": []}

    class Push:
        def send_to_users(self, db, user_ids, *, title, body, data):
            sent["push"].append({"users": list(user_ids), "title": title, "body": body, "data": data})
            return 1

    monkeypatch.setattr(renewal.push_service, "get_push_service", lambda: Push())
    monkeypatch.setattr(renewal.email_service, "send_email", lambda to, subject, html: sent["mail"].append((to, subject, html)) or True)
    return sent


def one_month(db, client, user, **kw):
    return paid_order(db, client, user, term=1, **kw)


def inside(db, oid, days_before=None):
    """A clock `days_before` days before the order's last Lagos day (default: the lead), mid-morning UTC."""
    days_before = settings.CARE_PACKAGE_RENEWAL_LEAD_DAYS if days_before is None else days_before
    return datetime.combine(reload(db, oid).ends_on - timedelta(days=days_before), datetime.min.time()) + timedelta(hours=9)


def renewals(db, oid):
    db.expire_all()
    return db.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == oid).order_by(CarePackageOrder.created_at).all()


def end_in(db, oid, days):
    """Move the order's term so that it ends `days` days from today (a running order, for the checkout path that uses the real clock)."""
    today = orders.home_today(datetime.utcnow())
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update({"starts_on": today - timedelta(days=27), "ends_on": today + timedelta(days=days)})
    db.commit()


# --- when ---------------------------------------------------------------------------------------------------------------------------------
def test_nothing_before_the_lead_window_a_renewal_inside_it_and_none_for_a_term_that_has_ended(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    assert renewal.renew_due_orders(db, inside(db, oid, settings.CARE_PACKAGE_RENEWAL_LEAD_DAYS + 1)) == 0
    assert renewals(db, oid) == []
    assert renewal.renew_due_orders(db, inside(db, oid)) == 1
    assert len(renewals(db, oid)) == 1

    other = one_month(db, client, patient.user)
    assert renewal.renew_due_orders(db, inside(db, other, -1)) == 0  # the day after the last day: nothing to renew
    last = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, last, 0))
    assert len(renewals(db, last)) == 1 and renewals(db, other) == [renewals(db, other)[0]]  # the last day itself still counts


@pytest.mark.parametrize("state", ["pending_payment", "expired", "cancelled"])
def test_only_a_running_paid_order_is_renewed(db, client, patient, fake_paystack, told, state):
    oid = one_month(db, client, patient.user)
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update(
        {"status": state, "payment_status": "paid" if state == "cancelled" else "pending", "paid_at": None, "paid_kobo": None}
        if state != "cancelled" else {"status": state})
    db.commit()
    assert renewal.renew_due_orders(db, inside(db, oid)) == 0 and renewals(db, oid) == []


def test_a_closed_account_is_not_offered_a_renewal(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    db.query(User).filter(User.id == patient.user_id).update({"is_active": False})
    db.commit()
    assert renewal.renew_due_orders(db, inside(db, oid)) == 0 and renewals(db, oid) == []


def test_an_erased_patients_order_is_not_renewed(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update({"patient_address": None, "patient_latitude": None, "patient_longitude": None})
    db.commit()
    assert renewal.renew_due_orders(db, inside(db, oid)) == 0 and renewals(db, oid) == []


# --- what ---------------------------------------------------------------------------------------------------------------------------------
def gold_order(db, client, user):
    return paid_order(db, client, user, tier="gold", term=3, conditions=["diabetes"], addon_codes=["doctor_visit"], specialist_choices=[CHOICE])


def test_the_renewal_is_the_same_package_starting_the_day_the_old_one_ends_with_a_link_and_the_old_ones_end_as_its_deadline(
        db, client, patient, fake_paystack, told):
    oid = gold_order(db, client, patient.user)
    old = reload(db, oid)
    assert renewal.renew_due_orders(db, inside(db, oid)) == 1
    new = renewals(db, oid)[0]
    assert (new.status, new.payment_status, new.renews_order_id) == ("pending_payment", "pending", oid)
    assert (new.family, new.tier, new.term_months, new.task_codes, new.specialist_choices, new.booking_for) == (
        old.family, old.tier, old.term_months, old.task_codes, old.specialist_choices, old.booking_for)
    assert [a["code"] for a in new.addons] == ["doctor_visit"] and orders._conditions(new) == ["diabetes"]
    assert (new.patient_address, new.patient_latitude, new.patient_longitude, new.patient_city) == (
        old.patient_address, old.patient_latitude, old.patient_longitude, old.patient_city)
    assert new.starts_on == old.ends_on + timedelta(days=1)  # no gap, no overlap
    assert new.ends_on == orders.add_months(new.starts_on, 3) - timedelta(days=1)
    assert new.payment_expires_at == orders.renewal_expiry(old)  # unpaid, it lapses the moment the old term ends
    assert new.idempotency_key == "renewal-" + oid.hex and new.paystack_reference != old.paystack_reference
    assert new.paystack_authorization_url and new.paystack_access_code  # the pay link
    assert [r["amount"] for r in fake_paystack.initialised] == [new.total_kobo * 1] or fake_paystack.initialised[-1]["amount"] == new.total_kobo


def test_the_renewal_is_priced_at_todays_catalogue_and_shows_how_the_price_moved(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    old_total = reload(db, oid).total_kobo
    db.query(CarePackagePlan).filter_by(family="carer", tier="basic").update({"monthly_price_kobo": 18_000_000})
    db.commit()
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    assert (new.monthly_package_kobo, new.total_kobo) == (18_000_000, 18_000_000)
    assert reload(db, oid).total_kobo == old_total == 17_000_000  # what was sold does not move
    out = client.get(f"{API}/orders/{new.id}", headers=auth_headers(patient.user)).json()
    assert out["renewal_of"] == {"order_id": str(oid), "order_code": reload(db, oid).order_code, "previous_term_months": 1,
                                 "previous_monthly_total_kobo": 17_000_000, "monthly_total_kobo": 18_000_000,
                                 "monthly_change_kobo": 1_000_000, "price_changed": True, "previous_total_kobo": 17_000_000,
                                 "total_kobo": 18_000_000}
    assert out["renews_order_id"] == str(oid) and out["payment_url"] and out["status"] == "pending_payment"
    assert "N10,000" in told["mail"][0][2] and "gone up" in told["mail"][0][2]  # the e-mail says so before the patient pays


def test_an_unchanged_price_says_so(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    out = client.get(f"{API}/orders/{renewals(db, oid)[0].id}", headers=auth_headers(patient.user)).json()
    assert out["renewal_of"]["price_changed"] is False and out["renewal_of"]["monthly_change_kobo"] == 0
    assert "same as before" in told["mail"][0][2]


def test_a_plan_that_is_no_longer_sold_makes_no_renewal_and_the_other_orders_still_renew(db, client, patient, fake_paystack, told):
    gone = one_month(db, client, patient.user)
    fine = one_month(db, client, patient.user, tasks=["wound_dressing"])  # the nurse family
    db.query(CarePackagePlan).filter_by(family="carer", tier="basic").update({"enabled": False})
    db.commit()
    assert renewal.renew_due_orders(db, inside(db, gone)) == 1
    assert renewals(db, gone) == [] and len(renewals(db, fine)) == 1


# --- once ---------------------------------------------------------------------------------------------------------------------------------
def test_the_cron_run_twice_makes_one_renewal_and_tells_the_patient_once(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    assert renewal.renew_due_orders(db, inside(db, oid)) == 1
    assert renewal.renew_due_orders(db, inside(db, oid)) == 0
    assert len(renewals(db, oid)) == 1 and len(told["push"]) == 1 and len(told["mail"]) == 1
    assert len(fake_paystack.initialised) == 2  # the first order's and the renewal's: one reference each, never a second for the renewal
    assert renewals(db, oid)[0].renewal_notified_at is not None


def test_three_workers_at_once_make_one_renewal_and_one_notice(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    now, errors = inside(db, oid), []

    def worker():
        s = SessionLocal()
        try:
            renewal.renew_due_orders(s, now)
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)
        finally:
            s.close()

    threads = [threading.Thread(target=worker) for _ in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert errors == [] and len(renewals(db, oid)) == 1
    assert len(told["push"]) == 1 and len(told["mail"]) == 1


def test_the_notice_is_a_push_a_feed_row_and_a_mail_with_the_link_and_nothing_secret(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    push = told["push"][0]
    assert push["users"] == [patient.user_id] and push["data"] == {"type": "package_renewal", "order_id": str(new.id)}
    assert "renew" in push["title"] and "N1" not in push["body"] and patient.city not in push["body"]  # lock-screen safe: no amount, no address
    feed = db.query(Notification).filter_by(user_id=patient.user_id, type="package_renewal").one()
    assert feed.data == {"order_id": str(new.id), "target": "package_order"}
    to, subject, html = told["mail"][0]
    assert to == patient.user.email and "Renew your care package" in subject
    assert new.paystack_authorization_url in html and "Nothing is charged unless you pay" in html and "N170,000" in html
    assert "12 Placeholder Street" not in html  # never the address


def test_an_unverified_address_gets_the_push_but_no_mail(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    db.query(User).filter(User.id == patient.user_id).update({"is_verified": False})
    db.commit()
    renewal.renew_due_orders(db, inside(db, oid))
    assert len(told["push"]) == 1 and told["mail"] == []


def test_if_paystack_will_not_start_the_link_nobody_is_told_until_it_does(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    fake_paystack.fail_init = "Paystack is down"
    assert renewal.renew_due_orders(db, inside(db, oid)) == 1  # the order exists
    new = renewals(db, oid)[0]
    assert new.paystack_authorization_url is None and new.renewal_notified_at is None and told["push"] == []
    fake_paystack.fail_init = None
    assert renewal.renew_due_orders(db, inside(db, oid)) == 0  # no second order, but the link and the notice are finished
    new = renewals(db, oid)[0]
    assert new.paystack_authorization_url and new.renewal_notified_at is not None and len(told["push"]) == 1
    assert len(renewals(db, oid)) == 1


def test_a_push_or_mail_that_fails_never_breaks_the_renewal_and_is_not_sent_twice(db, client, patient, fake_paystack, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("provider down")

    monkeypatch.setattr(renewal.push_service, "get_push_service", boom)
    monkeypatch.setattr(renewal.email_service, "send_email", boom)
    oid = one_month(db, client, patient.user)
    assert renewal.renew_due_orders(db, inside(db, oid)) == 1
    new = renewals(db, oid)[0]
    assert new.status == "pending_payment" and new.renewal_notified_at is not None  # claimed once: lost, not repeated
    assert db.query(Notification).filter_by(user_id=patient.user_id, type="package_renewal").count() == 1  # the feed row did not depend on the push


# --- unpaid -------------------------------------------------------------------------------------------------------------------------------
def test_unpaid_the_renewal_expires_when_the_old_term_ends_nothing_is_charged_and_it_is_never_made_again(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    old = reload(db, oid)
    assert pay.expire_unpaid_orders(db, orders.renewal_expiry(old) - timedelta(minutes=1)) == 0  # still payable on the last day
    assert pay.expire_unpaid_orders(db, orders.renewal_expiry(old) + timedelta(seconds=1)) == 1
    new = reload(db, new.id)
    assert (new.status, new.payment_status, new.paid_kobo) == ("expired", "pending", None)  # nothing was ever charged
    assert reload(db, oid).status == "active"  # the package simply ends with its last month
    assert renewal.renew_due_orders(db, inside(db, oid, 1)) == 0 and len(renewals(db, oid)) == 1  # an expired renewal is never recreated
    out = client.get(f"{API}/orders/{oid}", headers=auth_headers(patient.user)).json()
    assert out["renewal"]["status"] == "expired" and out["renewal"]["payment_url"] is None


def test_money_that_arrives_after_the_renewal_expired_is_recorded_and_flagged_not_activated(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    pay.expire_unpaid_orders(db, orders.renewal_expiry(reload(db, oid)) + timedelta(seconds=1))
    assert pay.settle_order_payment(db, new.id, new.total_kobo, currency="NGN") == pay.SettleOutcome.PAID_NOT_ACTIVATED
    new = reload(db, new.id)
    assert (new.status, new.refund_required, new.refund_required_reason) == ("expired", True, "paid_after_expiry")
    assert slots(db, new.id) == []


# --- paid ---------------------------------------------------------------------------------------------------------------------------------
def staffed(db, client, user):
    a, b = candidate(db, 0), candidate(db, 1)
    oid = one_month(db, client, user)
    first, second = slots(db, oid)
    accept(db, first.booking_id, a.id)
    accept(db, second.booking_id, b.id)
    return oid, a, b


def test_a_renewal_paid_before_the_old_term_ends_starts_when_it_ends_and_the_same_carers_continue(db, client, patient, fake_paystack, told):
    oid, a, b = staffed(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    old_last_visit = max(datetime.fromisoformat(db.get(Booking, s.booking_id).recurrence["start_date"]).date() for s in slots(db, oid))
    assert pay.settle_order_payment(db, new.id, new.total_kobo, currency="NGN") == pay.SettleOutcome.PAID
    new = reload(db, new.id)
    assert (new.status, new.payment_status, new.starts_on) == ("active", "paid", reload(db, oid).ends_on + timedelta(days=1))
    one, two = slots(db, new.id)
    assert (one.status, one.caregiver_id, two.status, two.caregiver_id) == ("filled", a.id, "filled", b.id)  # the same positions, the same people
    for s, cg in ((one, a), (two, b)):
        child = db.get(Booking, s.booking_id)
        assert (child.status, child.caregiver_id, child.dispatch_state) == (BookingStatus.ACCEPTED, cg.id, "matched")
        first = datetime.fromisoformat(child.recurrence["start_date"]).date()
        assert first >= new.starts_on > reload(db, oid).ends_on  # no overlap with the old term's last visit
        assert first > old_last_visit
        note = db.query(BookingNotification).filter_by(booking_id=child.id, caregiver_id=cg.id, title="Your care package continues").one()
        assert note.response == "continued" and "month 1 of 1" in note.message
    assert [p["data"]["type"] for p in told["push"]].count("package_renewal") == 1
    assert sorted(p["title"] for p in told["push"] if p["data"]["type"] == "job_assigned") == ["Your care package continues"] * 2  # each carer told


def test_a_carer_who_cannot_continue_goes_to_ordinary_dispatch_and_the_other_still_continues(db, client, patient, fake_paystack, told):
    oid, a, b = staffed(db, client, patient.user)
    db.query(Caregiver).filter(Caregiver.id == a.id).update({"profile_status": "suspended"})
    db.commit()
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    pay.settle_order_payment(db, new.id, new.total_kobo, currency="NGN")
    one, two = slots(db, new.id)
    assert (one.status, one.caregiver_id) == ("open", None) and (two.status, two.caregiver_id) == ("filled", b.id)
    assert db.get(Booking, one.booking_id).dispatch_state == "dispatching"


def test_a_renewal_of_an_unstaffed_term_is_dispatched_like_any_first_month(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    pay.settle_order_payment(db, new.id, new.total_kobo, currency="NGN")
    assert [(s.status, s.caregiver_id) for s in slots(db, new.id)] == [("open", None), ("open", None)]


def test_a_renewal_does_not_touch_the_old_orders_money_slots_or_visits(db, client, patient, fake_paystack, told):
    oid, a, b = staffed(db, client, patient.user)
    before = [(s.id, s.status, s.caregiver_id) for s in slots(db, oid)]
    paid = reload(db, oid).paid_kobo
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    pay.settle_order_payment(db, new.id, new.total_kobo, currency="NGN")
    assert [(s.id, s.status, s.caregiver_id) for s in slots(db, oid)] == before
    assert reload(db, oid).paid_kobo == paid and reload(db, oid).status == "active"


# --- the checkout path: change tier or term ---------------------------------------------------------------------------------------------
def renew_body(oid, **kw):
    body = dict(idempotency_key=uuid.uuid4().hex, task_codes=list(CARER_TASKS), condition_codes=[], term_months=3, tier="gold",
                specialist_choices=[CHOICE], patient_address="12 Placeholder Street, Ikeja", patient_latitude=LAT, patient_longitude=LON,
                patient_city="Lagos", patient_state="Lagos", booking_for="Myself", renews_order_id=str(oid))
    body.update(kw)
    return body


def test_the_patient_renews_with_another_tier_and_term_through_the_checkout(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    r = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(patient.user))
    assert r.status_code == 201, r.text
    out = r.json()
    old = reload(db, oid)
    assert (out["tier"], out["term_months"], out["renews_order_id"], out["status"]) == ("gold", 3, str(oid), "pending_payment")
    assert out["starts_on"] == (old.ends_on + timedelta(days=1)).isoformat() and out["payment_url"]
    assert out["renewal_of"]["previous_term_months"] == 1 and out["renewal_of"]["price_changed"] is True
    assert reload(db, uuid.UUID(out["id"])).payment_expires_at == orders.renewal_expiry(old)
    assert client.get(f"{API}/orders/{oid}", headers=auth_headers(patient.user)).json()["renewal"]["id"] == out["id"]


def test_a_renewal_the_cron_made_unpaid_is_replaced_by_the_patients_own_and_only_one_stays_live(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    renewal.renew_due_orders(db, datetime.utcnow())
    auto = renewals(db, oid)[0]
    r = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(patient.user))
    assert r.status_code == 201
    assert reload(db, auto.id).status == "expired"
    live = [o for o in renewals(db, oid) if o.status == "pending_payment"]
    assert [str(o.id) for o in live] == [r.json()["id"]]
    assert renewal.renew_due_orders(db, datetime.utcnow()) == 0 and len(renewals(db, oid)) == 2  # and the cron makes no third


def test_a_paid_renewal_is_final_a_second_one_is_refused(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    first = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(patient.user)).json()
    assert pay.settle_order_payment(db, uuid.UUID(first["id"]), first["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    r = client.post(f"{API}/orders", json=renew_body(oid, tier="premium"), headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_renewed"
    assert r.json()["detail"]["renewal_order_id"] == first["id"]
    assert len(renewals(db, oid)) == 1


def test_the_checkout_refuses_what_cannot_be_renewed(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    r = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "renewal_not_open"  # a month from the end is too early
    assert r.json()["detail"]["opens_on"] == (reload(db, oid).ends_on - timedelta(days=settings.CARE_PACKAGE_RENEWAL_LEAD_DAYS)).isoformat()

    end_in(db, oid, 3)
    r = client.post(f"{API}/orders", json=renew_body(oid, starts_on=str(orders.home_today(datetime.utcnow()) + timedelta(days=1))),
                    headers=auth_headers(patient.user))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_start_date"  # the day the old one ends plus one, or nothing

    stranger = make_patient(db)
    r = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(stranger.user))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "order_not_found"  # another patient's order is not there

    unpaid = checkout(client, patient.user)
    r = client.post(f"{API}/orders", json=renew_body(unpaid["id"]), headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "order_not_renewable"
    assert renewals(db, oid) == []


def test_the_same_checkout_key_returns_the_same_renewal(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    body = renew_body(oid)
    first = client.post(f"{API}/orders", json=body, headers=auth_headers(patient.user))
    again = client.post(f"{API}/orders", json=body, headers=auth_headers(patient.user))
    assert (first.status_code, again.status_code, first.json()["id"] == again.json()["id"]) == (201, 200, True)
    assert len(renewals(db, oid)) == 1


# --- reads --------------------------------------------------------------------------------------------------------------------------------
def test_a_running_order_says_when_its_renewal_opens_and_has_none_until_then(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    out = client.get(f"{API}/orders/{oid}", headers=auth_headers(patient.user)).json()
    assert out["renewal"] is None and out["renews_order_id"] is None and out["renewal_of"] is None
    assert out["renewal_opens_on"] == (reload(db, oid).ends_on - timedelta(days=7)).isoformat()
    unpaid = checkout(client, patient.user)
    assert unpaid["renewal_opens_on"] is None  # nothing to renew until it is paid


def test_the_admin_list_shows_renewals_and_filters_them_and_the_orders_about_to_end(db, client, patient, fake_paystack, told):
    admin = make_admin(db, ["finance"])
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    renewal.renew_due_orders(db, datetime.utcnow())
    new = renewals(db, oid)[0]
    rows = client.get("/api/v1/admin/packages/orders?is_renewal=true", headers=auth_headers(admin)).json()["items"]
    assert [(r["id"], r["renews_order_id"]) for r in rows] == [(str(new.id), str(oid))]
    firsts = client.get("/api/v1/admin/packages/orders?is_renewal=false&ends_within_days=7", headers=auth_headers(admin)).json()["items"]
    assert [r["id"] for r in firsts] == [str(oid)] and firsts[0]["ends_on"] == reload(db, oid).ends_on.isoformat()
    assert client.get("/api/v1/admin/packages/orders?ends_within_days=1", headers=auth_headers(admin)).json()["items"] == []


# --- the database -------------------------------------------------------------------------------------------------------------------------
def test_the_database_allows_one_live_renewal_per_order_and_frees_the_slot_when_it_expires(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    first = renewals(db, oid)[0]
    twin = {c.name: getattr(first, c.name) for c in CarePackageOrder.__table__.columns}
    twin.update(id=uuid.uuid4(), order_code="PKG-TWINTWIN", paystack_reference="PKG_TWIN", idempotency_key="twin-key-twin-key-1")
    db.add(CarePackageOrder(**twin))
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    db.query(CarePackageOrder).filter(CarePackageOrder.id == first.id).update({"status": "expired"})
    db.commit()
    db.add(CarePackageOrder(**twin))
    db.commit()  # an expired renewal no longer counts


def test_an_order_cannot_renew_itself(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    with pytest.raises(IntegrityError):
        db.query(CarePackageOrder).filter(CarePackageOrder.id == oid).update({"renews_order_id": oid})
        db.commit()
    db.rollback()


# --- review findings -----------------------------------------------------------------------------------------------------------------------
def test_a_renewal_at_another_address_is_not_pre_assigned_the_carers_choose(db, client, patient, fake_paystack, told):
    oid, a, b = staffed(db, client, patient.user)
    end_in(db, oid, 3)
    r = client.post(f"{API}/orders", json=renew_body(oid, tier="basic", term_months=1, specialist_choices=[], patient_address="9 Another Road, Abuja",
                                                      patient_latitude=9.07, patient_longitude=7.4, patient_city="Abuja", patient_state="FCT"),
                    headers=auth_headers(patient.user))
    assert r.status_code == 201, r.text
    new = uuid.UUID(r.json()["id"])
    assert pay.settle_order_payment(db, new, r.json()["price"]["total_kobo"], currency="NGN") == pay.SettleOutcome.PAID
    assert [(s.status, s.caregiver_id) for s in slots(db, new)] == [("open", None), ("open", None)]  # offered, not assigned


def test_a_renewal_at_the_same_place_still_continues_the_carers(db, client, patient, fake_paystack, told):
    oid, a, b = staffed(db, client, patient.user)
    end_in(db, oid, 3)
    r = client.post(f"{API}/orders", json=renew_body(oid, tier="basic", term_months=1, specialist_choices=[]), headers=auth_headers(patient.user))
    new = uuid.UUID(r.json()["id"])
    pay.settle_order_payment(db, new, r.json()["price"]["total_kobo"], currency="NGN")
    assert [s.caregiver_id for s in slots(db, new)] == [a.id, b.id]


def test_a_client_key_with_the_servers_prefix_is_refused(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    r = client.post(f"{API}/orders", json=renew_body(oid, idempotency_key="renewal-" + "a" * 20), headers=auth_headers(patient.user))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_idempotency_key"


def test_a_renewal_the_patient_already_paid_is_not_replaced_even_if_the_webhook_was_late(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    renewal.renew_due_orders(db, datetime.utcnow())
    auto = renewals(db, oid)[0]
    fake_paystack.paid.add(auto.paystack_reference)  # Paystack took the money; the webhook has not arrived
    r = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(patient.user))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_renewed"
    auto = reload(db, auto.id)
    assert (auto.status, auto.payment_status) == ("active", "paid")  # settled by the check, never expired
    assert len(renewals(db, oid)) == 1


def test_paystack_not_answering_refuses_the_replacement(db, client, patient, fake_paystack, told, monkeypatch):
    oid = one_month(db, client, patient.user)
    end_in(db, oid, 3)
    renewal.renew_due_orders(db, datetime.utcnow())
    from app.services.paystack import PaystackService
    monkeypatch.setattr(PaystackService, "verify_transaction", lambda self, ref: {"status": False, "unreachable": True})
    r = client.post(f"{API}/orders", json=renew_body(oid), headers=auth_headers(patient.user))
    assert r.status_code == 503 and r.json()["detail"]["code"] == "payment_check_unavailable"
    assert [o.status for o in renewals(db, oid)] == ["pending_payment"]


def test_a_renewal_paid_after_its_deadline_is_not_activated_even_before_the_sweep_runs(db, client, patient, fake_paystack, told):
    oid = one_month(db, client, patient.user)
    renewal.renew_due_orders(db, inside(db, oid))
    new = renewals(db, oid)[0]
    late = orders.renewal_expiry(reload(db, oid)) + timedelta(minutes=2)  # the sweep has not run yet
    assert pay.settle_order_payment(db, new.id, new.total_kobo, now=late, currency="NGN") == pay.SettleOutcome.PAID_NOT_ACTIVATED
    new = reload(db, new.id)
    assert (new.status, new.payment_status, new.refund_required, new.refund_required_reason) == ("expired", "paid", True, "paid_after_expiry")
    assert slots(db, new.id) == []
