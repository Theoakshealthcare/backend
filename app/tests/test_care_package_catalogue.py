"""Care packages slice 1: the migration's seed (the PDF), the catalogue and quote endpoints, and the migration's own round trip."""

from datetime import date

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from pydantic import ValidationError
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings, settings
from app.db.models.care_package import (
    CarePackageAddon, CarePackageCondition, CarePackagePlan, CarePackageTask, CarePackageTermDiscount)
from app.services import care_packages, visit_days
from app.tests.factories import auth_headers, make_patient
from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

API = "/api/v1/packages"
THIS, PREVIOUS = "0038_care_package_catalogue", "0037_fallguard_consent"
NAIRA = 100
TRIGGER_CODES = {"stroke", "dementia", "alzheimers", "multiple_sclerosis", "urinary_incontinence", "fecal_incontinence",
                 "cancer", "fracture", "sickle_cell_crisis", "cataract", "glaucoma", "copd"}

PRICES_NAIRA = {("carer", "basic"): 170_000, ("carer", "gold"): 220_000, ("carer", "premium"): 270_000,
                ("nurse", "basic"): 270_000, ("nurse", "gold"): 290_000, ("nurse", "premium"): 376_000,
                ("combo", "basic"): 395_000, ("combo", "gold"): 430_000, ("combo", "premium"): 485_000}


def _tasks(db, category):
    return [t.code for t in db.query(CarePackageTask).filter(CarePackageTask.category == category)
            .order_by(CarePackageTask.sort_order)]


def _headers(db):
    return auth_headers(make_patient(db).user)


# --- the migration ----------------------------------------------------------------------------------------------------------
def test_the_migration_follows_0037_and_the_history_has_one_head():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert scripts.get_revision(THIS).down_revision == PREVIOUS and len(scripts.get_heads()) == 1


def test_upgrade_creates_and_seeds_the_five_tables_and_downgrade_drops_them(scratch):  # noqa: F811
    tables = {"care_package_plans", "care_package_addons", "care_package_term_discounts", "care_package_tasks",
              "care_package_conditions"}
    _run(scratch, command.upgrade, PREVIOUS)
    assert not tables & set(inspect(scratch).get_table_names())
    _run(scratch, command.upgrade, THIS)
    assert tables <= set(inspect(scratch).get_table_names())
    with scratch.begin() as conn:
        counts = {t: conn.execute(text(f"SELECT count(*) FROM {t}")).scalar() for t in tables}
    assert counts == {"care_package_plans": 9, "care_package_addons": 2, "care_package_term_discounts": 3,
                      "care_package_tasks": 24, "care_package_conditions": 33}
    _run(scratch, command.downgrade, PREVIOUS)
    assert not tables & set(inspect(scratch).get_table_names())
    _run(scratch, command.upgrade, THIS)


# --- the seed is the PDF ---------------------------------------------------------------------------------------------------------
def test_the_nine_plan_prices_are_the_pdfs_in_kobo(db):
    got = {(p.family, p.tier): p.monthly_price_kobo for p in db.query(CarePackagePlan)}
    assert got == {k: v * NAIRA for k, v in PRICES_NAIRA.items()}


def test_the_provider_slots_follow_the_pdf(db):
    slots = {(p.family, p.tier): p.provider_slots for p in db.query(CarePackagePlan)}
    for tier in ("basic", "gold", "premium"):
        assert slots[("carer", tier)] == [{"kind": "carer", "count": 2}]
        assert slots[("nurse", tier)] == [{"kind": "nurse", "count": 2}]
        assert slots[("combo", tier)] == [{"kind": "nurse", "count": 2}, {"kind": "carer", "count": 2}]


def test_the_monthly_visits_follow_the_pdf(db):
    visits = {(p.family, p.tier): p.monthly_visits for p in db.query(CarePackagePlan)}
    assert visits[("carer", "basic")] == visits[("nurse", "basic")] == visits[("combo", "basic")] == []
    assert visits[("carer", "gold")] == [{"kinds": ["nutritionist", "physiotherapist"], "count": 1}]
    assert visits[("carer", "premium")] == [{"kinds": ["nutritionist"], "count": 1}, {"kinds": ["physiotherapist"], "count": 1}]
    assert visits[("nurse", "gold")] == [{"kinds": ["nutritionist", "physiotherapist"], "count": 1}]
    assert visits[("nurse", "premium")] == [{"kinds": ["nutritionist"], "count": 1}, {"kinds": ["physiotherapist"], "count": 1}]
    assert visits[("combo", "gold")] == [{"kinds": ["nutritionist"], "count": 1}]
    assert visits[("combo", "premium")] == [{"kinds": ["nutritionist"], "count": 2}, {"kinds": ["physiotherapist"], "count": 2}]


def test_the_add_ons_and_discounts_are_the_owners(db):
    addons = {a.code: (a.monthly_price_kobo, a.visit_kind, a.families) for a in db.query(CarePackageAddon)}
    assert addons == {"doctor_visit": (5_000_000, "doctor", ["carer", "nurse", "combo"]),
                      "nurse_visit": (3_000_000, "nurse", ["carer"])}
    assert {d.min_months: d.discount_kobo for d in db.query(CarePackageTermDiscount)} == {
        3: 500_000, 6: 1_000_000, 9: 1_500_000}


def test_the_task_lists_are_twelve_and_twelve_in_the_pdfs_order(db):
    carers, nurses = _tasks(db, "carer"), _tasks(db, "nurse")
    assert len(carers) == len(nurses) == 12
    assert carers[0] == "bathing_grooming" and carers[9] == "medication_reminder" and carers[11] == "accompany_patient"
    assert nurses[0] == "injections_iv" and nurses[2] == "vital_signs" and nurses[11] == "health_education"
    labels = {t.code: t.label for t in db.query(CarePackageTask)}
    assert labels["medication_reminder"] == "Medication reminder"


def test_the_conditions_are_33_unique_and_exactly_twelve_trigger_the_combo(db):
    rows = db.query(CarePackageCondition).all()
    assert len(rows) == 33 and len({r.label for r in rows}) == 33
    assert {r.code for r in rows if r.triggers_combo} == TRIGGER_CODES
    labels = {r.label for r in rows}
    assert "Alzheimer's disease" in labels and "Conjunctivitis" in labels  # the PDF's typos are normalised


def test_the_database_refuses_bad_rows(db):
    base = dict(family="carer", tier="basic", display_name="x", monthly_price_kobo=1, provider_slots=[], monthly_visits=[])
    for override in ({"family": "vip"}, {"tier": "platinum"}, {"monthly_price_kobo": 0}, {"provider_slots": {"a": 1}},
                     {"family": "carer", "tier": "gold", "monthly_visits": "x"}, {"family": "carer", "tier": "basic"}):
        with pytest.raises((IntegrityError, DBAPIError)):
            db.add(CarePackagePlan(**{**base, **override}))
            db.commit()
        db.rollback()
    for model, kwargs in ((CarePackageTermDiscount, dict(min_months=0, discount_kobo=1)),
                          (CarePackageTermDiscount, dict(min_months=3, discount_kobo=1)),
                          (CarePackageTask, dict(code="z", category="doctor", label="z"))):
        with pytest.raises((IntegrityError, DBAPIError)):
            db.add(model(**kwargs))
            db.commit()
        db.rollback()


# --- GET /packages/catalogue ----------------------------------------------------------------------------------------------------
def test_the_catalogue_needs_a_login(client):
    assert client.get(f"{API}/catalogue").status_code == 401
    assert client.post(f"{API}/quote", json={"task_codes": ["laundry"]}).status_code == 401


def test_the_catalogue_lists_three_families_nine_plans_in_order(db, client):
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    assert [f["family"] for f in body["families"]] == ["carer", "nurse", "combo"]
    assert [[p["tier"] for p in f["plans"]] for f in body["families"]] == [["basic", "gold", "premium"]] * 3
    prices = {(f["family"], p["tier"]): p["monthly_price_kobo"] for f in body["families"] for p in f["plans"]}
    assert prices == {k: v * NAIRA for k, v in PRICES_NAIRA.items()}


def test_the_plan_summaries_read_like_the_pdf(db, client):
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    summary = {(f["family"], p["tier"]): p["summary"] for f in body["families"] for p in f["plans"]}
    assert summary[("carer", "basic")] == "2 carers"
    assert summary[("carer", "gold")] == "2 carers + 1 nutritionist/dietitian or physiotherapist visit a month"
    assert summary[("carer", "premium")] == "2 carers + 1 nutritionist/dietitian visit + 1 physiotherapist visit a month"
    assert summary[("combo", "basic")] == "2 nurses + 2 carers"
    assert summary[("combo", "premium")] == "2 nurses + 2 carers + 2 nutritionist/dietitian visits + 2 physiotherapist visits a month"


def test_the_catalogue_flags_the_either_or_visits(db, client):
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    gold = next(p for f in body["families"] if f["family"] == "carer" for p in f["plans"] if p["tier"] == "gold")
    premium = next(p for f in body["families"] if f["family"] == "carer" for p in f["plans"] if p["tier"] == "premium")
    assert gold["monthly_visits"] == [{"kinds": ["nutritionist", "physiotherapist"], "count": 1, "choose_one": True}]
    assert [v["choose_one"] for v in premium["monthly_visits"]] == [False, False]


def test_the_catalogue_carries_tasks_conditions_addons_discounts_and_the_vip_contact(db, client):
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    assert len(body["tasks"]["carer"]) == len(body["tasks"]["nurse"]) == 12 and len(body["conditions"]) == 33
    assert set(body["tasks"]["carer"][0]) == {"code", "label"}
    assert [a["code"] for a in body["addons"]] == ["doctor_visit", "nurse_visit"]
    assert body["term_discounts"] == [{"min_months": 3, "discount_kobo": 500_000}, {"min_months": 6, "discount_kobo": 1_000_000},
                                      {"min_months": 9, "discount_kobo": 1_500_000}]
    assert body["max_term_months"] == 12
    assert body["visit_kinds"] == [{"kind": "nutritionist", "label": "Nutritionist / Dietitian"},
                                   {"kind": "physiotherapist", "label": "Physiotherapist"}, {"kind": "doctor", "label": "Doctor"},
                                   {"kind": "nurse", "label": "Nurse"}]
    assert body["vip"] == {"display_name": "Custom VIP subscription", "whatsapp_number": "+353830266153",
                           "whatsapp_url": "https://wa.me/353830266153"}


def test_the_catalogue_never_tells_the_app_which_conditions_trigger_the_combo(db, client):
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    assert all(set(c) == {"code", "label"} for c in body["conditions"])
    assert {c["code"]: c["label"] for c in body["conditions"]}["urtis"] == "Upper respiratory tract infections"  # SP-18, 0053


def test_the_vip_number_comes_from_config(db, client, monkeypatch):
    monkeypatch.setattr(settings, "CARE_PACKAGE_VIP_WHATSAPP", "+234 800 000 0000")
    vip = client.get(f"{API}/catalogue", headers=_headers(db)).json()["vip"]
    assert vip["whatsapp_number"] == "+234 800 000 0000" and vip["whatsapp_url"] == "https://wa.me/2348000000000"


def test_a_disabled_plan_task_condition_or_addon_is_not_offered(db, client):
    db.query(CarePackagePlan).filter_by(family="combo").update({"enabled": False})
    db.query(CarePackageTask).filter_by(code="laundry").update({"enabled": False})
    db.query(CarePackageCondition).filter_by(code="fever").update({"enabled": False})
    db.query(CarePackageAddon).filter_by(code="nurse_visit").update({"enabled": False})
    db.commit()
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    assert [f["family"] for f in body["families"]] == ["carer", "nurse"]
    assert "laundry" not in [t["code"] for t in body["tasks"]["carer"]] and "fever" not in [c["code"] for c in body["conditions"]]
    assert [a["code"] for a in body["addons"]] == ["doctor_visit"]


# --- POST /packages/quote ----------------------------------------------------------------------------------------------------------
def quote(client, db, **body):
    return client.post(f"{API}/quote", json=body, headers=_headers(db))


def test_carer_tasks_quote_the_carer_family_with_all_three_tiers_for_one_month(db, client):
    r = quote(client, db, task_codes=["laundry", "toileting"])
    assert r.status_code == 200
    body = r.json()
    assert (body["family"], body["selection_rule"], body["term_months"]) == ("carer", "carer_only", 1)
    assert [o["plan"]["tier"] for o in body["options"]] == ["basic", "gold", "premium"]
    assert [o["price"]["total_kobo"] for o in body["options"]] == [17_000_000, 22_000_000, 27_000_000]
    assert body["selected"] is None and body["choices_required"] == [] and body["final_price_at_checkout"] is False
    assert body["carer_task_codes"] == ["laundry", "toileting"] and body["nurse_task_codes"] == []


def test_nurse_tasks_quote_the_nurse_family(db, client):
    body = quote(client, db, task_codes=["wound_dressing"], tier="premium", term_months=12).json()
    assert body["family"] == "nurse" and body["selected"]["price"]["total_kobo"] == 449_700_000
    assert body["selected"]["price"]["discount_kobo"] == 1_500_000


def test_both_with_a_special_condition_is_the_combo_priced_at_checkout(db, client):
    body = quote(client, db, task_codes=["laundry", "wound_dressing"], condition_codes=["stroke", "diabetes"],
                 tier="gold", term_months=3).json()
    assert body["family"] == "combo" and body["final_price_at_checkout"] is True
    assert body["trigger_conditions"] == ["stroke"]
    assert body["selected"]["price"]["total_kobo"] == 43_000_000 * 3 - 500_000
    assert body["choices_required"] == []  # Combo Gold is one nutritionist/dietitian visit: nothing to choose


def test_both_without_a_condition_is_the_nurse_family_and_says_why(db, client):
    body = quote(client, db, task_codes=["laundry", "wound_dressing"]).json()
    assert (body["family"], body["selection_rule"]) == ("nurse", "both_no_condition_nurse")
    assert "Nurses package" in body["selection_message"]


def test_the_mixed_rule_follows_config(db, client, monkeypatch):
    monkeypatch.setattr(settings, "CARE_PACKAGE_MIXED_NO_CONDITION_FAMILY", "combo")
    assert quote(client, db, task_codes=["laundry", "wound_dressing"]).json()["family"] == "combo"


def test_add_ons_are_priced_monthly_and_listed(db, client):
    body = quote(client, db, task_codes=["laundry"], addon_codes=["doctor_visit", "nurse_visit"], term_months=6,
                 tier="premium").json()
    assert [a["code"] for a in body["addons"]] == ["doctor_visit", "nurse_visit"]
    price = body["selected"]["price"]
    assert price["monthly_addons_kobo"] == 8_000_000 and price["subtotal_kobo"] == (27_000_000 + 8_000_000) * 6
    assert price["discount_kobo"] == 1_000_000 and price["total_kobo"] == 35_000_000 * 6 - 1_000_000


def test_choices_required_lists_only_the_either_or_visits_of_the_selected_tier(db, client):
    assert quote(client, db, task_codes=["laundry"], tier="basic").json()["choices_required"] == []
    assert quote(client, db, task_codes=["laundry"], tier="premium").json()["choices_required"] == []
    assert quote(client, db, task_codes=["laundry"], tier="gold").json()["choices_required"][0]["kinds"] == [
        "nutritionist", "physiotherapist"]


@pytest.mark.parametrize("term, discount", [(1, 0), (2, 0), (3, 500_000), (5, 500_000), (6, 1_000_000), (8, 1_000_000),
                                            (9, 1_500_000), (12, 1_500_000)])
def test_the_quote_applies_the_discount_boundaries(db, client, term, discount):
    price = quote(client, db, task_codes=["laundry"], tier="basic", term_months=term).json()["selected"]["price"]
    assert price["discount_kobo"] == discount and price["total_kobo"] == 17_000_000 * term - discount


@pytest.mark.parametrize("body, code", [
    ({"task_codes": ["laundry"], "condition_codes": ["gout"]}, "unknown_condition"),
    ({"task_codes": []}, "no_tasks_selected"),
    ({"task_codes": [], "condition_codes": ["stroke"]}, "no_tasks_selected"),
    ({"task_codes": ["wizardry"]}, "unknown_task"),
    ({"task_codes": ["stroke"]}, "unknown_task"),
    ({"task_codes": ["laundry"], "addon_codes": ["spa_day"]}, "unknown_addon"),
    ({"task_codes": ["wound_dressing"], "addon_codes": ["nurse_visit"]}, "addon_not_available"),
    ({"task_codes": ["laundry"], "tier": "platinum"}, "tier_unavailable"),
    ({"task_codes": ["laundry"], "term_months": 13}, "invalid_term"),
    ({"task_codes": ["laundry"], "term_months": 0}, "invalid_term"),
])
def test_quote_refusals_are_422_with_a_stable_code(db, client, body, code):
    r = quote(client, db, **body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code and r.json()["detail"]["message"]


def test_a_malformed_body_is_422(db, client):
    for body in ({}, {"task_codes": ["laundry"], "term_months": "6"},
                 {"task_codes": ["laundry"], "term_months": 1.5}, {"task_codes": ["laundry"], "extra": 1},
                 {"task_codes": "laundry"}):
        assert quote(client, db, **body).status_code == 422


def test_a_family_with_no_enabled_plan_is_unavailable(db, client):
    db.query(CarePackagePlan).filter_by(family="carer").update({"enabled": False})
    db.commit()
    r = quote(client, db, task_codes=["laundry"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "package_unavailable"


def test_a_disabled_tier_is_not_priced_or_selectable(db, client):
    db.query(CarePackagePlan).filter_by(family="carer", tier="gold").update({"enabled": False})
    db.commit()
    body = quote(client, db, task_codes=["laundry"]).json()
    assert [o["plan"]["tier"] for o in body["options"]] == ["basic", "premium"]
    assert quote(client, db, task_codes=["laundry"], tier="gold").json()["detail"]["code"] == "tier_unavailable"


def test_an_admin_price_edit_flows_into_the_quote(db, client):
    db.query(CarePackagePlan).filter_by(family="carer", tier="basic").update({"monthly_price_kobo": 18_000_000})
    db.query(CarePackageTermDiscount).filter_by(min_months=3).update({"discount_kobo": 600_000})
    db.commit()
    price = quote(client, db, task_codes=["laundry"], tier="basic", term_months=3).json()["selected"]["price"]
    assert price["total_kobo"] == 18_000_000 * 3 - 600_000


def test_the_quote_changes_nothing(db, client):
    before = db.execute(text("SELECT count(*) FROM bookings")).scalar()
    quote(client, db, task_codes=["laundry"], tier="basic", term_months=6)
    assert db.execute(text("SELECT count(*) FROM bookings")).scalar() == before


def test_no_dietitian_kind_exists_it_is_the_nutritionist_type(db):
    kinds = {k for p in db.query(CarePackagePlan) for v in p.monthly_visits for k in v["kinds"]}
    kinds |= {a.visit_kind for a in db.query(CarePackageAddon)}
    assert kinds == {"nutritionist", "physiotherapist", "doctor", "nurse"}
    with pytest.raises((IntegrityError, DBAPIError)):
        db.add(CarePackageAddon(code="x", display_name="x", visit_kind="dietitian", monthly_price_kobo=1, families=[]))
        db.commit()
    db.rollback()


# --- the provider schedule: the owner's default (weekdays, 4 hours, 30-day term), all of it configurable ---------------------------------
def test_each_provider_slot_carries_the_default_schedule_and_it_is_flagged_unconfirmed(db, client):
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    assert body["schedule_confirmed"] is False
    for family in body["families"]:
        for plan in family["plans"]:
            for provider in plan["providers"]:
                assert (provider["visit_minutes"], provider["visit_pattern"], provider["visit_days_per_month"]) == (240, "weekdays", 22)
    combo = next(f for f in body["families"] if f["family"] == "combo")["plans"][0]["providers"]
    assert [(p["kind"], p["count"]) for p in combo] == [("nurse", 2), ("carer", 2)]


def test_the_quote_carries_the_same_schedule_and_flag(db, client):
    body = quote(client, db, task_codes=["laundry"], tier="basic").json()
    assert body["schedule_confirmed"] is False
    assert body["selected"]["plan"]["providers"] == [
        {"kind": "carer", "count": 2, "visit_minutes": 240, "visit_pattern": "weekdays", "visit_days_per_month": 22}]


def test_carers_basic_pays_each_carer_about_773_naira_an_hour_on_the_default_schedule(db):
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    slot = plan.provider_slots[0]
    hours = care_packages.slot_visit_days(slot) * care_packages.slot_minutes(slot) // 60
    assert hours == 88
    per_carer_kobo = plan.monthly_price_kobo * 80 // 100 // slot["count"]
    assert per_carer_kobo // hours == 77272  # kobo an hour: N772.72, "about N773"


def test_the_pattern_setting_switches_to_every_day(db, client, monkeypatch):
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_PATTERN", "daily")
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    providers = [p for f in body["families"] for plan in f["plans"] for p in plan["providers"]]
    assert {(p["visit_minutes"], p["visit_pattern"], p["visit_days_per_month"]) for p in providers} == {(240, "daily", 30)}


def test_the_pattern_setting_refuses_anything_but_weekdays_or_daily(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x:x@127.0.0.1:1/x")
    monkeypatch.setenv("SECRET_KEY", "x")
    monkeypatch.setenv("CARE_PACKAGE_SLOT_PATTERN", "fortnightly")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)


def test_the_recipe_is_one_visit_a_weekday_that_the_visit_day_expander_reads(db):
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    spec = care_packages.slot_recurrence(plan.provider_slots[0], date(2026, 12, 7), "09:00", "UTC")  # a Monday
    assert (spec["pattern"], spec["weekdays"], spec["start_date"], spec["end_date"], spec["minutes_per_day"]) == (
        "weekdays", [0, 1, 2, 3, 4], "2026-12-07", "2027-01-05", 240)
    windows = visit_days.expand(spec)
    assert len(windows) == 22
    assert all(w.day_date.weekday() < 5 for w in windows)
    assert all((w.ends_at - w.starts_at).total_seconds() == 4 * 3600 for w in windows)


def test_a_start_on_a_saturday_still_gives_only_weekdays(db):
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    windows = visit_days.expand(care_packages.slot_recurrence(plan.provider_slots[0], date(2026, 12, 5), "09:00", "UTC"))
    assert len(windows) == 20 and all(w.day_date.weekday() < 5 for w in windows)  # a real start can give fewer than the advertised 22


def test_the_daily_pattern_is_every_day_of_the_term(db, monkeypatch):
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_PATTERN", "daily")
    plan = db.query(CarePackagePlan).filter_by(family="carer", tier="basic").one()
    spec = care_packages.slot_recurrence(plan.provider_slots[0], date(2026, 12, 7), "09:00", "UTC")
    assert "weekdays" not in spec and len(visit_days.expand(spec)) == 30


def test_the_schedule_follows_config_and_a_plan_may_override_one_kind(db, client, monkeypatch):
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_VISIT_MINUTES", 360)
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_VISIT_DAYS", 28)
    monkeypatch.setattr(settings, "CARE_PACKAGE_SLOT_SCHEDULE_CONFIRMED", True)
    plan = db.query(CarePackagePlan).filter_by(family="combo", tier="basic").one()
    plan.provider_slots = [{"kind": "nurse", "count": 2, "visit_minutes": 120, "visit_days": 14}, {"kind": "carer", "count": 2}]
    db.commit()
    body = client.get(f"{API}/catalogue", headers=_headers(db)).json()
    assert body["schedule_confirmed"] is True
    providers = {(f["family"], p["tier"]): p["providers"] for f in body["families"] for p in f["plans"]}
    assert providers[("carer", "basic")] == [
        {"kind": "carer", "count": 2, "visit_minutes": 360, "visit_pattern": "weekdays", "visit_days_per_month": 20}]
    assert providers[("combo", "basic")] == [
        {"kind": "nurse", "count": 2, "visit_minutes": 120, "visit_pattern": "weekdays", "visit_days_per_month": 10},
        {"kind": "carer", "count": 2, "visit_minutes": 360, "visit_pattern": "weekdays", "visit_days_per_month": 20}]
