"""FallGuard consent (SR-10): the three types, enforcement at the API layer, versioning, withdrawal, the append-only record.

The consent wording is DRAFT data (``fallguard_data/consent_text.json``); these tests pin the behaviour, not the legal text, so
legal can replace the wording without breaking them. The gate-reason sentences served by ``GET /config`` are checked here too.
"""

import logging
import re
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.core.config import settings
from app.db.models.fallguard import FallGuardAssessment, FallGuardConsent
from app.services import fallguard as fallguard_service
from app.services import fallguard_consent
from app.services.fallguard_consent import ConsentError, FallGuardConsentService
from app.tests.factories import auth_headers, grant_fallguard_consent, make_caregiver, make_patient
from app.tests.test_fallguard_submit import LOW_ANSWERS, TODAY

API = "/api/v1/fallguard"
V = fallguard_consent.TEXT_VERSION


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.setattr(fallguard_service, "assessment_date", lambda: TODAY)


@pytest.fixture
def patient(db):
    return make_patient(db, date_of_birth=date(1946, 5, 20))


def get_consents(client, user):
    r = client.get(f"{API}/consents", headers=auth_headers(user))
    assert r.status_code == 200
    return r.json()


def post_consents(client, user, decisions, version=V, **extra):
    body = {"decisions": [{"consent_type": t, "granted": g} for t, g in decisions], "text_version": version, **extra}
    return client.post(f"{API}/consents", json=body, headers=auth_headers(user))


def state(view, consent_type):
    return next(c for c in view["consents"] if c["type"] == consent_type)["state"]


def submit(client, user):
    return client.post(f"{API}/submit", json={"answers": LOW_ANSWERS}, headers=auth_headers(user))


def rows(db, patient):
    return (db.query(FallGuardConsent).filter(FallGuardConsent.patient_id == patient.id)
            .order_by(FallGuardConsent.recorded_at, FallGuardConsent.consent_type).all())


# --- the text and the state ---------------------------------------------------------------------------------------------------

def test_a_new_patient_sees_the_draft_text_and_has_answered_nothing(client, patient):
    view = get_consents(client, patient.user)
    assert view["text_version"] == "consent-v0.1-draft" and view["status"] == "DRAFT_PENDING_LEGAL_APPROVAL"
    assert [i["type"] for i in view["items"]] == ["SERVICE", "SHARING", "RESEARCH_TRAINING"]
    assert [i["required"] for i in view["items"]] == [True, False, False]
    assert view["intro"].startswith("FallGuard asks about your falls") and view["intro"].endswith("call 112.")
    assert [a["code"] for a in view["answering"]] == ["CLIENT", "FAMILY", "CARER", "NURSE"]
    assert view["proxy_line"].startswith("I am answering for someone else.")
    assert [c["state"] for c in view["consents"]] == ["NOT_ANSWERED"] * 3
    assert view["can_use_fallguard"] is False and view["needs_consent"] is True


def test_the_retention_years_in_the_text_come_from_the_setting_never_from_the_text_file(client, patient, monkeypatch):
    raw = Path(fallguard_consent.__file__).parent.joinpath("fallguard_data", "consent_text.json").read_text()
    assert "{retention_years}" in raw and not re.search(r"\b\d+ years\b", raw)
    monkeypatch.setattr(settings, "FALLGUARD_ASSESSMENT_RETENTION_YEARS", 9)
    view = get_consents(client, patient.user)
    service = next(i for i in view["items"] if i["type"] == "SERVICE")["text"]
    assert "keeps it for 9 years" in service and "{" not in service and view["retention_years"] == 9


def test_only_a_patient_can_read_or_record_consents(client, db):
    caregiver = make_caregiver(db)
    assert client.get(f"{API}/consents", headers=auth_headers(caregiver.user)).status_code == 403
    assert post_consents(client, caregiver.user, [("SERVICE", True)]).status_code == 403
    assert client.get(f"{API}/consents").status_code in (401, 403)


# --- SERVICE is enforced at the API layer -------------------------------------------------------------------------------------

def test_submitting_without_a_service_consent_is_a_403_with_a_code_and_stores_nothing(db, client, patient):
    r = submit(client, patient.user)
    assert r.status_code == 403
    assert r.json()["detail"] == {
        "code": "fallguard_consent_required", "message": "This needs your agreement first.",
        "fields": {"consent_type": "SERVICE", "reason": "missing", "text_version": V}}
    assert db.query(FallGuardAssessment).count() == 0


def test_the_consent_check_comes_before_validation(client, patient):
    r = client.post(f"{API}/submit", json={"answers": []}, headers=auth_headers(patient.user))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "fallguard_consent_required"


def test_agreeing_to_the_service_lets_the_patient_submit(db, client, patient):
    r = post_consents(client, patient.user, [("SERVICE", True)])
    assert r.status_code == 200 and state(r.json(), "SERVICE") == "GRANTED" and r.json()["can_use_fallguard"] is True
    assert state(r.json(), "SHARING") == "NOT_ANSWERED"
    assert submit(client, patient.user).status_code == 200
    assert db.query(FallGuardAssessment).count() == 1


def test_sharing_or_research_alone_do_not_open_the_service(db, client, patient):
    post_consents(client, patient.user, [("SHARING", True), ("RESEARCH_TRAINING", True)])
    r = submit(client, patient.user)
    assert r.status_code == 403 and r.json()["detail"]["fields"]["reason"] == "missing"


def test_a_decline_of_the_service_is_recorded_and_blocks_the_flow(db, client, patient):
    r = post_consents(client, patient.user, [("SERVICE", False)])
    assert r.status_code == 200 and state(r.json(), "SERVICE") == "DECLINED"
    assert submit(client, patient.user).status_code == 403


def test_withdrawing_the_service_stops_new_assessments_but_keeps_history_readable(db, client, patient):
    post_consents(client, patient.user, [("SERVICE", True)])
    assert submit(client, patient.user).status_code == 200
    r = post_consents(client, patient.user, [("SERVICE", False)], version=None)  # a withdrawal needs no text version
    assert r.status_code == 200 and state(r.json(), "SERVICE") == "WITHDRAWN" and r.json()["can_use_fallguard"] is False
    blocked = submit(client, patient.user)
    assert blocked.status_code == 403 and blocked.json()["detail"]["fields"]["reason"] == "withdrawn"
    assert len(client.get(f"{API}/history", headers=auth_headers(patient.user)).json()) == 1  # their own data stays theirs to read


def test_consent_is_per_patient(db, client, patient):
    post_consents(client, patient.user, [("SERVICE", True)])
    other = make_patient(db, date_of_birth=date(1950, 1, 1))
    assert submit(client, other.user).status_code == 403
    assert state(get_consents(client, other.user), "SERVICE") == "NOT_ANSWERED"


# --- a new text version asks again --------------------------------------------------------------------------------------------

def test_a_new_text_version_asks_again_and_a_stale_client_cannot_grant_the_old_one(db, client, patient, monkeypatch):
    post_consents(client, patient.user, [("SERVICE", True), ("SHARING", True)])
    monkeypatch.setattr(fallguard_consent, "TEXT_VERSION", "consent-v0.2")
    view = get_consents(client, patient.user)
    assert state(view, "SERVICE") == "OUTDATED" and state(view, "SHARING") == "OUTDATED" and view["needs_consent"] is True
    r = submit(client, patient.user)
    assert r.status_code == 403 and r.json()["detail"]["fields"] == {
        "consent_type": "SERVICE", "reason": "outdated", "text_version": "consent-v0.2"}
    stale = post_consents(client, patient.user, [("SERVICE", True)], version=V)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "fallguard_consent_text_outdated"
    assert stale.json()["detail"]["fields"]["text_version"] == "consent-v0.2"
    assert post_consents(client, patient.user, [("SERVICE", True)], version="consent-v0.2").status_code == 200
    assert submit(client, patient.user).status_code == 200
    assert state(get_consents(client, patient.user), "SHARING") == "OUTDATED"  # only what they re-answered is renewed


def test_a_refused_decision_in_a_batch_records_nothing(db, client, patient):
    r = post_consents(client, patient.user, [("SERVICE", True), ("SHARING", True)], version="old")
    assert r.status_code == 409 and rows(db, patient) == []


# --- SHARING and RESEARCH_TRAINING -------------------------------------------------------------------------------------------

def test_the_sharing_guard_refuses_without_an_active_sharing_consent(db, client, patient):
    svc = FallGuardConsentService(db)
    with pytest.raises(ConsentError) as exc:
        svc.require(patient.id, "SHARING")
    assert exc.value.http_status == 403 and exc.value.code == "fallguard_consent_required"
    assert exc.value.fields == {"consent_type": "SHARING", "reason": "missing", "text_version": V}
    grant_fallguard_consent(db, patient, "SERVICE")  # a service consent does not stand in for sharing
    with pytest.raises(ConsentError):
        svc.require(patient.id, "SHARING")
    post_consents(client, patient.user, [("SHARING", True)])
    svc.require(patient.id, "SHARING")
    post_consents(client, patient.user, [("SHARING", False)], version=None)
    with pytest.raises(ConsentError) as again:
        svc.require(patient.id, "SHARING")
    assert again.value.fields["reason"] == "withdrawn"


def test_declining_research_changes_nothing_about_the_result(db, client, patient):
    post_consents(client, patient.user, [("SERVICE", True), ("RESEARCH_TRAINING", False)])
    declined = submit(client, patient.user).json()
    assert FallGuardConsentService(db).research_training_eligible(patient.id) is False
    post_consents(client, patient.user, [("RESEARCH_TRAINING", True)])
    assert FallGuardConsentService(db).research_training_eligible(patient.id) is True
    agreed = submit(client, patient.user).json()
    for key in ("result", "recommendations", "total_score", "answers"):
        assert declined[key] == agreed[key]


def test_research_and_sharing_are_off_until_the_person_turns_them_on(client, patient):
    post_consents(client, patient.user, [("SERVICE", True)])
    view = get_consents(client, patient.user)
    assert [c["active"] for c in view["consents"]] == [True, False, False]


# --- who is answering ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("role", ["FAMILY", "CARER", "NURSE"])
def test_someone_answering_for_the_patient_must_tick_the_proxy_line(db, client, patient, role):
    refused = post_consents(client, patient.user, [("SERVICE", True)], given_by_role=role)
    assert refused.status_code == 422 and refused.json()["detail"]["code"] == "fallguard_proxy_confirmation_required"
    assert rows(db, patient) == []
    ok = post_consents(client, patient.user, [("SERVICE", True)], given_by_role=role, proxy_attested=True)
    assert ok.status_code == 200
    (row,) = rows(db, patient)
    assert (row.given_by_role, row.proxy_attested, row.text_version) == (role, True, V)
    assert [c["given_by_role"] for c in ok.json()["consents"]][0] == role


def test_the_default_answerer_is_the_client_without_a_proxy_line(db, client, patient):
    post_consents(client, patient.user, [("SERVICE", True)])
    (row,) = rows(db, patient)
    assert (row.given_by_role, row.proxy_attested, row.recorded_by_user_id) == ("CLIENT", False, patient.user_id)


@pytest.mark.parametrize("body", [
    {"decisions": [], "text_version": V},
    {"decisions": [{"consent_type": "MARKETING", "granted": True}], "text_version": V},
    {"decisions": [{"consent_type": "SERVICE", "granted": True}, {"consent_type": "SERVICE", "granted": False}], "text_version": V},
    {"decisions": [{"consent_type": "SERVICE", "granted": True}], "text_version": V, "given_by_role": "ADMIN"},
])
def test_malformed_consent_bodies_are_a_422_and_record_nothing(db, client, patient, body):
    r = client.post(f"{API}/consents", json=body, headers=auth_headers(patient.user))
    assert r.status_code == 422 and rows(db, patient) == []


# --- the record: append-only, audited, no noise, no health data ---------------------------------------------------------------

def test_every_change_is_a_new_row_and_repeating_the_standing_answer_adds_nothing(db, client, patient):
    post_consents(client, patient.user, [("SERVICE", True)])
    post_consents(client, patient.user, [("SERVICE", True)])  # same answer, same text: no new row
    post_consents(client, patient.user, [("SERVICE", False)], version=None)
    post_consents(client, patient.user, [("SERVICE", False)], version=None)  # already withdrawn: no new row
    post_consents(client, patient.user, [("SERVICE", True)])
    assert [r.granted for r in rows(db, patient)] == [True, False, True]


def test_the_retention_years_agreed_to_are_stored_on_the_service_row(db, client, patient, monkeypatch):
    monkeypatch.setattr(settings, "FALLGUARD_ASSESSMENT_RETENTION_YEARS", 5)
    post_consents(client, patient.user, [("SERVICE", True), ("SHARING", True)])
    by_type = {r.consent_type: r for r in rows(db, patient)}
    assert by_type["SERVICE"].retention_years == 5 and by_type["SHARING"].retention_years is None


def test_the_consent_table_is_append_only_in_the_orm_and_in_the_database(db, client, patient):
    post_consents(client, patient.user, [("SERVICE", True)])
    (row,) = rows(db, patient)
    row.granted = False
    with pytest.raises(RuntimeError, match="append-only"):
        db.flush()
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("UPDATE fg_consent SET granted = false"))
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("DELETE FROM fg_consent"))
    db.rollback()
    assert len(rows(db, patient)) == 1


def test_recording_consent_logs_no_ids_and_no_health_data(client, patient, caplog):
    with caplog.at_level(logging.INFO):
        post_consents(client, patient.user, [("SERVICE", True), ("SHARING", True)], given_by_role="NURSE", proxy_attested=True)
    messages = " ".join(r.getMessage() for r in caplog.records if r.name == "app.services.fallguard_consent")
    assert "type=SERVICE granted=True" in messages
    for secret in (str(patient.id), str(patient.user_id), "1946", patient.full_name or "x@x"):
        assert secret not in messages


# --- the gate-reason sentences served by GET /config --------------------------------------------------------------------------

GATE_SENTENCES = {
    "GATE_H_FALLS_2PLUS": "You told us you have fallen two or more times in the last 12 months.",
    "GATE_H_INJURY": "You told us a fall caused an injury that needed medical care.",
    "GATE_H_COULD_NOT_GET_UP": "You told us you could not get up after a fall without help, or lay on the floor for a long time.",
    "GATE_H_FAINTING": "You told us you have fainted, blacked out, or nearly done so in the last 12 months.",
    "GATE_H_FALL_PLUS_OFTEN_UNSTEADY": "You told us you have fallen and often feel unsteady when standing or walking.",
    "GATE_I_ONE_FALL": "You told us you have fallen once in the last 12 months.",
    "GATE_I_UNSTEADY": "You told us you sometimes or often feel unsteady when standing or walking.",
    "GATE_I_WORRY": "You told us you worry a lot about falling.",
}


def test_config_serves_a_sentence_for_every_gate_reason_code_flagged_as_a_draft(client, patient):
    cfg = client.get(f"{API}/config", headers=auth_headers(patient.user)).json()
    assert cfg["gate_reasons"] == GATE_SENTENCES
    assert cfg["gate_reasons_status"] == "PENDING_CLINICIAN_REVIEW"
    assert cfg["consent_text_version"] == V and cfg["consent_text_status"] == "DRAFT_PENDING_LEGAL_APPROVAL"


def test_the_sentences_cover_every_code_the_scoring_library_can_return():
    source = Path(fallguard_service.scoring.__file__).read_text()
    assert set(re.findall(r'"(GATE_[A-Z0-9_]+)"', source)) == set(GATE_SENTENCES)


def test_a_gate_sentence_only_restates_the_persons_answer():
    for sentence in GATE_SENTENCES.values():
        assert sentence.startswith("You told us ")
