"""Care packages, admin catalogue edit (slice 2): the admin read, the audited PUTs (plans, add-ons, discounts, tasks, conditions,
pay weights), the version check, the validation and tier rules, idempotency, and the one property that matters most: an order
already sold keeps the price and pay shares it was sold with."""

import uuid

import pytest
from sqlalchemy import func

from app.db.models.audit import AdminAuditLog
from app.db.models.care_package import CarePackageAddon, CarePackageCondition, CarePackagePlan, CarePackageTask
from app.db.models.care_package_order import CarePackagePayWeight
from app.tests.factories import auth_headers, make_admin, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)
from app.tests.test_care_package_staffing import checkout, paid_order

ADMIN = "/api/v1/admin/packages"
PKG = "/api/v1/packages"
STALE = "stale_version"


@pytest.fixture
def admin(db):
    return make_admin(db, password=None)


@pytest.fixture
def hdr(admin):
    return auth_headers(admin)


def read(client, hdr):
    r = client.get(f"{ADMIN}/catalogue", headers=hdr)
    assert r.status_code == 200, r.text
    return r.json()


def plan_of(cat, family, tier):
    return next(p for p in cat["plans"] if (p["family"], p["tier"]) == (family, tier))


def plan_body(plan, **over):
    body = {"display_name": plan["display_name"], "description": plan["description"], "monthly_price_kobo": plan["monthly_price_kobo"],
            "enabled": plan["enabled"], "sort_order": plan["sort_order"], "version": plan["version"], "reason": "Owner asked"}
    body.update(over)
    return body


def put_plan(client, hdr, plan, **over):
    return client.put(f"{ADMIN}/plans/{plan['id']}", json=plan_body(plan, **over), headers=hdr)


def audit_rows(db, action):
    db.expire_all()
    return db.query(AdminAuditLog).filter(AdminAuditLog.action == action).order_by(AdminAuditLog.created_at).all()


def detail(r):
    return r.json()["detail"]


# --- the read -------------------------------------------------------------------------------------------------------------------
def test_the_read_lists_everything_including_what_is_switched_off(client, hdr, db):
    db.query(CarePackageTask).filter(CarePackageTask.code == "laundry").update({"enabled": False})
    db.commit()
    cat = read(client, hdr)
    assert [(p["family"], p["tier"]) for p in cat["plans"]] == [(f, t) for f in ("carer", "nurse", "combo") for t in ("basic", "gold", "premium")]
    assert {a["code"] for a in cat["addons"]} == {"doctor_visit", "nurse_visit"}
    assert [(t["min_months"], t["discount_kobo"]) for t in cat["discounts"]["tiers"]] == [(3, 500000), (6, 1000000), (9, 1500000)]
    assert len(cat["tasks"]) == 24 and len(cat["conditions"]) == 33
    assert next(t for t in cat["tasks"] if t["code"] == "laundry")["enabled"] is False  # a patient would not see it; the admin does
    assert [w["kind"] for w in cat["pay"]["weights"]] == ["carer", "nurse", "nutritionist", "physiotherapist", "doctor"]
    assert {w["weight"] for w in cat["pay"]["weights"]} == {"1.000"}
    assert cat["max_term_months"] == 12 and cat["discounts"]["max_term_months"] == 12
    versions = [p["version"] for p in cat["plans"]]
    assert len(set(versions)) == 9 and all(len(v) == 16 for v in versions)
    carer_basic = plan_of(cat, "carer", "basic")
    assert carer_basic["summary"] == "2 carers" and carer_basic["updated_by_name"] is None


def test_the_read_shows_what_each_provider_is_paid_per_plan(client, hdr):
    shares = {(s["display_name"], s["choice"]): s for s in read(client, hdr)["pay"]["plan_shares"]}
    basic = shares[("Carers Basic", None)]
    assert (basic["pool_kobo"], basic["platform_kobo"]) == (13600000, 3400000)
    assert basic["shares"] == [{"kind": "carer", "label": "Carer", "count": 2, "each_kobo": 6800000}]
    # an either/or plan has one row per choice (design section 8: Carers Gold, 2 carers + 1 visit, 5,866,666 each)
    gold = [s for (name, choice), s in shares.items() if name == "Carers Gold"]
    assert sorted(s["choice"] for s in gold) == ["Nutritionist / Dietitian", "Physiotherapist"]
    assert all(s["pool_kobo"] == 17600000 and s["platform_kobo"] == 4400002 for s in gold)
    assert {sh["each_kobo"] for s in gold for sh in s["shares"]} == {5866666}
    assert read(client, hdr)["pay"]["cut_percent"] == 20


# --- plans ----------------------------------------------------------------------------------------------------------------------
def test_a_plan_edit_changes_the_next_quote_and_writes_one_audit_row(client, hdr, db, admin):
    cat = read(client, hdr)
    plan = plan_of(cat, "carer", "basic")
    r = put_plan(client, hdr, plan, monthly_price_kobo=18000000, display_name="Carers Basic (2 carers)")
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["monthly_price_kobo"] == 18000000 and out["display_name"] == "Carers Basic (2 carers)"
    assert out["version"] != plan["version"] and out["updated_by_name"] == "Test Admin"
    assert out["family"] == "carer" and out["tier"] == "basic" and out["summary"] == "2 carers"

    q = client.post(f"{PKG}/quote", json={"task_codes": ["laundry"], "condition_codes": [], "term_months": 1, "tier": "basic", "addon_codes": []},
                    headers=auth_headers(make_patient(db).user))
    assert q.status_code == 200 and q.json()["selected"]["price"]["total_kobo"] == 18000000

    [row] = audit_rows(db, "care_package.plan.update")
    assert row.admin_user_id == admin.id and row.entity_type == "care_package_plan" and row.entity_id == plan["id"]
    assert row.reason == "Owner asked"
    assert row.before["monthly_price_kobo"] == 17000000 and row.after["monthly_price_kobo"] == 18000000
    assert row.before["family"] == "carer" and row.after["tier"] == "basic"


def test_an_order_already_sold_keeps_its_price_and_pay_shares(client, hdr, db, fake_paystack):
    user = make_patient(db).user
    oid = paid_order(db, client, user, tier="basic")
    mine = auth_headers(user)
    before_patient = client.get(f"{PKG}/orders/{oid}", headers=mine).json()
    before_admin = client.get(f"{ADMIN}/orders/{oid}", headers=hdr).json()
    assert before_admin["pay_terms"]["monthly"]["pool_kobo"] == 13600000

    cat = read(client, hdr)
    assert put_plan(client, hdr, plan_of(cat, "carer", "basic"), monthly_price_kobo=20000000).status_code == 200
    cat = read(client, hdr)
    weights = {w["kind"]: ("3" if w["kind"] == "carer" else w["weight"]) for w in cat["pay"]["weights"]}
    assert client.put(f"{ADMIN}/pay-weights", json={"weights": weights, "version": cat["pay"]["version"], "reason": "test"},
                      headers=hdr).status_code == 200

    assert client.get(f"{PKG}/orders/{oid}", headers=mine).json() == before_patient
    assert client.get(f"{ADMIN}/orders/{oid}", headers=hdr).json() == before_admin
    # while a new order is priced with the new numbers
    assert checkout(client, user, tier="basic")["price"]["total_kobo"] == 20000000


def test_the_same_plan_edit_again_is_a_no_op_even_with_an_old_version(client, hdr, db):
    plan = plan_of(read(client, hdr), "nurse", "gold")
    assert put_plan(client, hdr, plan, enabled=False).status_code == 200
    again = put_plan(client, hdr, plan, enabled=False)  # a retry after a timeout carries the OLD version
    assert again.status_code == 200 and again.json()["enabled"] is False
    assert len(audit_rows(db, "care_package.plan.update")) == 1


def test_an_edit_made_on_an_old_version_is_a_409_with_the_current_version(client, hdr, db):
    plan = plan_of(read(client, hdr), "carer", "gold")
    first = put_plan(client, hdr, plan, monthly_price_kobo=23000000)
    r = put_plan(client, hdr, plan, monthly_price_kobo=24000000)  # somebody else, same starting version
    assert r.status_code == 409
    assert detail(r)["code"] == STALE and detail(r)["current_version"] == first.json()["version"]
    assert "Reload" in detail(r)["message"]
    assert len(audit_rows(db, "care_package.plan.update")) == 1
    assert plan_of(read(client, hdr), "carer", "gold")["monthly_price_kobo"] == 23000000


@pytest.mark.parametrize("over", [
    {"monthly_price_kobo": 0}, {"monthly_price_kobo": -5}, {"monthly_price_kobo": 170000.5}, {"monthly_price_kobo": "17000000"},
    {"monthly_price_kobo": True}, {"monthly_price_kobo": 1_000_000_001}, {"display_name": "  "}, {"sort_order": -1},
    {"enabled": "yes"}, {"reason": ""}, {"reason": "ab"}, {"reason": None}, {"version": ""}, {"nope": 1}])
def test_a_plan_edit_with_a_bad_body_is_refused_and_changes_nothing(client, hdr, db, over):
    plan = plan_of(read(client, hdr), "carer", "basic")
    body = plan_body(plan)
    body.update(over)
    r = client.put(f"{ADMIN}/plans/{plan['id']}", json=body, headers=hdr)
    assert r.status_code == 422, r.text
    assert audit_rows(db, "care_package.plan.update") == []
    assert plan_of(read(client, hdr), "carer", "basic")["monthly_price_kobo"] == 17000000


def test_the_composition_of_a_plan_cannot_be_sent(client, hdr):
    plan = plan_of(read(client, hdr), "carer", "basic")
    r = put_plan(client, hdr, plan, provider_slots=[{"kind": "carer", "count": 9}])
    assert r.status_code == 422


@pytest.mark.parametrize("family, tier, price, dearer, cheaper", [
    ("carer", "gold", 17000000, "Carers Gold", "Carers Basic"),          # not above the tier below
    ("carer", "basic", 22000000, "Carers Gold", "Carers Basic"),         # not below the tier above
    ("carer", "premium", 22000000, "Carers Premium", "Carers Gold"),
    ("nurse", "basic", 17000000, "Nurses Basic", "Carers Basic"),        # nurses cost more than carers at a tier
    ("carer", "premium", 37600000, "Nurses Premium", "Carers Premium"),
    ("combo", "basic", 27000000, "Combo Basic", "Nurses Basic"),   # the combo has both: dearer than nurses
])
def test_the_tier_and_family_price_order_is_enforced(client, hdr, db, family, tier, price, dearer, cheaper):
    cat = read(client, hdr)
    plan = plan_of(cat, family, tier)
    r = put_plan(client, hdr, plan, monthly_price_kobo=price)
    assert r.status_code == 422, r.text
    d = detail(r)
    assert d["code"] == "price_order" and d["dearer"] == dearer and d["cheaper"] == cheaper
    assert "must cost more than" in d["message"]
    assert "\u20a6" in d["message"] and "(N" not in d["message"]  # ADM-15: the naira sign, not a letter N
    assert audit_rows(db, "care_package.plan.update") == []


def test_a_price_equal_to_its_neighbour_is_refused_and_one_kobo_above_is_allowed(client, hdr):
    plan = plan_of(read(client, hdr), "carer", "gold")
    assert put_plan(client, hdr, plan, monthly_price_kobo=17000000).status_code == 422
    assert put_plan(client, hdr, plan, monthly_price_kobo=17000001).status_code == 200


def test_switching_a_plan_off_hides_it_from_patients_but_not_from_the_admin(client, hdr, db):
    plan = plan_of(read(client, hdr), "combo", "premium")
    assert put_plan(client, hdr, plan, enabled=False).status_code == 200
    patient = auth_headers(make_patient(db).user)
    tiers = [p["tier"] for f in client.get(f"{PKG}/catalogue", headers=patient).json()["families"] if f["family"] == "combo" for p in f["plans"]]
    assert tiers == ["basic", "gold"]
    assert plan_of(read(client, hdr), "combo", "premium")["enabled"] is False


def test_an_unknown_plan_is_a_404(client, hdr):
    plan = plan_of(read(client, hdr), "carer", "basic")
    r = client.put(f"{ADMIN}/plans/00000000-0000-0000-0000-000000000001", json=plan_body(plan), headers=hdr)
    assert r.status_code == 404 and detail(r)["code"] == "not_found"


# --- add-ons --------------------------------------------------------------------------------------------------------------------
def addon_body(addon, **over):
    body = {k: addon[k] for k in ("display_name", "description", "monthly_price_kobo", "families", "enabled", "sort_order", "version")}
    body.update({"reason": "Owner asked"}, **over)
    return body


def test_an_addon_edit_stores_the_families_in_one_order_and_audits(client, hdr, db):
    addon = next(a for a in read(client, hdr)["addons"] if a["code"] == "nurse_visit")
    r = client.put(f"{ADMIN}/addons/nurse_visit", json=addon_body(addon, monthly_price_kobo=3500000, families=["nurse", "carer"]), headers=hdr)
    assert r.status_code == 200, r.text
    assert r.json()["families"] == ["carer", "nurse"] and r.json()["monthly_price_kobo"] == 3500000 and r.json()["visit_kind"] == "nurse"
    [row] = audit_rows(db, "care_package.addon.update")
    assert row.entity_id == "nurse_visit" and row.before["families"] == ["carer"] and row.after["families"] == ["carer", "nurse"]


@pytest.mark.parametrize("over", [{"families": []}, {"families": ["carer", "carer"]}, {"families": ["vip"]}, {"monthly_price_kobo": 0},
                                  {"monthly_price_kobo": 500_000_001}, {"monthly_price_kobo": 1.5}, {"visit_kind": "doctor"}])
def test_an_addon_edit_with_a_bad_body_is_refused(client, hdr, over):
    addon = next(a for a in read(client, hdr)["addons"] if a["code"] == "doctor_visit")
    r = client.put(f"{ADMIN}/addons/doctor_visit", json=addon_body(addon, **over), headers=hdr)
    assert r.status_code == 422


def test_an_addon_edit_checks_the_version_and_the_code(client, hdr):
    addon = next(a for a in read(client, hdr)["addons"] if a["code"] == "doctor_visit")
    assert client.put(f"{ADMIN}/addons/doctor_visit", json=addon_body(addon, monthly_price_kobo=5100000), headers=hdr).status_code == 200
    r = client.put(f"{ADMIN}/addons/doctor_visit", json=addon_body(addon, monthly_price_kobo=5200000), headers=hdr)
    assert r.status_code == 409 and detail(r)["code"] == STALE
    assert client.put(f"{ADMIN}/addons/ghost", json=addon_body(addon), headers=hdr).status_code == 404


def test_a_disabled_addon_is_not_offered_and_the_price_change_reaches_the_quote(client, hdr, db):
    addon = next(a for a in read(client, hdr)["addons"] if a["code"] == "doctor_visit")
    assert client.put(f"{ADMIN}/addons/doctor_visit", json=addon_body(addon, monthly_price_kobo=6000000), headers=hdr).status_code == 200
    patient = auth_headers(make_patient(db).user)
    q = client.post(f"{PKG}/quote", json={"task_codes": ["laundry"], "condition_codes": [], "term_months": 1, "tier": "basic",
                                          "addon_codes": ["doctor_visit"]}, headers=patient)
    assert q.json()["selected"]["price"]["monthly_addons_kobo"] == 6000000


# --- discounts ------------------------------------------------------------------------------------------------------------------
def put_discounts(client, hdr, version, tiers, reason="Owner asked"):
    return client.put(f"{ADMIN}/discounts", json={"tiers": tiers, "version": version, "reason": reason}, headers=hdr)


def test_the_discount_ladder_is_replaced_whole_and_the_quote_follows(client, hdr, db):
    d = read(client, hdr)["discounts"]
    tiers = [{"min_months": 2, "discount_kobo": 200000}, {"min_months": 6, "discount_kobo": 1200000}, {"min_months": 12, "discount_kobo": 2500000}]
    r = put_discounts(client, hdr, d["version"], tiers)
    assert r.status_code == 200, r.text
    assert r.json()["tiers"] == tiers and r.json()["version"] != d["version"] and r.json()["updated_by_name"] == "Test Admin"
    patient = auth_headers(make_patient(db).user)
    quote = lambda term: client.post(f"{PKG}/quote", json={"task_codes": ["laundry"], "condition_codes": [], "term_months": term,  # noqa: E731
                                                          "tier": "basic", "addon_codes": []}, headers=patient).json()["selected"]["price"]["discount_kobo"]
    assert (quote(1), quote(2), quote(5), quote(6), quote(11), quote(12)) == (0, 200000, 200000, 1200000, 1200000, 2500000)
    [row] = audit_rows(db, "care_package.discounts.update")
    assert row.entity_id == "ladder" and row.before["tiers"][0]["min_months"] == 3 and row.after["tiers"] == tiers


def test_an_empty_ladder_means_no_discount(client, hdr, db):
    d = read(client, hdr)["discounts"]
    assert put_discounts(client, hdr, d["version"], []).json()["tiers"] == []
    patient = auth_headers(make_patient(db).user)
    q = client.post(f"{PKG}/quote", json={"task_codes": ["laundry"], "condition_codes": [], "term_months": 12, "tier": "basic", "addon_codes": []},
                    headers=patient)
    assert q.json()["selected"]["price"]["discount_kobo"] == 0


def test_the_discount_ladder_is_idempotent_and_checks_the_version(client, hdr, db):
    d = read(client, hdr)["discounts"]
    same = [{"min_months": t["min_months"], "discount_kobo": t["discount_kobo"]} for t in d["tiers"]]
    assert put_discounts(client, hdr, "0" * 16, same).status_code == 200  # already the current state: nothing to do, whatever the version
    assert audit_rows(db, "care_package.discounts.update") == []
    changed = [{"min_months": 3, "discount_kobo": 600000}] + same[1:]
    assert put_discounts(client, hdr, "0" * 16, changed).status_code == 409
    assert put_discounts(client, hdr, d["version"], changed).status_code == 200
    assert put_discounts(client, hdr, d["version"], changed).status_code == 200  # a retry
    assert len(audit_rows(db, "care_package.discounts.update")) == 1


@pytest.mark.parametrize("tiers, code", [
    ([{"min_months": 3, "discount_kobo": 1}, {"min_months": 3, "discount_kobo": 2}], "duplicate_discount_months"),
    ([{"min_months": 13, "discount_kobo": 1}], "discount_beyond_term"),
    ([{"min_months": 3, "discount_kobo": 900000}, {"min_months": 6, "discount_kobo": 800000}], "discount_order"),
])
def test_a_bad_ladder_is_refused_with_a_code(client, hdr, db, tiers, code):
    d = read(client, hdr)["discounts"]
    r = put_discounts(client, hdr, d["version"], tiers)
    assert r.status_code == 422 and detail(r)["code"] == code
    assert audit_rows(db, "care_package.discounts.update") == []
    assert len(read(client, hdr)["discounts"]["tiers"]) == 3


@pytest.mark.parametrize("tiers", [[{"min_months": 0, "discount_kobo": 1}], [{"min_months": 3, "discount_kobo": -1}],
                                   [{"min_months": 3, "discount_kobo": 1.5}], [{"min_months": 3.5, "discount_kobo": 1}],
                                   [{"min_months": 3, "discount_kobo": 500_000_001}], [{"min_months": m, "discount_kobo": 0} for m in range(1, 14)]])
def test_a_malformed_ladder_is_a_422(client, hdr, tiers):
    assert put_discounts(client, hdr, read(client, hdr)["discounts"]["version"], tiers).status_code == 422


# --- tasks and conditions -----------------------------------------------------------------------------------------------------
def test_a_task_edit_renames_it_for_patients_and_the_reason_is_optional(client, hdr, db):
    task = next(t for t in read(client, hdr)["tasks"] if t["code"] == "laundry")
    r = client.put(f"{ADMIN}/tasks/laundry", json={"label": "Washing clothes", "enabled": True, "sort_order": task["sort_order"],
                                                   "version": task["version"]}, headers=hdr)
    assert r.status_code == 200, r.text
    assert r.json()["label"] == "Washing clothes" and r.json()["category"] == "carer"
    patient = auth_headers(make_patient(db).user)
    labels = {t["code"]: t["label"] for t in client.get(f"{PKG}/catalogue", headers=patient).json()["tasks"]["carer"]}
    assert labels["laundry"] == "Washing clothes"
    [row] = audit_rows(db, "care_package.task.update")
    assert row.reason is None and row.before["label"] != "Washing clothes" and row.after["label"] == "Washing clothes"


def test_a_switched_off_task_is_hidden_from_patients_and_unknown_to_a_quote(client, hdr, db):
    task = next(t for t in read(client, hdr)["tasks"] if t["code"] == "laundry")
    r = client.put(f"{ADMIN}/tasks/laundry", json={"label": task["label"], "enabled": False, "sort_order": task["sort_order"],
                                                   "version": task["version"], "reason": "Not offered"}, headers=hdr)
    assert r.status_code == 200 and r.json()["enabled"] is False
    patient = auth_headers(make_patient(db).user)
    assert "laundry" not in [t["code"] for t in client.get(f"{PKG}/catalogue", headers=patient).json()["tasks"]["carer"]]
    q = client.post(f"{PKG}/quote", json={"task_codes": ["laundry"], "condition_codes": [], "term_months": 1, "tier": "basic", "addon_codes": []},
                    headers=patient)
    assert q.status_code == 422 and q.json()["detail"]["code"] == "unknown_task"


def test_the_last_enabled_task_of_a_category_cannot_be_switched_off(client, hdr, db):
    carer = [t for t in read(client, hdr)["tasks"] if t["category"] == "carer"]
    for task in carer[:-1]:
        r = client.put(f"{ADMIN}/tasks/{task['code']}", json={"label": task["label"], "enabled": False, "sort_order": task["sort_order"],
                                                              "version": task["version"]}, headers=hdr)
        assert r.status_code == 200, r.text
    last = carer[-1]
    r = client.put(f"{ADMIN}/tasks/{last['code']}", json={"label": last["label"], "enabled": False, "sort_order": last["sort_order"],
                                                          "version": last["version"]}, headers=hdr)
    assert r.status_code == 422 and detail(r)["code"] == "last_enabled_task" and "carer" in detail(r)["message"]
    nurse = next(t for t in read(client, hdr)["tasks"] if t["category"] == "nurse")  # the other category is unaffected
    assert client.put(f"{ADMIN}/tasks/{nurse['code']}", json={"label": nurse["label"], "enabled": False, "sort_order": nurse["sort_order"],
                                                             "version": nurse["version"]}, headers=hdr).status_code == 200


@pytest.mark.parametrize("over", [{"label": ""}, {"label": "x" * 121}, {"enabled": 1}, {"sort_order": 1001}])
def test_a_bad_task_edit_is_a_422(client, hdr, over):
    task = next(t for t in read(client, hdr)["tasks"] if t["code"] == "laundry")
    body = {"label": task["label"], "enabled": True, "sort_order": task["sort_order"], "version": task["version"], **over}
    assert client.put(f"{ADMIN}/tasks/laundry", json=body, headers=hdr).status_code == 422


def test_a_task_edit_checks_version_and_code(client, hdr):
    task = next(t for t in read(client, hdr)["tasks"] if t["code"] == "laundry")
    body = {"label": "One", "enabled": True, "sort_order": task["sort_order"], "version": task["version"]}
    assert client.put(f"{ADMIN}/tasks/laundry", json=body, headers=hdr).status_code == 200
    r = client.put(f"{ADMIN}/tasks/laundry", json={**body, "label": "Two"}, headers=hdr)
    assert r.status_code == 409 and detail(r)["code"] == STALE
    assert client.put(f"{ADMIN}/tasks/ghost", json=body, headers=hdr).status_code == 404


def test_a_condition_edit_can_change_whether_it_routes_to_the_combo(client, hdr, db):
    trigger = db.query(CarePackageCondition).filter(CarePackageCondition.triggers_combo.is_(True)).first().code
    nurse_task = db.query(CarePackageTask).filter(CarePackageTask.category == "nurse").first().code
    patient = auth_headers(make_patient(db).user)
    quote = lambda: client.post(f"{PKG}/quote", json={"task_codes": ["laundry", nurse_task], "condition_codes": [trigger],  # noqa: E731
                                                     "term_months": 1, "tier": "basic", "addon_codes": []}, headers=patient).json()["family"]
    assert quote() == "combo"
    cond = next(c for c in read(client, hdr)["conditions"] if c["code"] == trigger)
    r = client.put(f"{ADMIN}/conditions/{trigger}", json={"label": cond["label"], "triggers_combo": False, "enabled": True,
                                                         "sort_order": cond["sort_order"], "version": cond["version"], "reason": "Clinical advice"},
                   headers=hdr)
    assert r.status_code == 200 and r.json()["triggers_combo"] is False
    assert quote() == "nurse"
    [row] = audit_rows(db, "care_package.condition.update")
    assert row.before["triggers_combo"] is True and row.after["triggers_combo"] is False and row.reason == "Clinical advice"


def test_a_condition_edit_checks_version_and_code(client, hdr):
    cond = read(client, hdr)["conditions"][0]
    body = {"label": "Renamed", "triggers_combo": cond["triggers_combo"], "enabled": True, "sort_order": cond["sort_order"], "version": cond["version"]}
    assert client.put(f"{ADMIN}/conditions/{cond['code']}", json=body, headers=hdr).status_code == 200
    assert client.put(f"{ADMIN}/conditions/{cond['code']}", json={**body, "label": "Again"}, headers=hdr).status_code == 409
    assert client.put(f"{ADMIN}/conditions/ghost", json=body, headers=hdr).status_code == 404


# --- pay weights ----------------------------------------------------------------------------------------------------------------
def put_weights(client, hdr, version, weights, reason="Owner asked"):
    return client.put(f"{ADMIN}/pay-weights", json={"weights": weights, "version": version, "reason": reason}, headers=hdr)


ONES = {"carer": "1", "nurse": "1", "nutritionist": "1", "physiotherapist": "1", "doctor": "1"}


def test_the_weights_are_replaced_together_audited_and_change_the_shown_shares(client, hdr, db):
    pay = read(client, hdr)["pay"]
    r = put_weights(client, hdr, pay["version"], {**ONES, "nurse": "1.5", "doctor": 2})  # a JSON number is accepted too
    assert r.status_code == 200, r.text
    out = r.json()
    assert {w["kind"]: w["weight"] for w in out["weights"]} == {"carer": "1.000", "nurse": "1.500", "nutritionist": "1.000",
                                                               "physiotherapist": "1.000", "doctor": "2.000"}
    nurses_basic = next(s for s in out["plan_shares"] if s["display_name"] == "Nurses Basic")  # pool 21,600,000 over weights 1.5 + 1.5
    assert nurses_basic["shares"] == [{"kind": "nurse", "label": "Nurse", "count": 2, "each_kobo": 10800000}]
    db.expire_all()
    assert {r.kind: str(r.weight) for r in db.query(CarePackagePayWeight)}["nurse"] == "1.500"
    [row] = audit_rows(db, "care_package.pay_weights.update")
    assert row.entity_id == "all" and row.before["weights"]["nurse"] == "1.000" and row.after["weights"]["nurse"] == "1.500"
    assert row.reason == "Owner asked"


def test_the_preview_shows_proposed_shares_and_writes_nothing(client, hdr, db):
    r = client.post(f"{ADMIN}/pay-weights/preview", json={"weights": {**ONES, "carer": "2"}}, headers=hdr)
    assert r.status_code == 200, r.text
    basic = next(s for s in r.json()["plan_shares"] if s["display_name"] == "Carers Basic")
    assert basic["shares"][0]["each_kobo"] == 6800000  # two carers only: still the whole pool between them
    gold = [s for s in r.json()["plan_shares"] if s["display_name"] == "Carers Gold"]
    assert all(s["shares"][0]["kind"] == "carer" and s["shares"][0]["each_kobo"] == 17600000 * 2 // 5 for s in gold)  # 2 + 2 + 1 weights
    assert {w["weight"] for w in read(client, hdr)["pay"]["weights"]} == {"1.000"}
    assert audit_rows(db, "care_package.pay_weights.update") == []


def test_the_weights_are_idempotent_and_check_the_version(client, hdr, db):
    pay = read(client, hdr)["pay"]
    assert put_weights(client, hdr, "f" * 16, ONES).status_code == 200  # the current state: a no-op
    assert audit_rows(db, "care_package.pay_weights.update") == []
    assert put_weights(client, hdr, "f" * 16, {**ONES, "carer": "2"}).status_code == 409
    assert put_weights(client, hdr, pay["version"], {**ONES, "carer": "2"}).status_code == 200
    assert put_weights(client, hdr, pay["version"], {**ONES, "carer": "2"}).status_code == 200  # a retry
    r = put_weights(client, hdr, pay["version"], {**ONES, "carer": "3"})
    assert r.status_code == 409 and detail(r)["code"] == STALE
    assert len(audit_rows(db, "care_package.pay_weights.update")) == 1


@pytest.mark.parametrize("weights, code", [
    ({k: v for k, v in ONES.items() if k != "doctor"}, "weights_incomplete"),
    ({**{k: v for k, v in ONES.items() if k != "doctor"}, "dentist": "1"}, "weights_incomplete"),
])
def test_an_incomplete_set_of_weights_is_refused_with_a_code(client, hdr, weights, code):
    r = put_weights(client, hdr, read(client, hdr)["pay"]["version"], weights)
    assert r.status_code == 422 and detail(r)["code"] == code
    assert client.post(f"{ADMIN}/pay-weights/preview", json={"weights": weights}, headers=hdr).status_code == 422


@pytest.mark.parametrize("bad", ["0", "-1", "100.001", "1.2345", "abc", "NaN", "Infinity", None, True])
def test_a_bad_weight_is_a_422_and_changes_nothing(client, hdr, bad):
    r = put_weights(client, hdr, read(client, hdr)["pay"]["version"], {**ONES, "carer": bad})
    assert r.status_code == 422, (bad, r.text)
    assert {w["weight"] for w in read(client, hdr)["pay"]["weights"]} == {"1.000"}


@pytest.mark.parametrize("bad", ["0", "-1", "100.001", "1.2345", "abc", "NaN", "Infinity", None, True])
def test_the_preview_refuses_the_same_weights_a_save_refuses(client, hdr, bad):
    r = client.post(f"{ADMIN}/pay-weights/preview", json={"weights": {**ONES, "carer": bad}}, headers=hdr)
    assert r.status_code == 422, (bad, r.text)


def test_the_preview_refuses_a_flood_of_unknown_kinds(client, hdr):
    r = client.post(f"{ADMIN}/pay-weights/preview", json={"weights": {f"kind{i}": "1" for i in range(500)}}, headers=hdr)
    assert r.status_code == 422


def test_a_weight_edit_without_a_reason_is_refused(client, hdr):
    r = put_weights(client, hdr, read(client, hdr)["pay"]["version"], {**ONES, "carer": "2"}, reason="")
    assert r.status_code == 422


# --- who may ----------------------------------------------------------------------------------------------------------------------
def test_a_reader_can_read_and_preview_but_not_edit(client, db):
    reader = auth_headers(make_admin(db, ["operations"], password=None))
    cat = read(client, reader)
    plan = plan_of(cat, "carer", "basic")
    assert put_plan(client, reader, plan, monthly_price_kobo=18000000).status_code == 403
    assert client.post(f"{ADMIN}/pay-weights/preview", json={"weights": ONES}, headers=reader).status_code == 200
    assert put_weights(client, reader, cat["pay"]["version"], ONES).status_code == 403
    assert client.get(f"{ADMIN}/catalogue", headers=auth_headers(make_admin(db, [], password=None))).status_code == 403  # no role
    analyst = auth_headers(make_admin(db, ["read_only_analyst"], password=None))  # ADM2-03 (owner 2026-12-03) supersedes ADM-11 here
    assert client.get(f"{ADMIN}/catalogue", headers=analyst).status_code == 403  # the catalogue and pay weights: pricing.read only
    assert put_plan(client, analyst, plan, monthly_price_kobo=18000000).status_code == 403


def test_an_app_user_token_is_not_an_admin(client, db):
    patient = auth_headers(make_patient(db).user)
    assert client.get(f"{ADMIN}/catalogue", headers=patient).status_code in (401, 403)
    assert client.get(f"{ADMIN}/catalogue").status_code == 401


def test_the_edit_leaves_every_other_row_alone(client, hdr, db):
    plan = plan_of(read(client, hdr), "nurse", "premium")
    assert put_plan(client, hdr, plan, monthly_price_kobo=38000000).status_code == 200
    db.expire_all()
    assert db.query(func.count(CarePackagePlan.id)).filter(CarePackagePlan.updated_by.isnot(None)).scalar() == 1
    assert db.query(func.count(CarePackageAddon.id)).filter(CarePackageAddon.updated_by.isnot(None)).scalar() == 0


# --- a row already loaded in the session must not hide a newer committed one (Opus review finding) -----------------------------
def test_the_version_check_judges_the_locked_row_not_a_copy_loaded_earlier(client, hdr, db, admin):
    from app.db.session import SessionLocal
    from app.schemas.care_package_admin import PlanWrite, TaskWrite
    from app.services import care_package_catalogue_admin as svc

    cat = read(client, hdr)
    plan = plan_of(cat, "carer", "basic")
    body = PlanWrite(**plan_body(plan, monthly_price_kobo=19000000))
    db.get(CarePackagePlan, plan["id"])  # the first, unlocked read: the session now holds the old price
    assert put_plan(client, hdr, plan, monthly_price_kobo=18000000).status_code == 200  # another admin commits first
    db.rollback()  # (the caller's own session still has the old object in its identity map)
    db.get(CarePackagePlan, plan["id"])
    other = SessionLocal()
    try:
        row = other.get(CarePackagePlan, plan["id"])
        row.monthly_price_kobo = 18500000  # a second commit the caller's session has not seen
        other.commit()
    finally:
        other.close()
    with pytest.raises(svc.CatalogueError) as err:
        svc.update_plan(db, admin, uuid.UUID(plan["id"]), body)
    assert err.value.status_code == 409
    db.expire_all()
    assert db.get(CarePackagePlan, plan["id"]).monthly_price_kobo == 18500000

    task = next(t for t in cat["tasks"] if t["code"] == "laundry")
    tbody = TaskWrite(label="Mine", enabled=True, sort_order=task["sort_order"], version=task["version"])
    db.query(CarePackageTask).filter_by(code="laundry").first()  # the unlocked read: the session holds the task
    other = SessionLocal()
    try:
        other.query(CarePackageTask).filter_by(code="laundry").update({"label": "Theirs"})
        other.commit()
    finally:
        other.close()
    with pytest.raises(svc.CatalogueError) as err:
        svc.update_task(db, admin, "laundry", tbody)
    assert err.value.status_code == 409
