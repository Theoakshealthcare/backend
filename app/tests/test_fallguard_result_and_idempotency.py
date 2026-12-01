"""GET /fallguard/assessments/{id}/result and the Idempotency-Key on POST /fallguard/submit."""

import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import date

import pytest

from app.db.models.fallguard import FallGuardAssessment
from app.services import fallguard as fallguard_service
from app.tests.factories import auth_headers, grant_fallguard_consent, make_caregiver, make_patient
from app.tests.test_fallguard_submit import LOW_ANSWERS, TODAY

API = "/api/v1/fallguard"


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.setattr(fallguard_service, "assessment_date", lambda: TODAY)


@pytest.fixture
def patient(db):
    p = make_patient(db, date_of_birth=date(1950, 1, 31))
    grant_fallguard_consent(db, p)
    return p


def submit(client, user, answers=LOW_ANSWERS, **headers):
    return client.post(f"{API}/submit", json={"answers": answers}, headers={**auth_headers(user), **headers})


def count(db, patient):
    db.expire_all()
    return db.query(FallGuardAssessment).filter(FallGuardAssessment.patient_id == patient.id).count()


# --- result by id ---------------------------------------------------------------------------------------------------------------

def test_a_result_can_be_reopened_by_id_and_matches_the_submit_response(client, patient):
    made = submit(client, patient.user).json()
    r = client.get(f"{API}/assessments/{made['id']}/result", headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    assert r.json() == made


def test_another_patients_result_is_a_404_not_a_403(client, db, patient):
    made = submit(client, patient.user).json()
    other = make_patient(db)
    r = client.get(f"{API}/assessments/{made['id']}/result", headers=auth_headers(other.user))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "fallguard_assessment_not_found"
    missing = client.get(f"{API}/assessments/{uuid.uuid4()}/result", headers=auth_headers(patient.user))
    assert missing.status_code == 404 and missing.json()["detail"] == r.json()["detail"]  # same answer: no existence leak


def test_the_result_needs_no_consent_a_person_may_always_read_their_own(client, db, patient):
    from app.db.models.fallguard import FallGuardConsent
    made = submit(client, patient.user).json()
    db.add(FallGuardConsent(patient_id=patient.id, consent_type="SERVICE", granted=False, text_version="x", given_by_role="CLIENT"))
    db.commit()
    assert client.get(f"{API}/assessments/{made['id']}/result", headers=auth_headers(patient.user)).status_code == 200


def test_bad_ids_and_other_roles(client, db, patient):
    assert client.get(f"{API}/assessments/not-a-uuid/result", headers=auth_headers(patient.user)).status_code == 422
    cg = make_caregiver(db)
    made = submit(client, patient.user).json()
    assert client.get(f"{API}/assessments/{made['id']}/result", headers=auth_headers(cg.user)).status_code in (401, 403)
    assert client.get(f"{API}/assessments/{made['id']}/result").status_code in (401, 403)


# --- Idempotency-Key on submit --------------------------------------------------------------------------------------------------

def test_a_retry_with_the_same_key_returns_the_first_result_and_stores_nothing_more(client, db, patient):
    key = {"Idempotency-Key": "submit-" + uuid.uuid4().hex}
    first = submit(client, patient.user, **key)
    again = submit(client, patient.user, **key)
    assert first.status_code == 200 and again.status_code == 200
    assert again.json() == first.json()
    assert "idempotent-replay" not in first.headers and again.headers["Idempotent-Replay"] == "true"
    assert count(db, patient) == 1


def test_the_same_key_with_different_answers_is_a_409(client, db, patient):
    key = {"Idempotency-Key": "submit-" + uuid.uuid4().hex}
    assert submit(client, patient.user, **key).status_code == 200
    r = submit(client, patient.user, [{"question_id": "A1", "answer": 1}] + LOW_ANSWERS[1:], **key)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "idempotency_key_reused"
    assert count(db, patient) == 1


def test_the_hash_ignores_answer_order_and_the_ignored_score(client, db, patient):
    key = {"Idempotency-Key": "submit-" + uuid.uuid4().hex}
    first = submit(client, patient.user, LOW_ANSWERS, **key)
    reordered = [{**a, "score": 99} for a in reversed(LOW_ANSWERS)]
    again = submit(client, patient.user, reordered, **key)
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]


def test_without_a_key_every_submit_is_a_new_result(client, db, patient):
    assert submit(client, patient.user).json()["id"] != submit(client, patient.user).json()["id"]
    assert count(db, patient) == 2


def test_keys_are_per_patient(client, db, patient):
    other = make_patient(db, date_of_birth=date(1950, 1, 31))
    grant_fallguard_consent(db, other)
    key = {"Idempotency-Key": "shared-key-" + uuid.uuid4().hex}
    a, b = submit(client, patient.user, **key), submit(client, other.user, **key)
    assert a.status_code == b.status_code == 200 and a.json()["id"] != b.json()["id"]


@pytest.mark.parametrize("bad", ["short", "x" * 129, "has space in it!", "semi;colon;key;12345"])
def test_a_malformed_key_is_a_422_and_stores_nothing(client, db, patient, bad):
    r = submit(client, patient.user, **{"Idempotency-Key": bad})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "fallguard_invalid_idempotency_key"
    assert count(db, patient) == 0


def test_a_replay_is_returned_even_after_the_rate_limit_or_a_withdrawn_consent(client, db, patient):
    from app.db.models.fallguard import FallGuardConsent
    key = {"Idempotency-Key": "submit-" + uuid.uuid4().hex}
    first = submit(client, patient.user, **key)
    db.add(FallGuardConsent(patient_id=patient.id, consent_type="SERVICE", granted=False, text_version="x", given_by_role="CLIENT"))
    db.commit()
    assert submit(client, patient.user).status_code == 403  # a NEW submit is refused
    again = submit(client, patient.user, **key)  # a retry of the one that already succeeded is just read back
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]


def test_two_concurrent_retries_with_one_key_store_one_result(db, patient):
    import asyncio
    import threading
    from app.db.session import SessionLocal
    from app.schemas.fallguard import FallGuardAssessmentCreate

    key, results, barrier, pid = "submit-" + uuid.uuid4().hex, [None, None], threading.Barrier(2), patient.id

    def run(i):
        s = SessionLocal()
        try:
            barrier.wait()
            data = FallGuardAssessmentCreate(answers=LOW_ANSWERS, date_of_birth=date(1950, 1, 31))
            results[i] = asyncio.run(fallguard_service.FallGuardService(s).submit_assessment(pid, data, None, key)).id
        except Exception as exc:  # noqa: BLE001 - the outcome is what the test inspects
            results[i] = exc
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results[0] == results[1] and isinstance(results[0], uuid.UUID), results
    assert count(db, patient) == 1
