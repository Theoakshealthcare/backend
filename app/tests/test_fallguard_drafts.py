"""PUT/GET/DELETE /fallguard/draft: the in-progress assessment, saved on the server (handover PDF sections 8, 10 and 17)."""

import logging
from datetime import timedelta

import pytest

from app.core.clock import utcnow
from app.db.models.fallguard import FallGuardAssessment, FallGuardDraft
from app.services import fallguard as fallguard_service
from app.services import fallguard_drafts, fallguard_questionnaire as questionnaire
from app.tests.factories import auth_headers, grant_fallguard_consent, make_caregiver, make_patient
from app.tests.test_fallguard_submit import LOW_ANSWERS, TODAY

URL = "/api/v1/fallguard/draft"
VERSION = questionnaire.QUESTIONNAIRE_VERSION
BODY = {"questionnaire_version": VERSION, "date_of_birth": "1950-01-31",
        "answers": [{"question_id": "A1", "answer": 1}, {"question_id": "A7", "answer": 1},
                    {"question_id": "R1", "answer": True}, {"question_id": "B8", "answer": ["DIABETES"]}],
        "step": "item:A5", "trail": ["dob", "item:A1", "item:A2", "item:A3", "item:A4"]}


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.setattr(fallguard_service, "assessment_date", lambda: TODAY)


@pytest.fixture
def patient(db):
    p = make_patient(db)
    grant_fallguard_consent(db, p)
    return p


def put(client, user, body=BODY):
    return client.put(URL, json=body, headers=auth_headers(user))


def get(client, user):
    return client.get(URL, headers=auth_headers(user))


def test_save_then_read_it_back_exactly(client, patient):
    saved = put(client, patient.user)
    assert saved.status_code == 200, saved.text
    got = get(client, patient.user).json()
    assert got["answers"] == BODY["answers"] and got["date_of_birth"] == "1950-01-31"
    assert got["step"] == "item:A5" and got["trail"] == BODY["trail"] and got["questionnaire_version"] == VERSION
    assert got["compatible"] is True and got["expires_at"] > got["updated_at"]


def test_nothing_saved_is_a_404_the_app_can_read(client, patient):
    r = get(client, patient.user)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "fallguard_no_draft"


def test_each_save_replaces_the_last_and_there_is_one_draft_per_patient(client, db, patient):
    put(client, patient.user)
    later = {**BODY, "answers": BODY["answers"][:1], "step": "item:A2"}
    put(client, patient.user, later)
    assert get(client, patient.user).json()["answers"] == later["answers"]
    assert db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient.id).count() == 1


def test_the_draft_is_sealed_at_rest_and_the_plain_columns_hold_no_answers(client, db, patient):
    put(client, patient.user)
    row = db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient.id).one()
    assert "DIABETES" not in row.draft_encrypted and "1950" not in row.draft_encrypted and row.draft_encrypted.startswith("gAAAA")
    assert {c.name for c in FallGuardDraft.__table__.columns} == {
        "id", "patient_id", "questionnaire_version", "draft_encrypted", "created_at", "updated_at", "expires_at"}


def test_saving_needs_the_service_consent_but_reading_and_discarding_never_do(client, db):
    p = make_patient(db)
    r = put(client, p.user)
    assert r.status_code == 403 and r.json()["detail"]["fields"]["consent_type"] == "SERVICE"
    assert db.query(FallGuardDraft).count() == 0
    assert get(client, p.user).status_code == 404
    assert client.delete(URL, headers=auth_headers(p.user)).status_code == 204
    # a draft saved while consent held stays readable and deletable after the consent is withdrawn
    from app.db.models.fallguard import FallGuardConsent
    grant_fallguard_consent(db, p)
    put(client, p.user)
    db.add(FallGuardConsent(patient_id=p.id, consent_type="SERVICE", granted=False, text_version="x", given_by_role="CLIENT"))
    db.commit()
    assert get(client, p.user).status_code == 200
    assert put(client, p.user).status_code == 403
    assert client.delete(URL, headers=auth_headers(p.user)).status_code == 204 and get(client, p.user).status_code == 404


def test_discard_is_idempotent(client, patient):
    put(client, patient.user)
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 204
    assert client.delete(URL, headers=auth_headers(patient.user)).status_code == 204
    assert get(client, patient.user).status_code == 404


def test_a_draft_is_only_ever_its_owners(client, db, patient):
    other = make_patient(db)
    grant_fallguard_consent(db, other)
    put(client, patient.user)
    assert get(client, other.user).status_code == 404
    client.delete(URL, headers=auth_headers(other.user))
    assert get(client, patient.user).status_code == 200
    cg = make_caregiver(db)
    for call in (lambda: get(client, cg.user), lambda: put(client, cg.user)):
        assert call().status_code in (401, 403)
    assert client.get(URL).status_code in (401, 403)


@pytest.mark.parametrize("patch", [
    {"answers": [{"question_id": "B1", "answer": 1}]},  # derived, never asked
    {"answers": [{"question_id": "ZZ", "answer": 1}]},
    {"answers": [{"question_id": "A1", "answer": 1}, {"question_id": "A1", "answer": 0}]},
    {"answers": [{"question_id": "R2", "answer": "yes"}]},  # a red flag is true or false
    {"answers": [{"question_id": "A1", "answer": {"a": {"b": 1}}}]},  # nested objects are not an answer
    {"answers": [{"question_id": "C7", "answer": ["x" * 501]}]},
    {"answers": [{"question_id": "A1", "answer": 1}] * 61},
    {"step": "not a step!"},
    {"trail": ["ok"] * 121},
    {"trail": ["fine", "bad step"]},
    {"date_of_birth": "2999-01-01"},
    {"questionnaire_version": ""},
    {"questionnaire_version": "v" * 21},
])
def test_a_bad_draft_is_refused_and_nothing_is_stored(client, db, patient, patch):
    r = put(client, patient.user, {**BODY, **patch})
    assert r.status_code == 422, r.text
    assert db.query(FallGuardDraft).count() == 0


def test_a_draft_under_another_major_version_reads_as_incompatible(client, patient):
    put(client, patient.user, {**BODY, "questionnaire_version": "1.4.0"})
    assert get(client, patient.user).json()["compatible"] is False


def test_an_expired_draft_is_gone_on_read_and_the_purge_deletes_the_rest(client, db, patient):
    put(client, patient.user)
    row = db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient.id).one()
    assert (row.expires_at - row.updated_at) == timedelta(days=30)
    row.expires_at = utcnow() - timedelta(seconds=1)
    db.commit()
    assert get(client, patient.user).status_code == 404
    assert db.query(FallGuardDraft).count() == 0
    # purge: one expired, one live
    other = make_patient(db)
    grant_fallguard_consent(db, other)
    put(client, patient.user)
    put(client, other.user)
    db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient.id).update({"expires_at": utcnow() - timedelta(days=1)})
    db.commit()
    assert fallguard_drafts.purge_expired(db) == 1
    assert [d.patient_id for d in db.query(FallGuardDraft).all()] == [other.id]


def test_saving_again_pushes_the_expiry_out(client, db, patient):
    put(client, patient.user)
    row = db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient.id).one()
    row.expires_at = utcnow() + timedelta(days=1)
    db.commit()
    put(client, patient.user)
    db.expire_all()
    assert db.query(FallGuardDraft).one().expires_at > utcnow() + timedelta(days=29)


def test_submitting_replaces_the_draft_and_a_failed_submit_keeps_it(client, db, patient):
    put(client, patient.user)
    bad = client.post("/api/v1/fallguard/submit", json={"answers": [{"question_id": "A1", "answer": 99}], "date_of_birth": "1950-01-31"},
                      headers=auth_headers(patient.user))
    assert bad.status_code == 422 and get(client, patient.user).status_code == 200  # the retry still has its draft
    ok = client.post("/api/v1/fallguard/submit", json={"answers": LOW_ANSWERS, "date_of_birth": "1950-01-31"},
                     headers=auth_headers(patient.user))
    assert ok.status_code == 200, ok.text
    assert get(client, patient.user).status_code == 404
    assert db.query(FallGuardAssessment).filter(FallGuardAssessment.patient_id == patient.id).count() == 1


def test_erasing_the_account_deletes_the_draft(db, patient):
    from app.services.account_erasure import AccountErasureService
    fallguard_drafts.save_draft(db, patient.id, questionnaire_version=VERSION, date_of_birth=None, answers=[], step=None, trail=[])
    assert db.query(FallGuardDraft).count() == 1
    AccountErasureService(db).erase(patient.user_id)
    db.commit()
    assert db.query(FallGuardDraft).count() == 0


def test_the_log_has_a_count_and_no_answers(client, patient, caplog):
    with caplog.at_level(logging.INFO):
        put(client, patient.user)
    text = " ".join(r.getMessage() for r in caplog.records if "draft" in r.getMessage())
    assert "answers=4" in text and "DIABETES" not in text and "1950" not in text and str(patient.id) not in text


def test_two_first_saves_at_once_end_with_one_draft_and_no_500(db, patient):
    import threading
    from app.db.session import SessionLocal

    pid, barrier, results = patient.id, threading.Barrier(2), [None, None]

    def run(i):
        s = SessionLocal()
        try:
            barrier.wait()
            fallguard_drafts.save_draft(s, pid, questionnaire_version=VERSION, date_of_birth=None,
                                        answers=[{"question_id": "A1", "answer": i}], step=None, trail=[])
            results[i] = "ok"
        except Exception as exc:  # noqa: BLE001 - the outcome is what the test inspects
            results[i] = exc
        finally:
            s.close()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results == ["ok", "ok"], results
    db.expire_all()
    assert db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == pid).count() == 1
