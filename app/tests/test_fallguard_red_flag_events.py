"""POST /fallguard/red-flag-events: the record that a red-flag outcome was shown (handover PDF section 6)."""

import logging
import uuid
from datetime import datetime, timedelta

import pytest

from app.core.clock import utcnow
from app.db.models.fallguard import FallGuardRedFlagEvent
from app.tests.factories import auth_headers, make_caregiver, make_patient

URL = "/api/v1/fallguard/red-flag-events"


@pytest.fixture
def patient(db):
    return make_patient(db)


def post(client, user, body, **headers):
    return client.post(URL, json=body, headers={**auth_headers(user), **headers})


def rows(db, patient):
    db.expire_all()
    return db.query(FallGuardRedFlagEvent).filter(FallGuardRedFlagEvent.patient_id == patient.id).all()


def test_an_urgent_event_is_recorded_with_the_server_derived_outcome(client, db, patient):
    r = post(client, patient.user, {"triggered": ["R3", "R2"], "action": "CALL_TAPPED"})
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["triggered"] == ["R2", "R3"] and body["urgent"] is True and body["prompt_attention"] is False
    assert body["action"] == "CALL_TAPPED" and body["replayed"] is False
    row = rows(db, patient)[0]
    assert row.urgent and row.triggered == ["R2", "R3"] and row.recorded_at is not None


def test_r1_alone_is_urgent_unless_c5_says_no_blood_thinner(client, patient):
    assert post(client, patient.user, {"triggered": ["R1"]}).json()["urgent"] is True  # C5 unanswered: cautious default
    assert post(client, patient.user, {"triggered": ["R1"], "c5": 1}).json()["urgent"] is True
    assert post(client, patient.user, {"triggered": ["R1"], "c5": 9}).json()["urgent"] is True
    prompt = post(client, patient.user, {"triggered": ["R1"], "c5": 0}).json()
    assert prompt["urgent"] is False and prompt["prompt_attention"] is True


def test_the_client_cannot_record_a_lower_outcome_than_its_items(client, patient):
    r = post(client, patient.user, {"triggered": ["R4"], "urgent": False})  # an extra "urgent" field is not read
    assert r.json()["urgent"] is True


def test_the_help_button_records_an_urgent_event_with_no_items(client, patient):
    r = post(client, patient.user, {"triggered": [], "on_demand": True, "action": "DISMISSED"})
    assert r.status_code == 201 and r.json()["urgent"] is True and r.json()["triggered"] == []


@pytest.mark.parametrize("body,code", [
    ({"triggered": []}, "fallguard_red_flag_event_empty"),
    ({"triggered": ["R9"]}, "INVALID_RED_FLAG"),
    ({"triggered": ["R2", "R2"]}, "INVALID_RED_FLAG"),
    ({"triggered": ["A1"]}, "INVALID_RED_FLAG"),
    ({"triggered": ["R2"], "action": "SHOUTED"}, "fallguard_invalid_action"),
    ({"triggered": ["R1"], "c5": 5}, "INVALID_ANSWER"),
])
def test_bad_events_are_refused_with_a_stable_code(client, db, patient, body, code):
    r = post(client, patient.user, body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code, r.text
    assert rows(db, patient) == []


def test_a_boolean_is_not_a_c5_answer(client, db, patient):
    r = post(client, patient.user, {"triggered": ["R1"], "c5": True})  # the schema refuses it before the service runs
    assert r.status_code == 422 and rows(db, patient) == []


def test_a_retry_with_the_same_client_event_id_returns_the_stored_event(client, db, patient):
    cid = str(uuid.uuid4())
    first = post(client, patient.user, {"triggered": ["R2"], "client_event_id": cid})
    again = post(client, patient.user, {"triggered": ["R2"], "client_event_id": cid})
    assert first.status_code == 201 and again.status_code == 200
    assert again.json()["id"] == first.json()["id"] and again.json()["replayed"] is True
    assert len(rows(db, patient)) == 1


def test_the_idempotency_key_header_is_a_synonym_when_it_is_a_uuid(client, db, patient):
    key = str(uuid.uuid4())
    assert post(client, patient.user, {"triggered": ["R5"]}, **{"Idempotency-Key": key}).status_code == 201
    assert post(client, patient.user, {"triggered": ["R5"]}, **{"Idempotency-Key": key}).status_code == 200
    assert len(rows(db, patient)) == 1
    bad = post(client, patient.user, {"triggered": ["R5"]}, **{"Idempotency-Key": "not-a-uuid-but-valid-key"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "fallguard_invalid_idempotency_key"
    short = post(client, patient.user, {"triggered": ["R5"]}, **{"Idempotency-Key": "x"})
    assert short.status_code == 422 and short.json()["detail"]["code"] == "fallguard_invalid_idempotency_key"


def test_the_same_event_id_for_a_different_event_is_a_conflict(client, patient):
    cid = str(uuid.uuid4())
    assert post(client, patient.user, {"triggered": ["R2"], "client_event_id": cid}).status_code == 201
    r = post(client, patient.user, {"triggered": ["R3"], "client_event_id": cid})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "idempotency_key_reused"


def test_another_patients_event_id_is_independent(client, db, patient):
    other = make_patient(db)
    cid = str(uuid.uuid4())
    assert post(client, patient.user, {"triggered": ["R2"], "client_event_id": cid}).status_code == 201
    assert post(client, other.user, {"triggered": ["R2"], "client_event_id": cid}).status_code == 201


def test_a_plausible_phone_time_is_kept_and_an_implausible_one_is_replaced(client, db, patient):
    now = utcnow()
    early = (now - timedelta(minutes=30)).isoformat()
    ok = post(client, patient.user, {"triggered": ["R2"], "occurred_at": early}).json()
    assert datetime.fromisoformat(ok["occurred_at"]) == datetime.fromisoformat(early)
    future = (now + timedelta(days=2)).isoformat()
    bad = post(client, patient.user, {"triggered": ["R2"], "occurred_at": future}).json()
    assert datetime.fromisoformat(bad["occurred_at"]) <= datetime.fromisoformat(bad["recorded_at"]) + timedelta(seconds=1)


def test_only_a_patient_may_post_and_nothing_health_is_logged(client, db, patient, caplog):
    cg = make_caregiver(db)
    assert post(client, cg.user, {"triggered": ["R2"]}).status_code in (401, 403)
    assert client.post(URL, json={"triggered": ["R2"]}).status_code in (401, 403)
    with caplog.at_level(logging.INFO):
        post(client, patient.user, {"triggered": ["R2", "R5"], "c5": 1, "action": "DISMISSED"})
    text = " ".join(rec.getMessage() for rec in caplog.records if "red-flag" in rec.getMessage())
    assert "urgent=True" in text and "R2" not in text and str(patient.id) not in text
