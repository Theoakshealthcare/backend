"""The FallGuard tier override (handover PDF rule 14, SR-9): who may, for which patient, in which direction, what is stored and who sees it.

Pins the owner's decisions of 2026-12-01: an approved nurse, physiotherapist or doctor with a verified licence AND the admin-set
``fallguard_trained`` flag; only for a patient they have a current or upcoming (48 h) booking with who has an active SHARING consent;
a tier may be raised or lowered only down to the safety gate's floor; the note is sealed, 500 characters, never shown to the patient;
the patient sees "Reviewed by your clinician" and is pushed; every review and every clinician read is audited; a second review
supersedes the first and nothing is deleted.
"""

import json
import uuid
from datetime import date, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.clock import utcnow
from app.core.config import settings
from app.core.security import decrypt
from app.db.models.booking import Booking, BookingStatus
from app.db.models.caregiver import CaregiverDocument, CaregiverSkill
from app.db.models.fallguard import FallGuardAssessment, FallGuardAuditLog, FallGuardConsent, FallGuardOverride
from app.db.models.notification import Notification
from app.db.models.push_token import PushToken
from app.services import fallguard as fallguard_service
from app.services import fallguard_override, fallguard_pdf
from app.services import fallguard_recommendations as recommendations
from app.services.fallguard_errors import FallGuardSubmissionError
from app.tests.factories import auth_headers, grant_fallguard_consent, make_admin, make_booking, make_caregiver, make_patient
from app.tests.fakes import expo  # noqa: F401  (fixture)
from app.tests.test_fallguard_submit import APPENDIX_A_ANSWERS, TODAY

API = "/api/v1/fallguard"
NOTE = "Fell in the bathroom on Sunday; daughter confirms. Walks with a frame."


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.setattr(fallguard_service, "assessment_date", lambda: TODAY)


@pytest.fixture
def patient(db):
    p = make_patient(db, full_name="Ada Okafor", date_of_birth=date(1946, 5, 20))
    grant_fallguard_consent(db, p, "SERVICE", "SHARING")
    db.add(PushToken(user_id=p.user_id, token=f"ExponentPushToken[{uuid.uuid4().hex}]", platform="ios"))
    db.commit()
    return p


def make_result(db, patient, *, gate="LOW", score="LOW", final=None, eligible=True) -> FallGuardAssessment:
    """A stored v2.0 result with chosen tiers (a real submit gives whatever the answers score to)."""
    rank = ["LOW", "INTERMEDIATE", "HIGH"]
    final = final or max(gate, score, key=rank.index)
    a = FallGuardAssessment(
        patient_id=patient.id, total_score=4, questionnaire_version="2.0", algorithm_version="2.0", content_version="2.0",
        eligible=eligible, gate_tier=gate if eligible else None, score_tier=score if eligible else None,
        final_tier=final if eligible else None, urgent=False, incomplete=False)
    a.answers_json = {"part_a": {}, "part_b": {}, "part_c": {}, "red_flags": {}}
    a.result_json = {"scoring": {"eligible": eligible, "gate_tier": gate, "score_tier": score, "final_tier": final if eligible else None,
                                 "gate_reasons": [], "top_factors": [], "unknown_items": [], "urgent": False, "score": 4,
                                 "part_b_points": {f"B{n}": 0 for n in range(1, 20)}, "prompt_attention": False, "consequence_flag": False},
                     "recommendations": recommendations.split_top(recommendations.applicable(
                         {}, {"eligible": eligible, "final_tier": final, "score": 4, "prompt_attention": False, "consequence_flag": False,
                              "part_b_points": {f"B{n}": 0 for n in range(1, 20)}, "unknown_items": []}))}
    db.add(a)
    db.commit()
    return a


def make_clinician(db, *, role="nurse", trained=True, licence="verified", expires=None, status="approved", skills=None):
    cg = make_caregiver(db, approved=status == "approved", fallguard_trained=trained, profile_status=status)
    for r in (skills if skills is not None else [role]):
        db.add(CaregiverSkill(caregiver_id=cg.id, service_type=r))
    if licence:
        db.add(CaregiverDocument(caregiver_id=cg.id, document_type="license", document_name="licence.pdf", file_path="x/y.pdf",
                                 verification_status=licence, service_type=role, expires_on=expires))
    db.add(PushToken(user_id=cg.user_id, token=f"ExponentPushToken[{uuid.uuid4().hex}]", platform="android"))
    db.commit()
    return cg


def visit(db, patient, cg, *, starts_in=timedelta(hours=5), status=BookingStatus.ACCEPTED, **extra):
    start = utcnow() + starts_in
    return make_booking(db, patient, cg, status=status, scheduled_date=start, scheduled_end_date=start + timedelta(hours=2), **extra)


def post(client, user, assessment_id, **body):
    return client.post(f"{API}/assessments/{assessment_id}/override", json=body, headers=auth_headers(user))


def good(**over):
    return {"new_tier": "HIGH", "reason_code": "RECENT_FALL_NOT_CAPTURED", "note": NOTE, **over}


@pytest.fixture
def setup(db, patient):
    cg = make_clinician(db)
    visit(db, patient, cg)
    return patient, cg, make_result(db, patient, gate="LOW", score="LOW")


def rows(db):
    db.expire_all()
    return db.query(FallGuardOverride).order_by(FallGuardOverride.seq).all()


def audit(db):
    db.expire_all()
    return [(a.action, a.actor_role, a.object_type, str(a.object_id)) for a in db.query(FallGuardAuditLog).order_by(FallGuardAuditLog.id)]


# --- who may review ---------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("kwargs,reason", [
    (dict(trained=False), "not_trained"),
    (dict(skills=["caregiver"], role="caregiver"), "not_a_clinician"),
    (dict(skills=[]), "not_a_clinician"),
    (dict(licence="pending"), "licence_not_verified"),
    (dict(licence="rejected"), "licence_not_verified"),
    (dict(licence=None), "licence_not_verified"),
    (dict(expires=date(2020, 1, 1)), "licence_not_verified"),
    (dict(status="under_review"), "not_approved"),
    (dict(status="suspended"), "not_approved"),
])
def test_only_an_approved_trained_clinician_with_a_verified_licence_may_review(client, db, patient, kwargs, reason):
    cg = make_clinician(db, **kwargs)
    visit(db, patient, cg)
    a = make_result(db, patient)
    me = client.get(f"{API}/clinician/me", headers=auth_headers(cg.user)).json()
    assert me["eligible"] is False and me["reason"] == reason and me["message"]
    r = post(client, cg.user, a.id, **good())
    assert r.status_code == 403, r.text
    assert r.json()["detail"]["code"] == "fallguard_clinician_not_eligible" and r.json()["detail"]["fields"]["reason"] == reason
    assert rows(db) == []
    assert client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(cg.user)).status_code == 403


@pytest.mark.parametrize("role", ["nurse", "physiotherapist", "doctor"])
def test_each_clinical_role_may_review(client, db, patient, role):
    cg = make_clinician(db, role=role)
    visit(db, patient, cg)
    a = make_result(db, patient)
    me = client.get(f"{API}/clinician/me", headers=auth_headers(cg.user)).json()
    assert me["eligible"] is True and me["role"] == role and me["fallguard_trained"] is True
    assert post(client, cg.user, a.id, **good()).status_code == 201
    assert audit(db)[-1][1] == {"nurse": "NURSE", "physiotherapist": "PHYSIO", "doctor": "DOCTOR"}[role]


def test_a_licence_for_another_role_does_not_count(client, db, patient):
    cg = make_clinician(db, role="nurse", skills=["doctor"])  # granted doctor, licence document is for nurse
    me = client.get(f"{API}/clinician/me", headers=auth_headers(cg.user)).json()
    assert me["eligible"] is False and me["reason"] == "licence_not_verified"


def test_a_patient_account_and_a_signed_out_caller_are_refused(client, db, setup):
    patient, cg, a = setup
    assert post(client, patient.user, a.id, **good()).status_code == 403
    assert client.post(f"{API}/assessments/{a.id}/override", json=good()).status_code == 401
    assert client.get(f"{API}/clinician/me").status_code == 401
    assert client.get(f"{API}/clinician/me", headers=auth_headers(patient.user)).status_code == 403


# --- which patient ----------------------------------------------------------------------------------------------------------

def test_a_booking_with_the_client_inside_48_hours_is_needed_and_everything_else_is_the_same_404(client, db, patient):
    cg = make_clinician(db)
    a = make_result(db, patient)
    unknown = post(client, cg.user, uuid.uuid4(), **good())
    no_booking = post(client, cg.user, a.id, **good())
    assert unknown.status_code == no_booking.status_code == 404
    assert unknown.json() == no_booking.json() and unknown.json()["detail"]["code"] == "fallguard_patient_not_available"
    for starts_in, status in [(timedelta(hours=60), BookingStatus.ACCEPTED), (timedelta(hours=5), BookingStatus.PENDING),
                              (timedelta(hours=5), BookingStatus.CANCELLED), (timedelta(hours=-30), BookingStatus.COMPLETED)]:
        visit(db, patient, cg, starts_in=starts_in, status=status)
    assert post(client, cg.user, a.id, **good()).status_code == 404
    assert client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(cg.user)).status_code == 404
    assert client.get(f"{API}/clinician/patients/{uuid.uuid4()}/latest", headers=auth_headers(cg.user)).status_code == 404
    assert rows(db) == []


def test_another_clinicians_booking_or_a_visit_for_a_relative_does_not_count(client, db, patient):
    mine, other = make_clinician(db), make_clinician(db)
    visit(db, patient, other)
    visit(db, patient, mine, booking_for="my mother")
    a = make_result(db, patient)
    assert post(client, mine.user, a.id, **good()).status_code == 404


def test_a_visit_left_in_progress_long_ago_no_longer_opens_the_result(client, db, patient):
    cg = make_clinician(db)
    visit(db, patient, cg, starts_in=timedelta(days=-3), status=BookingStatus.IN_PROGRESS)  # a visit nobody ever closed
    visit(db, patient, cg, starts_in=timedelta(days=-2), status=BookingStatus.EN_ROUTE)
    a = make_result(db, patient)
    assert post(client, cg.user, a.id, **good()).status_code == 404
    visit(db, patient, cg, starts_in=timedelta(hours=-5), status=BookingStatus.IN_PROGRESS)  # ended 3 hours ago: within the grace
    assert post(client, cg.user, a.id, **good()).status_code == 201


@pytest.mark.parametrize("starts_in,status", [
    (timedelta(hours=40), BookingStatus.ACCEPTED), (timedelta(hours=-1), BookingStatus.IN_PROGRESS),
    (timedelta(hours=-1), BookingStatus.EN_ROUTE), (timedelta(minutes=-30), BookingStatus.ACCEPTED)])
def test_a_current_or_upcoming_visit_counts(client, db, patient, starts_in, status):
    cg = make_clinician(db)
    visit(db, patient, cg, starts_in=starts_in, status=status)
    assert post(client, cg.user, make_result(db, patient).id, **good()).status_code == 201


@pytest.mark.parametrize("setup_consent,reason", [("none", "missing"), ("withdrawn", "withdrawn"), ("outdated", "outdated")])
def test_without_an_active_sharing_consent_nothing_is_read_or_written(client, db, setup_consent, reason):
    p = make_patient(db)
    grant_fallguard_consent(db, p, "SERVICE")
    if setup_consent == "withdrawn":
        grant_fallguard_consent(db, p, "SHARING")
        db.add(FallGuardConsent(patient_id=p.id, consent_type="SHARING", granted=False, text_version="x", given_by_role="CLIENT"))
    elif setup_consent == "outdated":
        db.add(FallGuardConsent(patient_id=p.id, consent_type="SHARING", granted=True, text_version="old", given_by_role="CLIENT"))
    db.commit()
    cg = make_clinician(db)
    visit(db, p, cg)
    a = make_result(db, p)
    for r in (post(client, cg.user, a.id, **good()), client.get(f"{API}/clinician/patients/{p.id}/latest", headers=auth_headers(cg.user))):
        assert r.status_code == 403, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "fallguard_consent_required" and detail["fields"] == {
            "consent_type": "SHARING", "reason": reason, "text_version": detail["fields"]["text_version"]}
    assert rows(db) == [] and audit(db) == []


def test_the_sharing_guard_lives_in_the_service_so_no_caller_can_skip_it(db):
    p = make_patient(db)
    grant_fallguard_consent(db, p, "SERVICE")  # SERVICE alone is not SHARING
    cg = make_clinician(db)
    visit(db, p, cg)
    a = make_result(db, p)
    with pytest.raises(FallGuardSubmissionError) as err:
        fallguard_override.apply_override(db, cg.user, a.id, **{k: v for k, v in good().items()})
    assert err.value.code == "fallguard_consent_required" and err.value.http_status == 403


# --- what a review does -----------------------------------------------------------------------------------------------------

def test_raising_the_tier_stores_a_sealed_note_audits_it_and_tells_the_patient(client, db, expo, setup):  # noqa: F811
    patient, cg, a = setup
    r = post(client, cg.user, a.id, **good())
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["replayed"] is False and body["original_tier"] == "LOW" and body["shown_tier"] == "HIGH"
    assert body["override"]["tier"] == "HIGH" and body["override"]["previous_tier"] == "LOW"
    assert body["override"]["reason_code"] == "RECENT_FALL_NOT_CAPTURED" and body["override"]["note"] == NOTE
    assert body["override"]["clinician"]["role"] == "nurse" and body["override"]["current"] is True
    [row] = rows(db)
    assert row.lowered_below_gate is False and row.clinician_id == cg.user_id and row.patient_id == patient.id
    assert row.original_tier == "LOW" and row.gate_tier == "LOW"
    assert row.note_encrypted and NOTE not in row.note_encrypted and decrypt(row.note_encrypted) == NOTE
    assert audit(db) == [("TIER_OVERRIDDEN", "NURSE", "assessment", str(a.id))]
    assert db.query(FallGuardAuditLog).one().subject_id == patient.id
    # the stored result is untouched (SR-8)
    db.refresh(a)
    assert a.final_tier == "LOW" and a.result_json["scoring"]["final_tier"] == "LOW"
    # the patient is pushed (generic text) and has a feed row that opens the result
    assert len(expo.messages) == 1
    msg = expo.messages[0]
    assert msg["to"].startswith("ExponentPushToken") and msg["body"] == fallguard_override.PUSH_BODY
    assert msg["data"]["type"] == "fallguard_result_reviewed" and msg["data"]["assessment_id"] == str(a.id)
    pushed = (msg["title"] + " " + msg["body"]).lower()  # the lock screen: no tier, no health word, nothing from the note
    assert not any(w in pushed for w in ("high", "low", "tier", "fall", "risk", NOTE.lower()[:12]))
    assert set(msg["data"]) == {"type", "target", "assessment_id", "notification_id"}
    [note] = db.query(Notification).filter(Notification.user_id == patient.user_id).all()
    assert note.type == "fallguard_result_reviewed" and note.data == {"target": "fallguard_result", "assessment_id": str(a.id)}


def test_the_patient_sees_the_label_and_both_tiers_but_never_the_note_the_reason_or_who(client, db, setup):
    patient, cg, a = setup
    post(client, cg.user, a.id, **good())
    for r in (client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)),
              client.get(f"{API}/history", headers=auth_headers(patient.user))):
        assert r.status_code == 200, r.text
        item = r.json() if isinstance(r.json(), dict) else r.json()[0]
        assert item["result"]["final_tier"] == "LOW"  # the stored original is unchanged
        o = item["result"]["overridden"]
        assert o["label"] == "Reviewed by your clinician" and o["tier"] == "HIGH" and o["original_tier"] == "LOW" and o["reviewed_at"]
        assert set(o) == {"label", "tier", "original_tier", "reviewed_at"}
        seen = r.text
        assert NOTE not in seen and "RECENT_FALL" not in seen and str(cg.user_id) not in seen and str(cg.id) not in seen


def test_the_recommendations_follow_the_shown_tier_not_the_original(client, db, setup):
    patient, cg, a = setup
    before = client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)).json()["recommendations"]
    assert [r["id"] for r in before["all"]] == ["REC-LOW"]
    post(client, cg.user, a.id, **good())
    after = client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)).json()["recommendations"]
    ids = [r["id"] for r in after["all"]]
    assert "REC-LOW" not in ids and "REC-CLINICAL" in ids and "REC-EXERCISE" in ids  # what a HIGH gets, not what a LOW got
    assert client.get(f"{API}/history", headers=auth_headers(patient.user)).json()[0]["recommendations"] == after
    db.refresh(a)
    assert [r["id"] for r in a.result_json["recommendations"]["all"]] == ["REC-LOW"]  # the stored record is unchanged


def test_an_unreviewed_result_says_overridden_null(client, db, patient):
    a = make_result(db, patient)
    assert client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)).json()["result"]["overridden"] is None


def test_a_second_review_supersedes_the_first_and_nothing_is_deleted(client, db, setup):
    patient, cg, a = setup
    other = make_clinician(db, role="doctor")
    visit(db, patient, other)
    assert post(client, cg.user, a.id, **good(new_tier="HIGH")).status_code == 201
    r = post(client, other.user, a.id, **good(new_tier="INTERMEDIATE", reason_code="SCORE_OVERSTATED_RISK", note="Walks well on my test."))
    assert r.status_code == 201, r.text
    assert r.json()["override"]["previous_tier"] == "HIGH" and r.json()["original_tier"] == "LOW"
    first, second = rows(db)
    assert (first.new_tier, second.new_tier, second.previous_tier, second.original_tier) == ("HIGH", "INTERMEDIATE", "HIGH", "LOW")
    assert first.id != second.id and first.seq < second.seq
    shown = client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)).json()["result"]["overridden"]
    assert shown["tier"] == "INTERMEDIATE" and shown["original_tier"] == "LOW"
    latest = client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(other.user)).json()
    assert [(o["tier"], o["current"]) for o in latest["overrides"]] == [("INTERMEDIATE", True), ("HIGH", False)]  # newest first
    assert latest["original_tier"] == "LOW" and latest["shown_tier"] == "INTERMEDIATE"
    assert [x[0] for x in audit(db)] == ["TIER_OVERRIDDEN", "TIER_OVERRIDDEN", "RESULT_VIEWED_BY_CLINICIAN"]


def test_an_identical_retry_by_the_same_clinician_changes_and_sends_nothing(client, db, expo, setup):  # noqa: F811
    _, cg, a = setup
    assert post(client, cg.user, a.id, **good()).status_code == 201
    again = post(client, cg.user, a.id, **good())
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert len(rows(db)) == 1 and len(expo.messages) == 1 and len(audit(db)) == 1


def test_saying_the_tier_already_shown_is_refused(client, db, setup):
    _, cg, a = setup
    r = post(client, cg.user, a.id, **good(new_tier="LOW"))
    assert r.status_code == 422 and r.json()["detail"]["code"] == "fallguard_override_no_change" and rows(db) == []


# --- direction: never below the safety gate's floor -------------------------------------------------------------------------

@pytest.mark.parametrize("gate,score,final,new,allowed", [
    ("HIGH", "HIGH", "HIGH", "INTERMEDIATE", False),
    ("HIGH", "LOW", "HIGH", "LOW", False),
    ("INTERMEDIATE", "HIGH", "HIGH", "LOW", False),
    ("INTERMEDIATE", "HIGH", "HIGH", "INTERMEDIATE", True),   # lowered, but only down to the floor
    ("LOW", "HIGH", "HIGH", "LOW", True),
    ("LOW", "LOW", "LOW", "INTERMEDIATE", True),
    ("INTERMEDIATE", "INTERMEDIATE", "INTERMEDIATE", "HIGH", True),
])
def test_a_clinician_may_raise_or_lower_only_down_to_the_gate_floor(client, db, patient, gate, score, final, new, allowed):
    cg = make_clinician(db)
    visit(db, patient, cg)
    a = make_result(db, patient, gate=gate, score=score, final=final)
    r = post(client, cg.user, a.id, **good(new_tier=new, reason_code="SCORE_OVERSTATED_RISK"))
    if allowed:
        assert r.status_code == 201, r.text
        assert [x.lowered_below_gate for x in rows(db)] == [False]
    else:
        assert r.status_code == 422, r.text
        detail = r.json()["detail"]
        assert detail["code"] == "fallguard_override_below_gate" and detail["fields"]["lowest_allowed_tier"] == gate
        assert rows(db) == [] and audit(db) == []


def test_lowered_below_gate_is_never_true_and_the_table_refuses_it(db, setup):
    patient, cg, a = setup
    with pytest.raises(IntegrityError):
        db.add(FallGuardOverride(assessment_id=a.id, patient_id=patient.id, clinician_id=cg.user_id, clinician_role="nurse",
                                 original_tier="LOW", previous_tier="LOW", gate_tier="LOW", new_tier="HIGH",
                                 reason_code="OTHER", lowered_below_gate=True, created_at=utcnow()))
        db.commit()
    db.rollback()


def test_a_result_with_no_tier_cannot_be_reviewed(client, db, patient):
    cg = make_clinician(db)
    visit(db, patient, cg)
    a = make_result(db, patient, eligible=False)  # under 60: no tier
    r = post(client, cg.user, a.id, **good())
    assert r.status_code == 422 and r.json()["detail"]["code"] == "fallguard_not_overridable"
    latest = client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(cg.user)).json()
    assert latest["can_override"] is False and latest["original_tier"] is None


# --- the request -----------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("body,code", [
    (good(new_tier="SEVERE"), "fallguard_invalid_tier"), (good(new_tier=None), "fallguard_invalid_tier"),
    (good(reason_code="BECAUSE"), "fallguard_invalid_reason"), (good(reason_code=None), "fallguard_invalid_reason"),
    (good(note=""), "fallguard_note_required"), (good(note="   \n "), "fallguard_note_required"), (good(note=None), "fallguard_note_required"),
    (good(note="x" * 501), "fallguard_note_too_long"),
])
def test_the_request_is_checked_with_stable_codes(client, db, setup, body, code):
    _, cg, a = setup
    r = post(client, cg.user, a.id, **body)
    assert r.status_code == 422 and r.json()["detail"]["code"] == code, r.text
    assert rows(db) == []


def test_a_note_of_exactly_500_characters_is_accepted_and_trimmed(client, db, setup):
    _, cg, a = setup
    assert post(client, cg.user, a.id, **good(note="  " + "y" * 500 + "  ")).status_code == 201
    assert decrypt(rows(db)[0].note_encrypted) == "y" * 500


def test_all_seven_reason_codes_are_accepted(client, db, patient):
    cg = make_clinician(db)
    visit(db, patient, cg)
    for code in ["RECENT_FALL_NOT_CAPTURED", "COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS", "INFORMANT_DISAGREES", "SCORE_UNDERSTATED_RISK",
                 "SCORE_OVERSTATED_RISK", "OBJECTIVE_TEST_FINDINGS", "OTHER"]:
        a = make_result(db, patient)
        assert post(client, cg.user, a.id, **good(reason_code=code)).status_code == 201, code


def test_the_rate_limit_is_per_assessment_and_per_clinician(client, db, patient, monkeypatch):
    monkeypatch.setattr(settings, "FALLGUARD_OVERRIDE_MAX_PER_ASSESSMENT_PER_HOUR", 2)
    monkeypatch.setattr(settings, "FALLGUARD_OVERRIDE_MAX_PER_CLINICIAN_PER_HOUR", 3)
    cg = make_clinician(db)
    visit(db, patient, cg)
    a = make_result(db, patient)
    assert post(client, cg.user, a.id, **good(new_tier="HIGH")).status_code == 201
    assert post(client, cg.user, a.id, **good(new_tier="INTERMEDIATE")).status_code == 201
    r = post(client, cg.user, a.id, **good(new_tier="HIGH", note="Again."))
    assert r.status_code == 429 and r.json()["detail"]["code"] == "fallguard_override_rate_limited" and r.headers["retry-after"] == "3600"
    b = make_result(db, patient)  # a newer result: only the clinician's total counts now
    assert post(client, cg.user, b.id, **good()).status_code == 201
    c = make_result(db, patient)
    assert post(client, cg.user, c.id, **good()).status_code == 429
    assert len(rows(db)) == 3


def test_a_retry_with_the_same_key_returns_the_first_review_even_after_someone_else_reviewed(client, db, setup):
    patient, cg, a = setup
    other = make_clinician(db, role="doctor")
    visit(db, patient, other)
    key = {"Idempotency-Key": "retry-key-0001"}
    first = client.post(f"{API}/assessments/{a.id}/override", json=good(), headers={**auth_headers(cg.user), **key})
    assert first.status_code == 201
    assert post(client, other.user, a.id, **good(new_tier="INTERMEDIATE", reason_code="OTHER", note="Walks well.")).status_code == 201
    again = client.post(f"{API}/assessments/{a.id}/override", json=good(), headers={**auth_headers(cg.user), **key})
    assert again.status_code == 200 and again.json()["replayed"] is True and again.json()["override"]["id"] == first.json()["override"]["id"]
    assert [r.new_tier for r in rows(db)] == ["HIGH", "INTERMEDIATE"]  # the doctor's review was not undone
    assert again.json()["override"]["current"] is False and again.json()["shown_tier"] == "INTERMEDIATE"  # what the patient sees now
    different = client.post(f"{API}/assessments/{a.id}/override", json=good(new_tier="LOW"), headers={**auth_headers(cg.user), **key})
    assert different.status_code == 409 and different.json()["detail"]["code"] == "idempotency_key_reused"
    bad = client.post(f"{API}/assessments/{a.id}/override", json=good(), headers={**auth_headers(cg.user), "Idempotency-Key": "x"})
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "fallguard_invalid_idempotency_key"


def test_a_retry_after_the_patients_data_was_erased_is_still_a_replay(client, db, setup):
    patient, cg, a = setup
    key = {"Idempotency-Key": "retry-key-0002"}
    assert client.post(f"{API}/assessments/{a.id}/override", json=good(), headers={**auth_headers(cg.user), **key}).status_code == 201
    db.execute(text("UPDATE fg_override SET note_encrypted = NULL"))  # what erasure does to the note
    db.commit()
    again = client.post(f"{API}/assessments/{a.id}/override", json=good(), headers={**auth_headers(cg.user), **key})
    assert again.status_code == 200 and again.json()["replayed"] is True
    other = client.post(f"{API}/assessments/{a.id}/override", json=good(new_tier="INTERMEDIATE"), headers={**auth_headers(cg.user), **key})
    assert other.status_code == 409


def test_only_the_clients_newest_result_can_be_reviewed(client, db, patient):
    cg = make_clinician(db)
    visit(db, patient, cg)
    old = make_result(db, patient)
    new = make_result(db, patient)
    r = post(client, cg.user, old.id, **good())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "fallguard_not_latest" and rows(db) == []
    assert post(client, cg.user, new.id, **good()).status_code == 201


def test_ai_text_written_for_the_original_tier_is_not_shown_beside_a_reviewed_one(client, db, setup):
    patient, cg, a = setup
    a.ai_summary, a.ai_recommendations = "AI summary for the low tier", ["AI advice"]
    db.commit()
    seen = client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)).json()
    assert seen["ai_summary"] == "AI summary for the low tier" and seen["ai_review_status"] == "PENDING_CLINICIAN_REVIEW"
    post(client, cg.user, a.id, **good())
    seen = client.get(f"{API}/assessments/{a.id}/result", headers=auth_headers(patient.user)).json()
    assert seen["ai_summary"] is None and seen["ai_recommendations"] is None and seen["ai_review_status"] is None


# --- what the clinician reads -----------------------------------------------------------------------------------------------

def test_the_clinicians_view_has_the_tier_the_floor_the_reasons_and_no_answers_and_the_read_is_audited(client, db, setup):
    patient, cg, a = setup
    r = client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(cg.user))
    assert r.status_code == 200, r.text
    v = r.json()
    assert v["assessment_id"] == str(a.id) and v["patient"] == {"id": str(patient.id), "name": "Ada Okafor"}
    assert (v["can_override"], v["original_tier"], v["shown_tier"], v["lowest_allowed_tier"]) == (True, "LOW", "LOW", "LOW")
    assert v["overrides"] == [] and v["note_max_chars"] == 500 and v["tiers"] == ["LOW", "INTERMEDIATE", "HIGH"]
    assert [x["code"] for x in v["reasons"]] == list(fallguard_override.REASON_LABELS) and all(x["label"] for x in v["reasons"])
    assert set(v) == {"assessment_id", "patient", "assessed_at", "can_override", "original_tier", "shown_tier", "gate_tier",
                      "lowest_allowed_tier", "urgent", "provisional", "why", "overrides", "reasons", "tiers", "note_max_chars", "score"}
    assert v["score"] == 4  # SP-07: the stored number, for the clinician only (the patient app shows the tier alone)
    assert audit(db) == [("RESULT_VIEWED_BY_CLINICIAN", "NURSE", "assessment", str(a.id))]


def test_the_clinician_sees_the_note_and_who_wrote_it(client, db, setup):
    patient, cg, a = setup
    post(client, cg.user, a.id, **good())
    v = client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(cg.user)).json()
    [o] = v["overrides"]
    assert o["note"] == NOTE and o["clinician"] == {"name": cg.full_name, "role": "nurse"} and o["reason"]


def test_a_client_who_never_did_a_check_has_nothing_to_show(client, db, patient):
    cg = make_clinician(db)
    visit(db, patient, cg)
    r = client.get(f"{API}/clinician/patients/{patient.id}/latest", headers=auth_headers(cg.user))
    assert r.status_code == 404 and r.json()["detail"]["code"] == "fallguard_no_assessment"


def test_an_admin_with_clinical_read_sees_the_reviews_with_notes_and_the_read_is_audited(client, db, setup):
    patient, cg, a = setup
    post(client, cg.user, a.id, **good())
    reviewer = make_admin(db, roles=("clinical_reviewer",), password=None)
    r = client.get(f"{API}/admin/assessments/{a.id}/overrides", headers=auth_headers(reviewer))
    assert r.status_code == 200, r.text
    assert r.json()["overrides"][0]["note"] == NOTE and r.json()["shown_tier"] == "HIGH"
    assert audit(db)[-1] == ("OVERRIDES_READ_BY_ADMIN", "ADMIN", "assessment", str(a.id))
    finance = make_admin(db, roles=("finance",), password=None)
    assert client.get(f"{API}/admin/assessments/{a.id}/overrides", headers=auth_headers(finance)).status_code == 403
    assert client.get(f"{API}/admin/assessments/{uuid.uuid4()}/overrides", headers=auth_headers(reviewer)).status_code == 404


# --- append-only, sealed, rotated, erased -----------------------------------------------------------------------------------

def test_a_review_cannot_be_changed_or_deleted_by_the_orm_or_by_sql(client, db, setup):
    _, cg, a = setup
    post(client, cg.user, a.id, **good())
    row = rows(db)[0]
    row.new_tier = "LOW"
    with pytest.raises(RuntimeError, match="append-only"):
        db.commit()
    db.rollback()
    db.delete(rows(db)[0])
    with pytest.raises(RuntimeError, match="append-only"):
        db.commit()
    db.rollback()
    for sql in ("UPDATE fg_override SET new_tier = 'LOW'", "UPDATE fg_override SET reason_code = 'OTHER'", "DELETE FROM fg_override"):
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text(sql))
        db.rollback()


def test_only_the_note_column_can_change_so_rotation_and_erasure_work(db, setup):
    patient, cg, a = setup
    fallguard_override.apply_override(db, cg.user, a.id, **good())
    from app.core.security import rotate_ciphertext

    before = rows(db)[0].note_encrypted
    db.execute(text("UPDATE fg_override SET note_encrypted = :v"), {"v": rotate_ciphertext(before)})
    db.commit()
    assert rows(db)[0].note == NOTE
    db.execute(text("UPDATE fg_override SET note_encrypted = NULL"))
    db.commit()
    assert rows(db)[0].note is None and rows(db)[0].new_tier == "HIGH"


def test_the_note_is_in_the_key_rotation_script():
    from scripts.reencrypt_health_data import COLUMNS

    assert any(c.table == "fg_override" and c.column == "note_encrypted" and not c.plaintext_fallback for c in COLUMNS)


def test_erasing_the_patient_wipes_the_note_and_keeps_the_review(db, setup):
    from app.services.account_erasure import AccountErasureService

    patient, cg, a = setup
    fallguard_override.apply_override(db, cg.user, a.id, **good())
    db.query(Booking).filter(Booking.patient_id == patient.id).update({"status": BookingStatus.COMPLETED})  # an open paid visit blocks erasure
    db.commit()
    AccountErasureService(db).erase(patient.user_id)
    db.commit()
    [row] = rows(db)
    assert row.note_encrypted is None and row.new_tier == "HIGH" and row.reason_code == "RECENT_FALL_NOT_CAPTURED"


# --- the PDF prints both tiers ----------------------------------------------------------------------------------------------

def test_the_pdf_prints_the_reviewed_tier_and_the_original_and_never_the_note(client, db, patient):
    made = client.post(f"{API}/submit", json={"answers": APPENDIX_A_ANSWERS}, headers=auth_headers(patient.user)).json()
    a = db.get(FallGuardAssessment, made["id"])
    cg = make_clinician(db)
    visit(db, patient, cg)
    original, floor = a.final_tier, a.gate_tier
    new = next(t for t in ("LOW", "INTERMEDIATE", "HIGH") if t != original and fallguard_override.RANK[t] >= fallguard_override.RANK[floor])
    assert post(client, cg.user, a.id, **good(new_tier=new)).status_code == 201
    assert client.get(f"{API}/assessments/{a.id}/pdf", headers=auth_headers(patient.user)).status_code == 200
    db.expire_all()
    a = db.get(FallGuardAssessment, a.id)
    stored = a.result_json
    blocks = fallguard_pdf.build_document(
        name="Ada Placeholder", created_at=a.created_at, answers=a.answers_json, result=stored["scoring"],
        recommendations=stored["recommendations"], questionnaire_version=a.questionnaire_version, algorithm_version=a.algorithm_version,
        content_version=a.content_version, override=fallguard_override.overridden_view(fallguard_override.effective_override(a)))
    flat = json.dumps(blocks)
    assert "Reviewed by your clinician" in flat and "Original result" in flat and "Reviewed on" in flat
    assert fallguard_pdf.TIER_LABELS[new] in flat and fallguard_pdf.TIER_LABELS[original] in flat
    assert NOTE not in flat and "RECENT_FALL" not in flat
    # an unreviewed result prints no review lines
    plain = json.dumps(fallguard_pdf.build_document(
        name="Ada Placeholder", created_at=a.created_at, answers=a.answers_json, result=stored["scoring"],
        recommendations=stored["recommendations"], questionnaire_version="x", algorithm_version="x", content_version="x"))
    assert "Reviewed by your clinician" not in plain and "Original result" not in plain
