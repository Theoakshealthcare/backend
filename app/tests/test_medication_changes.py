"""Medication changes (clinician pack s2): the before/after history, the admin record, and the optional AI check.

Who may add, edit and stop is in test_care_plan_medications.py. The AI check is off by default: these tests prove that with it
off nothing is sent anywhere, and that with it on a failure never blocks a save."""

import asyncio
import json
from datetime import date

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from app.core.config import settings
from app.db.models.audit import AdminAuditLog
from app.db.models.care_plan import CarePlanMedicationCheck, CarePlanMedicationRevision
from app.schemas.care_plan import MEDICATION_NOTICE
from app.services import medication_ai_check
from app.tests.care_plan_helpers import (
    BASE, SECRET_MED, SECRET_MED_NOTE, SECRET_MED_REASON, add_med, colleague, h, started_plan,
)
from app.tests.factories import auth_headers, make_admin

ADMIN = "/api/v1/admin"


def _revisions(db, plan_id):
    return db.query(CarePlanMedicationRevision).filter_by(plan_id=plan_id).order_by(CarePlanMedicationRevision.created_at).all()


# --- migration -----------------------------------------------------------------------------------------------------------

def test_the_migration_follows_0034_and_the_chain_has_one_head():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert scripts.get_revision("0036_medication_history").down_revision == "0034_booking_reschedule"
    assert len(scripts.get_heads()) == 1


# --- history -------------------------------------------------------------------------------------------------------------

def test_add_edit_stop_each_keep_a_before_and_after_with_who_and_when(db, client):
    nurse, patient, _, plan = started_plan(client, db)
    added = add_med(client, nurse, plan["id"]).json()
    mid = added["medication"]["id"]
    edited = client.patch(f"{BASE}/care-plan-medications/{mid}", headers=h(nurse), json={"expected_version": added["plan_version"], "dose_amount": "2", "note": None}).json()
    client.post(f"{BASE}/care-plan-medications/{mid}/stop", headers=h(nurse), json={"expected_version": edited["plan_version"]})
    rows = _revisions(db, plan["id"])
    assert [r.action for r in rows] == ["add", "update", "stop"]
    assert all(r.actor_type == "caregiver" and r.actor_id == nurse.id and r.created_at for r in rows)
    assert rows[0].before_encrypted is None and rows[0].supervisor_confirmed is None
    assert rows[1].changed_fields == ["dose_amount", "note"]
    from app.services.care_plans import unseal_json

    before, after = (unseal_json(rows[1].before_encrypted, plan["id"], "t"), unseal_json(rows[1].after_encrypted, plan["id"], "t"))
    assert before["dose_amount"] == "1" and after["dose_amount"] == "2"
    assert before["note"] == SECRET_MED_NOTE and after["note"] is None
    assert unseal_json(rows[2].after_encrypted, plan["id"], "t")["status"] == "stopped"


def test_a_revision_never_holds_plaintext_health_text_and_a_no_op_edit_adds_none(db, client):
    nurse, _, _, plan = started_plan(client, db)
    added = add_med(client, nurse, plan["id"]).json()
    mid = added["medication"]["id"]
    r = client.patch(f"{BASE}/care-plan-medications/{mid}", headers=h(nurse), json={"expected_version": added["plan_version"]})
    assert r.status_code == 200
    rows = _revisions(db, plan["id"])
    assert len(rows) == 1  # the empty patch changed nothing, so no revision
    for column in (rows[0].before_encrypted, rows[0].after_encrypted):
        assert column is None or (SECRET_MED not in column and SECRET_MED_REASON not in column and column.startswith("gAAAA"))
    assert SECRET_MED not in json.dumps(list(rows[0].changed_fields))


def test_a_caregivers_revision_records_the_supervisor_statement(db, client):
    nurse, patient, _, plan = started_plan(client, db)
    helper = colleague(db, patient)
    assert add_med(client, helper, plan["id"], supervisor_confirmed=True).status_code == 201
    row = _revisions(db, plan["id"])[0]
    assert row.actor_id == helper.id and row.supervisor_confirmed is True


def test_a_patient_cannot_write_a_medication(db, client):
    nurse, patient, _, plan = started_plan(client, db)
    from app.db.models.user import User

    r = client.post(f"{BASE}/care-plans/{plan['id']}/medications", json={"name": "x", "frequency": "once_daily"},
                    headers=auth_headers(db.get(User, patient.user_id)))
    assert r.status_code in (401, 403, 404)
    assert _revisions(db, plan["id"]) == []


def test_erasure_wipes_revision_and_check_text_but_keeps_the_rows(db, client):
    from app.services.care_plans import wipe_plans_for_subject

    nurse, patient, _, plan = started_plan(client, db)
    add_med(client, nurse, plan["id"])
    db.add(CarePlanMedicationCheck(plan_id=plan["id"], status="clear", provider="gemini", medication_count=1,
                                   findings_encrypted="gAAAA-placeholder"))
    db.commit()
    wipe_plans_for_subject(db, patient_id=patient.id)
    db.commit()
    db.expire_all()
    row = _revisions(db, plan["id"])[0]
    assert row.before_encrypted is None and row.after_encrypted is None and row.action == "add"
    assert db.query(CarePlanMedicationCheck).one().findings_encrypted is None


# --- admin record --------------------------------------------------------------------------------------------------------

@pytest.fixture
def reviewer(db):
    return make_admin(db, ["clinical_reviewer"], password=None, full_name="Placeholder Reviewer")


def test_the_admin_record_shows_the_notice_and_the_history_and_the_open_is_audited(db, client, reviewer):
    nurse, patient, _, plan = started_plan(client, db)
    helper = colleague(db, patient)
    add_med(client, helper, plan["id"], supervisor_confirmed=True)
    r = client.get(f"{ADMIN}/care-plans/{plan['id']}/medication-record", headers=auth_headers(reviewer))
    assert r.status_code == 200, r.text
    assert r.headers["cache-control"] == "no-store"
    body = r.json()
    assert body["notice"] == MEDICATION_NOTICE and body["ai_check_enabled"] is False and body["ai_check"] is None
    assert len(body["history"]) == 1
    item = body["history"][0]
    assert item["action"] == "add" and item["before"] is None and item["after"]["name"] == SECRET_MED
    assert item["actor"]["type"] == "caregiver" and item["actor"]["name"] == helper.full_name
    assert item["supervisor_confirmed"] is True
    audit = db.query(AdminAuditLog).filter_by(action="care_plan.medication_record_view").one()
    assert audit.entity_id == plan["id"] or str(audit.entity_id) == plan["id"]
    assert SECRET_MED not in json.dumps(audit.after or {})


def test_the_admin_record_needs_careplans_read(db, client):
    nurse, _, _, plan = started_plan(client, db)
    other = make_admin(db, ["support"], password=None)
    r = client.get(f"{ADMIN}/care-plans/{plan['id']}/medication-record", headers=auth_headers(other))
    assert r.status_code == 403
    assert client.get(f"{ADMIN}/care-plans/{plan['id']}/medication-record").status_code in (401, 403)


def test_the_admin_record_for_an_unknown_plan_is_404(db, client, reviewer):
    import uuid

    r = client.get(f"{ADMIN}/care-plans/{uuid.uuid4()}/medication-record", headers=auth_headers(reviewer))
    assert r.status_code == 404


def test_an_admin_edit_is_in_the_history_too(db, client, reviewer):
    nurse, _, _, plan = started_plan(client, db)
    r = client.post(f"{ADMIN}/care-plans/{plan['id']}/medications", headers=auth_headers(reviewer),
                    json={"name": "Placeholder admin medicine", "frequency": "once_daily", "start_date": "2026-11-25"})
    assert r.status_code == 201, r.text
    row = _revisions(db, plan["id"])[0]
    assert row.actor_type == "admin" and row.actor_id == reviewer.id and row.supervisor_confirmed is None


# --- AI check ------------------------------------------------------------------------------------------------------------

class FakeChecker:
    provider = "gemini"

    def __init__(self, findings=None, error=None):
        self.findings, self.error, self.calls = findings or [], error, []

    async def check(self, medicines):
        self.calls.append(medicines)
        if self.error:
            raise self.error
        return self.findings


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def test_the_setting_is_off_by_default():
    assert settings.MEDICATION_AI_CHECK_ENABLED is False and medication_ai_check.enabled() is False


def test_with_the_setting_off_nothing_leaves_the_server_and_no_row_is_written(db, client, monkeypatch):
    called = []

    async def boom(self, medicines):
        called.append(medicines)
        return {"findings": []}

    from app.services.gemini import GeminiService

    monkeypatch.setattr(GeminiService, "check_medications", boom)
    nurse, _, _, plan = started_plan(client, db)
    assert add_med(client, nurse, plan["id"]).status_code == 201
    assert _run(medication_ai_check.check_plan(db, plan["id"])) is None
    assert called == [] and db.query(CarePlanMedicationCheck).count() == 0


def test_with_it_on_a_write_schedules_the_check_after_the_save(db, client, monkeypatch):
    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", True)
    checker = FakeChecker([{"kind": "interaction", "medications": ["A", "B"], "text": "  A and B may interact. "}])
    monkeypatch.setitem(medication_ai_check.PROVIDERS, "gemini", lambda: checker)
    nurse, _, _, plan = started_plan(client, db)
    r = add_med(client, nurse, plan["id"])
    assert r.status_code == 201  # the save is answered; the check ran afterwards in the background
    row = db.query(CarePlanMedicationCheck).one()
    assert row.status == "flagged" and row.provider == "gemini" and row.medication_count == 1
    assert SECRET_MED not in (row.findings_encrypted or "")
    latest = medication_ai_check.latest(db, plan["id"])
    assert latest["findings"] == [{"kind": "interaction", "medications": ["A", "B"], "text": "A and B may interact."}]
    assert "clinician review" in latest["label"]


def test_only_minimised_medicine_data_is_sent(db, client, monkeypatch):
    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", True)
    checker = FakeChecker()
    monkeypatch.setitem(medication_ai_check.PROVIDERS, "gemini", lambda: checker)
    nurse, _, _, plan = started_plan(client, db)
    add_med(client, nurse, plan["id"])
    sent = json.dumps(checker.calls)
    assert SECRET_MED in sent and "500 mg" in sent and "twice_daily" in sent
    for private in (SECRET_MED_NOTE, SECRET_MED_REASON, "Placeholder prescriber", "Placeholder Client", plan["id"]):
        assert private not in sent
    assert set(checker.calls[0][0]) == {"name", "strength", "dose_amount", "dose_unit", "route", "frequency"}
    assert db.query(CarePlanMedicationCheck).one().status == "clear"


def test_a_failing_service_never_blocks_a_save_and_stores_nothing(db, client, monkeypatch):
    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", True)
    monkeypatch.setitem(medication_ai_check.PROVIDERS, "gemini", lambda: FakeChecker(error=RuntimeError("down")))
    nurse, _, _, plan = started_plan(client, db)
    r = add_med(client, nurse, plan["id"])
    assert r.status_code == 201
    assert db.query(CarePlanMedicationCheck).count() == 0


def test_an_answer_that_arrives_after_the_plan_was_erased_or_changed_is_not_stored(db, client, monkeypatch):
    from app.db.models.care_plan import CarePlan
    from app.services.care_plans import wipe_plans_for_subject

    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", True)
    nurse, patient, _, plan = started_plan(client, db)
    add_med(client, nurse, plan["id"])

    class Erasing(FakeChecker):
        async def check(self, medicines):
            wipe_plans_for_subject(db, patient_id=patient.id)  # the client's account is erased while the call is in flight
            db.commit()
            return await super().check(medicines)

    erased = Erasing([{"kind": "dose", "medications": ["A"], "text": "Late finding."}])
    assert _run(medication_ai_check.check_plan(db, plan["id"], erased)) is None
    assert db.query(CarePlanMedicationCheck).count() == 0

    class Editing(FakeChecker):
        async def check(self, medicines):
            row = db.get(CarePlan, plan["id"])
            row.status, row.archived_at = "active", None
            row.version += 1  # a newer write queued its own check
            db.commit()
            return await super().check(medicines)

    assert _run(medication_ai_check.check_plan(db, plan["id"], Editing([{"kind": "dose", "text": "Stale."}]))) is None
    assert db.query(CarePlanMedicationCheck).count() == 0


def test_findings_are_cleaned_and_capped():
    raw = [{"kind": "interaction", "medications": ["A"] + [str(i) for i in range(10)], "text": "x" * 900},
           {"kind": "unknown", "text": "dropped"}, "not a dict", {"kind": "dose", "text": 5},
           {"kind": "dose", "medications": [], "text": "  ok\n text "}] + [{"kind": "dose", "text": "n"}] * 40
    out = medication_ai_check.clean(raw)
    assert len(out) == medication_ai_check.MAX_FINDINGS
    assert len(out[0]["text"]) == medication_ai_check.MAX_TEXT and len(out[0]["medications"]) == medication_ai_check.MAX_NAMES
    assert out[1]["text"] == "ok text"


def test_the_admin_record_shows_the_latest_check_only_when_the_setting_is_on(db, client, monkeypatch, reviewer):
    nurse, _, _, plan = started_plan(client, db)
    add_med(client, nurse, plan["id"])
    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", True)
    checker = FakeChecker([{"kind": "dose", "medications": ["Placeholder"], "text": "Dose looks high."}])
    monkeypatch.setitem(medication_ai_check.PROVIDERS, "gemini", lambda: checker)
    assert _run(medication_ai_check.check_plan(db, plan["id"])) is not None
    on = client.get(f"{ADMIN}/care-plans/{plan['id']}/medication-record", headers=auth_headers(reviewer)).json()
    assert on["ai_check_enabled"] is True and on["ai_check"]["status"] == "flagged"
    assert on["ai_check"]["findings"][0]["text"] == "Dose looks high."
    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", False)
    off = client.get(f"{ADMIN}/care-plans/{plan['id']}/medication-record", headers=auth_headers(reviewer)).json()
    assert off["ai_check_enabled"] is False and off["ai_check"] is None
