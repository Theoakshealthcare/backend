"""Care package orders (slice 3): creating one. The server prices it, snapshots it, and one checkout makes one order.

Money-adjacent, so the tests prove what must never happen: a client-chosen price or patient, an order priced from a stale catalogue,
a second order for one checkout (also under a race), a snapshot that moves when the catalogue or the pay terms change, and another
patient reading or paying someone else's order. Paystack is the shared fake; nothing here pays, refunds or credits anyone.
"""

import threading
import uuid
from datetime import date, datetime, timedelta

import pytest
from sqlalchemy import text

from app.db.models.care_package import CarePackageAddon, CarePackagePlan
from app.db.models.care_package_order import CarePackageOrder, CarePackagePayWeight
from app.db.session import SessionLocal
from app.services import care_package_orders as orders
from app.services import care_packages
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.policy_helpers import set_policy

API = "/api/v1/packages"
CARER_BASIC = 17_000_000


@pytest.fixture
def patient(db):
    return make_patient(db)


def body(**kw):
    base = dict(idempotency_key=uuid.uuid4().hex, task_codes=["laundry"], term_months=1, tier="basic",
                patient_address="12 Placeholder Street, Ikeja", patient_latitude=6.6018, patient_longitude=3.3515,
                patient_city="Lagos", patient_state="Lagos", booking_for="Myself")
    base.update(kw)
    return base


def place(client, user, payload):
    return client.post(f"{API}/orders", json=payload, headers=auth_headers(user))


def rows(db):
    db.expire_all()
    return db.query(CarePackageOrder).all()


def detail(r):
    return r.json()["detail"]


# --- who may order -------------------------------------------------------------------------------------------------------
def test_an_order_needs_a_signed_in_patient(db, client, patient, fake_paystack):
    assert client.post(f"{API}/orders", json=body()).status_code == 401
    assert place(client, make_caregiver(db).user, body()).status_code == 403
    assert rows(db) == [] and fake_paystack.initialised == []


# --- the happy path --------------------------------------------------------------------------------------------------------
def test_an_order_is_priced_like_the_quote_snapshotted_and_sent_to_paystack(db, client, patient, fake_paystack):
    payload = body()
    r = place(client, patient.user, payload)
    assert r.status_code == 201, r.text
    out = r.json()
    quoted = client.post(f"{API}/quote", json={"task_codes": ["laundry"], "tier": "basic"}, headers=auth_headers(patient.user)).json()
    assert out["price"] == {k: quoted["selected"]["price"][k] for k in out["price"]}  # the quote's own numbers
    assert out["price"]["total_kobo"] == CARER_BASIC
    assert (out["status"], out["payment_status"], out["family"], out["tier"]) == ("pending_payment", "pending", "carer", "basic")
    assert out["order_code"].startswith("PKG-") and len(out["order_code"]) == 12
    assert out["payment_url"].startswith("https://checkout.paystack.com/") and out["payment_error"] is None
    assert out["plan"] == {"display_name": "Carers Basic", "provider_slots": [{"kind": "carer", "count": 2}], "monthly_visits": []}
    assert out["patient_address"] == payload["patient_address"] and out["booking_for"] == "Myself"

    [sent] = fake_paystack.initialised  # what Paystack was asked to charge: the order's own total and reference
    assert (sent["amount"], sent["reference"]) == (CARER_BASIC, out["paystack_reference"])
    assert out["paystack_reference"].startswith("PKG_") and sent["metadata"]["kind"] == "care_package"
    assert sent["metadata"]["order_id"] == out["id"] and sent["email"] == patient.user.email

    [order] = rows(db)
    assert order.patient_id == patient.id  # the patient is whoever's token made the request
    assert order.paystack_authorization_url == out["payment_url"] and order.payment_expires_at > datetime.utcnow()


def test_the_order_is_a_full_snapshot_with_discount_addons_and_a_start_date(db, client, patient, fake_paystack):
    start = (datetime.utcnow() + timedelta(days=5)).date().isoformat()
    r = place(client, patient.user, body(term_months=6, addon_codes=["doctor_visit"], starts_on=start, channels=["bank_transfer"]))
    assert r.status_code == 201, r.text
    out = r.json()
    assert out["price"] == {"monthly_package_kobo": CARER_BASIC, "monthly_addons_kobo": 5_000_000,
                            "subtotal_kobo": 132_000_000, "discount_kobo": 1_000_000, "total_kobo": 131_000_000}
    assert out["addons"] == [{"code": "doctor_visit", "display_name": "Monthly doctor visit", "visit_kind": "doctor", "monthly_price_kobo": 5_000_000}]
    assert out["starts_on"] == start and out["term_months"] == 6
    assert fake_paystack.initialised[0]["channels"] == ["bank_transfer"] and fake_paystack.initialised[0]["amount"] == 131_000_000


def test_conditions_are_health_data_encrypted_at_rest_and_read_back_by_their_owner(db, client, patient, fake_paystack):
    out = place(client, patient.user, body(condition_codes=["stroke", "diabetes"])).json()
    assert out["condition_codes"] == ["stroke", "diabetes"]
    stored = db.execute(text("SELECT condition_codes_encrypted FROM care_package_orders")).scalar()
    assert stored and "stroke" not in stored
    assert place(client, patient.user, body()).json()["condition_codes"] == []


# --- the server prices, never the client -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("field,value", [("total_kobo", 1), ("price", {"total_kobo": 1}), ("patient_id", str(uuid.uuid4())),
                                         ("plan_id", str(uuid.uuid4())), ("monthly_price_kobo", 1), ("status", "active"),
                                         ("payment_status", "paid"), ("discount_kobo", 99_999_999)])
def test_a_client_cannot_send_a_price_a_patient_a_plan_or_a_status(db, client, patient, fake_paystack, field, value):
    r = place(client, patient.user, body(**{field: value}))
    assert r.status_code == 422, r.text
    assert rows(db) == [] and fake_paystack.initialised == []


def test_the_total_comes_from_the_live_catalogue_not_from_an_earlier_quote(db, client, patient, fake_paystack):
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    plan.monthly_price_kobo = 18_000_000
    db.commit()
    out = place(client, patient.user, body()).json()
    assert out["price"]["total_kobo"] == 18_000_000 and fake_paystack.initialised[0]["amount"] == 18_000_000


def test_a_total_the_patient_was_shown_that_is_stale_creates_nothing(db, client, patient, fake_paystack):
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    plan.monthly_price_kobo = 18_000_000
    db.commit()
    r = place(client, patient.user, body(expected_total_kobo=CARER_BASIC))
    assert r.status_code == 409 and detail(r)["code"] == "price_changed"
    assert detail(r)["current_total_kobo"] == 18_000_000 and detail(r)["expected_total_kobo"] == CARER_BASIC
    assert rows(db) == [] and fake_paystack.initialised == []
    assert place(client, patient.user, body(expected_total_kobo=18_000_000)).status_code == 201


def test_the_snapshot_does_not_move_when_the_catalogue_or_the_plan_changes_later(db, client, patient, fake_paystack):
    out = place(client, patient.user, body(addon_codes=["doctor_visit"])).json()
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    plan.monthly_price_kobo, plan.enabled, plan.provider_slots = 99_000_000, False, [{"kind": "carer", "count": 5}]
    db.query(CarePackageAddon).filter_by(code="doctor_visit").one().monthly_price_kobo = 9_000_000
    db.commit()
    again = client.get(f"{API}/orders/{out['id']}", headers=auth_headers(patient.user)).json()
    assert again["price"] == out["price"] and again["addons"] == out["addons"] and again["plan"] == out["plan"]


@pytest.mark.parametrize("change,code", [({"task_codes": []}, "no_tasks_selected"), ({"task_codes": ["nope"]}, "unknown_task"),
                                         ({"condition_codes": ["nope"]}, "unknown_condition"), ({"addon_codes": ["nope"]}, "unknown_addon"),
                                         ({"addon_codes": ["nurse_visit"], "task_codes": ["wound_dressing"]}, "addon_not_available"),
                                         ({"term_months": 13}, "invalid_term"), ({"term_months": 0}, "invalid_term")])
def test_what_the_quote_refuses_the_order_refuses_with_the_same_code(db, client, patient, fake_paystack, change, code):
    r = place(client, patient.user, body(**change))
    assert r.status_code == 422 and detail(r)["code"] == code, r.text
    assert rows(db) == []


def test_a_tier_is_required_and_must_be_one_of_the_three(db, client, patient, fake_paystack):
    assert place(client, patient.user, {k: v for k, v in body().items() if k != "tier"}).status_code == 422
    assert place(client, patient.user, body(tier="platinum")).status_code == 422
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="gold").one()
    plan.enabled = False
    db.commit()
    r = place(client, patient.user, body(tier="gold"))
    assert r.status_code == 422 and detail(r)["code"] == "tier_unavailable"


def test_the_start_date_must_be_today_or_within_sixty_days(db, client, patient, fake_paystack):
    today = datetime.utcnow().date()
    for bad in (today - timedelta(days=2), today + timedelta(days=62)):
        r = place(client, patient.user, body(starts_on=bad.isoformat()))
        assert r.status_code == 422 and detail(r)["code"] == "invalid_start_date"
    assert rows(db) == []
    default = place(client, patient.user, body()).json()
    assert date.fromisoformat(default["starts_on"]) >= today  # tomorrow in Lagos


def test_the_term_runs_whole_months_from_the_start_date():
    now = datetime(2026, 12, 1, 8, 0)
    assert orders.term_dates(date(2026, 12, 15), 1, now) == (date(2026, 12, 15), date(2027, 1, 14))
    assert orders.term_dates(date(2026, 12, 15), 3, now) == (date(2026, 12, 15), date(2027, 3, 14))
    assert orders.term_dates(date(2026, 12, 31), 2, now) == (date(2026, 12, 31), date(2027, 2, 27))  # a short month clamps
    assert orders.term_dates(None, 1, now)[0] == date(2026, 12, 2)
    assert orders.term_dates(date(2026, 12, 1), 12, datetime(2026, 11, 30, 23, 30))[0] == date(2026, 12, 1)  # 00:30 in Lagos is already the 1st


# --- either/or visits ------------------------------------------------------------------------------------------------------------
GOLD = dict(tier="gold")


def test_a_gold_package_needs_the_either_or_pick_and_stores_it(db, client, patient, fake_paystack):
    pick = {"kinds": ["nutritionist", "physiotherapist"], "kind": "physiotherapist"}
    r = place(client, patient.user, body(**GOLD))
    assert r.status_code == 422 and detail(r)["code"] == "choice_required" and detail(r)["kinds"] == ["nutritionist", "physiotherapist"]
    r = place(client, patient.user, body(**GOLD, specialist_choices=[{"kinds": ["nutritionist", "physiotherapist"], "kind": "doctor"}]))
    assert r.status_code == 422 and detail(r)["code"] == "invalid_choice"
    r = place(client, patient.user, body(**GOLD, specialist_choices=[pick, pick]))
    assert r.status_code == 422 and detail(r)["code"] == "choice_not_needed"
    assert rows(db) == []
    ok = place(client, patient.user, body(**GOLD, specialist_choices=[pick]))
    assert ok.status_code == 201 and ok.json()["specialist_choices"] == [pick]


def test_a_choice_for_a_package_with_nothing_to_choose_is_refused(db, client, patient, fake_paystack):
    r = place(client, patient.user, body(specialist_choices=[{"kinds": ["nutritionist", "physiotherapist"], "kind": "nutritionist"}]))
    assert r.status_code == 422 and detail(r)["code"] == "choice_not_needed"


# --- the pay terms snapshot ---------------------------------------------------------------------------------------------------------
def pay_terms(db, order_id):
    db.expire_all()
    return db.get(CarePackageOrder, uuid.UUID(order_id)).pay_terms


def test_each_providers_monthly_pay_is_snapshotted_with_the_cut_and_the_weights(db, client, patient, fake_paystack):
    pick = {"kinds": ["nutritionist", "physiotherapist"], "kind": "nutritionist"}
    terms = pay_terms(db, place(client, patient.user, body(**GOLD, specialist_choices=[pick], addon_codes=["doctor_visit"])).json()["id"])
    assert terms["cut_percent"] == 20 and terms["weights"] == {k: "1.000" for k in ("carer", "doctor", "nurse", "nutritionist", "physiotherapist")}
    monthly = terms["monthly"]
    assert (monthly["package_kobo"], monthly["pool_kobo"], monthly["platform_kobo"]) == (22_000_000, 17_600_000, 4_400_002)
    assert [(u["unit"], u["kind"], u["provider_pay_kobo"]) for u in monthly["units"]] == [
        ("slot", "carer", 5_866_666), ("slot", "carer", 5_866_666), ("visit", "nutritionist", 5_866_666)]
    assert terms["addon_visits"] == [{"code": "doctor_visit", "visit_kind": "doctor", "monthly_price_kobo": 5_000_000, "provider_pay_kobo": 4_000_000}]


def test_a_change_of_weights_or_cut_reaches_new_orders_only(db, client, patient, fake_paystack):
    first = place(client, patient.user, body()).json()["id"]
    db.query(CarePackagePayWeight).filter_by(kind="carer").one().weight = 2
    db.commit()
    set_policy(db, caregiver_visit_share_percent=70)
    second = place(client, patient.user, body()).json()["id"]
    old, new = pay_terms(db, first), pay_terms(db, second)
    assert old["cut_percent"] == 20 and old["weights"]["carer"] == "1.000" and old["monthly"]["pool_kobo"] == 13_600_000
    assert new["cut_percent"] == 30 and new["weights"]["carer"] == "2.000" and new["monthly"]["pool_kobo"] == 11_900_000
    assert [u["provider_pay_kobo"] for u in new["monthly"]["units"]] == [5_950_000, 5_950_000]


def test_a_missing_pay_weight_blocks_the_order_instead_of_guessing(db, client, patient, fake_paystack):
    db.query(CarePackagePayWeight).filter_by(kind="carer").delete()
    db.commit()
    r = place(client, patient.user, body())
    assert r.status_code == 503 and detail(r)["code"] == "pay_terms_unavailable"
    assert rows(db) == [] and fake_paystack.initialised == []


# --- one order per checkout --------------------------------------------------------------------------------------------------------
def test_the_same_key_and_request_returns_the_first_order_and_never_a_second(db, client, patient, fake_paystack):
    payload = body()
    first = place(client, patient.user, payload)
    again = place(client, patient.user, payload)
    assert (first.status_code, again.status_code) == (201, 200)
    assert again.json()["id"] == first.json()["id"] and again.json()["payment_url"] == first.json()["payment_url"]
    assert len(rows(db)) == 1 and len(fake_paystack.initialised) == 1  # no second order, no second Paystack transaction


def test_the_same_key_with_a_different_request_is_refused(db, client, patient, fake_paystack):
    payload = body()
    assert place(client, patient.user, payload).status_code == 201
    for change in ({"term_months": 3}, {"tier": "premium"}, {"patient_city": "Abuja"}, {"task_codes": ["laundry", "bathing_grooming"]}):
        r = place(client, patient.user, {**payload, **change})
        assert r.status_code == 409 and detail(r)["code"] == "idempotency_key_reused", change
    assert len(rows(db)) == 1


def test_a_key_belongs_to_one_patient(db, client, patient, fake_paystack):
    other = make_patient(db)
    payload = body()
    mine, theirs = place(client, patient.user, payload), place(client, other.user, payload)
    assert (mine.status_code, theirs.status_code) == (201, 201) and mine.json()["id"] != theirs.json()["id"]
    assert {o.patient_id for o in rows(db)} == {patient.id, other.id}


def test_two_requests_racing_on_one_key_make_one_order(db, patient, fake_paystack, monkeypatch):
    request = orders.OrderCreateIn(**body())
    barrier, out = threading.Barrier(2), []
    real = care_packages.quote

    def slow_quote(*a, **kw):  # both requests have passed the "is there an earlier order" check before either inserts
        result = real(*a, **kw)
        try:
            barrier.wait(5)
        except threading.BrokenBarrierError:
            pass
        return result

    monkeypatch.setattr(care_packages, "quote", slow_quote)

    def go():
        s = SessionLocal()
        try:
            out.append(orders.create_order(s, s.merge(patient.user, load=False), request))
        except Exception as exc:  # noqa: BLE001
            out.append(exc)
        finally:
            s.close()

    threads = [threading.Thread(target=go) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert all(isinstance(r, tuple) for r in out), out
    assert sorted(created for _o, created in out) == [False, True]
    assert len({o.id for o, _c in out}) == 1 and len(rows(db)) == 1


# --- paystack trouble ---------------------------------------------------------------------------------------------------------------
def test_if_paystack_will_not_start_the_payment_the_order_stays_and_the_link_can_be_asked_for_again(db, client, patient, fake_paystack):
    fake_paystack.fail_init = "Paystack is down"
    r = place(client, patient.user, body())
    assert r.status_code == 201 and r.json()["payment_url"] is None and r.json()["payment_error"] == "Paystack is down"
    [order] = rows(db)
    assert (order.status, order.payment_status, order.paystack_authorization_url) == ("pending_payment", "pending", None)
    fake_paystack.fail_init = None
    link = client.post(f"{API}/orders/{order.id}/payment-link", headers=auth_headers(patient.user))
    assert link.status_code == 200 and link.json()["payment_url"].startswith("https://checkout.paystack.com/")


# --- reads -------------------------------------------------------------------------------------------------------------------------
def test_a_patient_reads_their_own_orders_newest_first_and_nobody_elses(db, client, patient, fake_paystack):
    other = make_patient(db)
    a = place(client, patient.user, body()).json()
    b = place(client, patient.user, body(tier="premium")).json()
    foreign = place(client, other.user, body()).json()
    listing = client.get(f"{API}/orders", headers=auth_headers(patient.user)).json()
    assert [o["id"] for o in listing["items"]] == [b["id"], a["id"]] and listing["total"] == 2
    page = client.get(f"{API}/orders?limit=1&offset=1", headers=auth_headers(patient.user)).json()
    assert [o["id"] for o in page["items"]] == [a["id"]] and page["total"] == 2 and page["limit"] == 1
    assert client.get(f"{API}/orders/{a['id']}", headers=auth_headers(patient.user)).json()["id"] == a["id"]
    r = client.get(f"{API}/orders/{foreign['id']}", headers=auth_headers(patient.user))
    assert r.status_code == 404 and detail(r)["code"] == "order_not_found"  # the same answer as for an id that does not exist
    assert client.get(f"{API}/orders/{uuid.uuid4()}", headers=auth_headers(patient.user)).status_code == 404
    assert client.get(f"{API}/orders", headers=auth_headers(make_caregiver(db).user)).status_code == 403
    assert client.get(f"{API}/orders").status_code == 401


def test_the_patient_never_sees_the_pay_terms_or_the_key(db, client, patient, fake_paystack):
    out = place(client, patient.user, body()).json()
    assert not {"pay_terms", "idempotency_key", "request_hash", "paystack_fee_kobo", "payment_failure_reason"} & set(out)


# --- the admin read ----------------------------------------------------------------------------------------------------------------
def test_admin_reads_orders_with_the_pay_terms_and_filters(db, client, patient, fake_paystack):
    first = place(client, patient.user, body()).json()
    place(client, make_patient(db).user, body(tier="premium"))
    admin = make_admin(db, ("support",))
    headers = auth_headers(admin)
    base = "/api/v1/admin/packages/orders"
    listing = client.get(base, headers=headers).json()
    assert listing["total"] == 2 and {i["tier"] for i in listing["items"]} == {"basic", "premium"}
    assert {"order_code", "patient_id", "patient_name", "total_kobo", "status", "payment_status", "refund_required"} <= set(listing["items"][0])
    assert client.get(f"{base}?status=expired", headers=headers).json()["total"] == 0
    assert client.get(f"{base}?payment_status=pending&patient_id={patient.id}", headers=headers).json()["total"] == 1
    assert client.get(f"{base}?q={first['order_code'][:7].lower()}", headers=headers).json()["total"] >= 1
    assert client.get(f"{base}?status=bogus", headers=headers).status_code == 422
    one = client.get(f"{base}/{first['id']}", headers=headers).json()
    assert one["pay_terms"]["cut_percent"] == 20 and one["idempotency_key"] and one["patient_name"] == "Test P."  # a Support admin lacks people.pii: shortened, as on an admin booking (test_care_package_staffing_admin)
    assert one["patient_masked"] is True and one["patient_address"] is None and one["address_visible"] is False
    assert "condition_codes" not in one  # health data stays out of the admin read in this slice
    assert client.get(f"{base}/{uuid.uuid4()}", headers=headers).status_code == 404


def test_a_patient_token_cannot_read_the_admin_orders(db, client, patient, fake_paystack):
    assert client.get("/api/v1/admin/packages/orders", headers=auth_headers(patient.user)).status_code in (401, 403)
    assert client.get("/api/v1/admin/packages/orders").status_code in (401, 403)


# --- the catalogue moves between the quote and the snapshot -------------------------------------------------------------------------
def test_pay_shares_and_addon_prices_come_from_the_quoted_price_not_a_second_read(db, client, patient, fake_paystack, monkeypatch):
    real = care_packages.quote

    def quote_then_an_admin_edits_prices(*a, **kw):
        result = real(*a, **kw)  # the price the patient is charged is fixed here
        s = SessionLocal()
        try:
            s.query(CarePackagePlan).filter_by(family="carer", tier="basic").one().monthly_price_kobo = 30_000_000
            s.query(CarePackageAddon).filter_by(code="doctor_visit").one().monthly_price_kobo = 9_000_000
            s.commit()
        finally:
            s.close()
        return result

    monkeypatch.setattr(care_packages, "quote", quote_then_an_admin_edits_prices)
    out = place(client, patient.user, body(addon_codes=["doctor_visit"])).json()
    assert out["price"]["total_kobo"] == 22_000_000 and out["addons"][0]["monthly_price_kobo"] == 5_000_000  # what was charged
    terms = pay_terms(db, out["id"])
    assert terms["monthly"]["package_kobo"] == 17_000_000 and terms["monthly"]["pool_kobo"] == 13_600_000
    assert [u["provider_pay_kobo"] for u in terms["monthly"]["units"]] == [6_800_000, 6_800_000]
    assert terms["addon_visits"][0]["monthly_price_kobo"] == 5_000_000 and terms["addon_visits"][0]["provider_pay_kobo"] == 4_000_000
    assert fake_paystack.initialised[0]["amount"] == 22_000_000


# --- key rotation reaches the sealed conditions ------------------------------------------------------------------------------------------
def test_key_rotation_reaches_the_order_conditions_and_the_order_still_reads(db, client, patient, fake_paystack):
    from scripts.reencrypt_health_data import reencrypt

    out = place(client, patient.user, body(condition_codes=["stroke", "diabetes"])).json()
    place(client, patient.user, body())  # an order with no conditions has a NULL column: skipped, not an error
    report = reencrypt(dry_run=False)["care_package_orders.condition_codes_encrypted"]
    assert report.rotated == 1 and report.unreadable == 0
    again = client.get(f"{API}/orders/{out['id']}", headers=auth_headers(patient.user))
    assert again.status_code == 200 and again.json()["condition_codes"] == ["stroke", "diabetes"]


# --- the resolved slot schedule is part of what was sold ------------------------------------------------------------------------------
def test_the_resolved_slot_schedule_is_snapshotted_and_a_later_setting_change_does_not_move_it(db, client, patient, fake_paystack, monkeypatch):
    from app.core.config import settings

    out = place(client, patient.user, body(tier="gold", specialist_choices=[{"kinds": ["nutritionist", "physiotherapist"], "kind": "nutritionist"}])).json()
    sold = {"pattern": "weekdays", "confirmed": False,
            "slots": [{"kind": "carer", "count": 2, "visit_minutes": 240, "term_days": 30, "visit_days": 22}]}
    db.expire_all()
    assert db.get(CarePackageOrder, uuid.UUID(out["id"])).plan_snapshot["slot_schedule"] == sold
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_PATTERN", "daily")
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_VISIT_MINUTES", 360)
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED", True)
    client.get(f"{API}/orders/{out['id']}", headers=auth_headers(patient.user))  # reading it again changes nothing
    db.expire_all()
    assert db.get(CarePackageOrder, uuid.UUID(out["id"])).plan_snapshot["slot_schedule"] == sold
    later = place(client, patient.user, body(tier="gold", specialist_choices=[{"kinds": ["nutritionist", "physiotherapist"], "kind": "nutritionist"}])).json()
    db.expire_all()
    assert db.get(CarePackageOrder, uuid.UUID(later["id"])).plan_snapshot["slot_schedule"] == {
        "pattern": "daily", "confirmed": True, "slots": [{"kind": "carer", "count": 2, "visit_minutes": 360, "term_days": 30, "visit_days": 30}]}
