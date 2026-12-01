"""GET /fallguard/assessments/{id}/pdf: the result summary (handover PDF sections 8 and 17), generated now, never stored, audited."""

import re
import shutil
import subprocess
import tempfile
from datetime import date, datetime
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.db.models.fallguard import FallGuardAssessment, FallGuardAuditLog
from app.services import fallguard as fallguard_service
from app.services import fallguard_pdf
from app.tests.factories import auth_headers, grant_fallguard_consent, make_caregiver, make_patient
from app.tests.test_fallguard_recommendations import PDF_BANNED_PATTERNS
from app.tests.test_fallguard_submit import APPENDIX_A_ANSWERS, LOW_ANSWERS, TODAY

API = "/api/v1/fallguard"


@pytest.fixture(autouse=True)
def fixed_day(monkeypatch):
    monkeypatch.setattr(fallguard_service, "assessment_date", lambda: TODAY)


@pytest.fixture
def patient(db):
    p = make_patient(db, full_name="Adébáyọ̀ Ọlá Ṣodipo", date_of_birth=date(1946, 5, 20))
    grant_fallguard_consent(db, p)
    return p


def submit(client, user, answers):
    r = client.post(f"{API}/submit", json={"answers": answers}, headers=auth_headers(user))
    assert r.status_code == 200, r.text
    return r.json()


def pdf(client, user, aid):
    return client.get(f"{API}/assessments/{aid}/pdf", headers=auth_headers(user))


def blocks_for(db, assessment_id, name="Ada Placeholder"):
    a = db.query(FallGuardAssessment).filter(FallGuardAssessment.id == assessment_id).one()
    stored = a.result_json
    return fallguard_pdf.build_document(
        name=name, created_at=a.created_at, answers=a.answers_json, result=stored["scoring"], recommendations=stored["recommendations"],
        questionnaire_version=a.questionnaire_version, algorithm_version=a.algorithm_version, content_version=a.content_version)


def all_text(blocks):
    out = []
    for b in blocks:
        for part in b[1:]:
            if isinstance(part, str):
                out.append(part)
            elif isinstance(part, list):
                for item in part:
                    out += list(item) if isinstance(item, tuple) else [item]
    return "\n".join(out)


# --- the endpoint -------------------------------------------------------------------------------------------------------------------

def test_the_owner_downloads_a_real_pdf_that_is_not_cached_and_the_download_is_audited(client, db, patient):
    made = submit(client, patient.user, APPENDIX_A_ANSWERS)
    r = pdf(client, patient.user, made["id"])
    assert r.status_code == 200, r.text
    assert r.headers["content-type"] == "application/pdf" and r.content.startswith(b"%PDF-") and len(r.content) > 5000
    assert r.headers["cache-control"] == "no-store"
    assert re.fullmatch(r'attachment; filename="fallguard-result-\d{4}-\d{2}-\d{2}\.pdf"', r.headers["content-disposition"])
    rows = db.query(FallGuardAuditLog).all()
    assert [(x.action, x.object_type, x.object_id, x.actor_role) for x in rows] == [
        ("RESULT_PDF_EXPORTED", "assessment", made["id"], "CLIENT")]
    assert rows[0].actor_id == patient.user_id and rows[0].subject_id == patient.id
    pdf(client, patient.user, made["id"])
    assert db.query(FallGuardAuditLog).count() == 2  # every download is a row


def test_nothing_is_stored_the_pdf_is_made_each_time(client, db, patient):
    made = submit(client, patient.user, APPENDIX_A_ANSWERS)
    columns = {c.name for c in FallGuardAssessment.__table__.columns}
    assert not any("pdf" in c for c in columns)
    assert pdf(client, patient.user, made["id"]).status_code == 200


def test_another_patients_id_and_an_unknown_id_are_the_same_404_and_leave_no_audit_row(client, db, patient):
    made = submit(client, patient.user, LOW_ANSWERS)
    other = make_patient(db)
    r = pdf(client, other.user, made["id"])
    assert r.status_code == 404 and r.json()["detail"]["code"] == "fallguard_assessment_not_found"
    import uuid
    assert pdf(client, patient.user, uuid.uuid4()).json()["detail"] == r.json()["detail"]
    assert db.query(FallGuardAuditLog).count() == 0


def test_a_check_from_before_v2_has_no_summary(client, db, patient):
    old = FallGuardAssessment(patient_id=patient.id, total_score=7)
    db.add(old)
    db.commit()
    r = pdf(client, patient.user, old.id)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "fallguard_no_summary"
    assert db.query(FallGuardAuditLog).count() == 0


def test_only_the_patient_may_ask_and_a_bad_id_is_422(client, db, patient):
    made = submit(client, patient.user, LOW_ANSWERS)
    cg = make_caregiver(db)
    assert pdf(client, cg.user, made["id"]).status_code in (401, 403)
    assert client.get(f"{API}/assessments/{made['id']}/pdf").status_code in (401, 403)
    assert client.get(f"{API}/assessments/nope/pdf", headers=auth_headers(patient.user)).status_code == 422


def test_it_needs_no_consent_a_person_may_always_have_their_own_result(client, db, patient):
    from app.db.models.fallguard import FallGuardConsent
    made = submit(client, patient.user, LOW_ANSWERS)
    db.add(FallGuardConsent(patient_id=patient.id, consent_type="SERVICE", granted=False, text_version="x", given_by_role="CLIENT"))
    db.commit()
    assert pdf(client, patient.user, made["id"]).status_code == 200


def test_an_under_60_summary_prints_the_referral_and_no_tier(client, db):
    p = make_patient(db, date_of_birth=date(1990, 1, 1))
    grant_fallguard_consent(db, p)
    made = client.post(f"{API}/submit", json={"answers": LOW_ANSWERS, "date_of_birth": "1990-01-01"}, headers=auth_headers(p.user)).json()
    r = pdf(client, p.user, made["id"])
    assert r.status_code == 200
    text_ = all_text(blocks_for(db, made["id"]))
    assert "designed for people aged 60 and over" in text_
    assert not any(b[0] == "tier" for b in blocks_for(db, made["id"])) and not any(w in text_ for w in fallguard_pdf.TIER_LABELS.values())


# --- what the summary says ----------------------------------------------------------------------------------------------------------

def test_the_summary_holds_what_the_pdf_lists_and_nothing_more(client, db, patient):
    made = submit(client, patient.user, APPENDIX_A_ANSWERS + [{"question_id": "C7", "answer": ["ginger", "garlic"]}])
    blocks = blocks_for(db, made["id"], name="Ada Placeholder")
    text_ = all_text(blocks)
    kinds = [b[0] for b in blocks]
    assert kinds[:3] == ["title", "kv", "kv"] and ("kv", "Name", "Ada Placeholder") in blocks
    tier = made["result"]["final_tier"]
    assert ("tier", fallguard_pdf.TIER_LABELS[tier], fallguard_pdf.TIER_COLOURS[tier],
            fallguard_pdf.questionnaire.CONTENT["messages"][f"result.{tier.lower()}"]) in blocks  # the server's tier, the PDF's sentence
    for rec in made["recommendations"]["all"]:
        assert rec["text"] in text_  # ALL the recommendations, not only the top three
    assert any(q.startswith("In the last 12 months") for q, _ in dict(blocks[kinds.index("qa")][1]).items() and blocks[kinds.index("qa")][1])
    assert f"Questions {made['questionnaire_version']}, scoring {made['algorithm_version']}, content {made['content_version']}" in text_
    assert "cannot examine you or replace advice" in text_  # the disclaimer
    assert "1946" not in text_ and "ginger" not in text_ and "garlic" not in text_  # no date of birth, no free text
    assert "@" not in text_ and "+234" not in text_


def test_the_answers_are_the_questionnaires_own_words_and_unknown_is_said_plainly(client, db, patient):
    made = submit(client, patient.user, APPENDIX_A_ANSWERS[:7] + [{"question_id": "B2", "answer": "UNKNOWN"}, {"question_id": "B8", "answer": ["DIABETES", "ARTHRITIS"]}])
    qa = dict(next(b for b in blocks_for(db, made["id"]) if b[0] == "qa")[1])
    assert "I don't know" in qa.values()
    assert any(a == "Diabetes, Arthritis" or ("Diabetes" in a and "Arthritis" in a) for a in qa.values())


def test_urgent_and_provisional_and_prompt_attention_are_carried_with_the_pdfs_own_sentences(client, db, patient):
    urgent = submit(client, patient.user, LOW_ANSWERS + [{"question_id": "R3", "answer": True}])
    blocks = blocks_for(db, urgent["id"])
    assert blocks[3][0] == "alert" and "Please get medical help now" in blocks[3][1]
    assert any(b[0] == "note" and "Provisional result" in b[1] for b in blocks)  # Part B all unknown
    prompt = submit(client, patient.user, LOW_ANSWERS + [{"question_id": "C5", "answer": 0}, {"question_id": "R1", "answer": True}])
    assert any(b[0] == "note" and "contact a nurse or doctor" in b[1] for b in blocks_for(db, prompt["id"]))


def test_no_sentence_in_the_summary_is_a_banned_pattern(client, db, patient):  # SR-6
    for answers in (APPENDIX_A_ANSWERS, LOW_ANSWERS + [{"question_id": "R3", "answer": True}]):
        text_ = all_text(blocks_for(db, submit(client, patient.user, answers)["id"]))
        for pattern in PDF_BANNED_PATTERNS:
            assert not re.search(re.escape(pattern), text_, re.IGNORECASE), pattern


def test_markup_characters_in_a_name_are_escaped_not_read_as_markup():
    assert fallguard_pdf.escape('A <b>&</b> "Q" \'x\'') == "A &lt;b&gt;&amp;&lt;/b&gt; \"Q\" 'x'"
    out = fallguard_pdf.render([("title", "t"), ("kv", "Name", "<font size=900>&amp; <b>x"), ("p", "<unclosed & text"), ("small", "v")])
    assert out.startswith(b"%PDF-")  # unescaped, '<unclosed' would raise inside reportlab


def test_the_file_name_holds_only_the_lagos_date():
    assert fallguard_pdf.file_name(datetime(2026, 11, 30, 23, 30)) == "fallguard-result-2026-12-01.pdf"
    assert fallguard_pdf.file_name(None) == "fallguard-result.pdf"


def test_text_sent_in_a_coded_answer_is_never_printed_and_cannot_break_the_download(client, db):
    # An under-60 submit is not shape-checked by the scoring library, so a stored answer can be anything; the summary prints only codes.
    p = make_patient(db, date_of_birth=date(1990, 1, 1))
    grant_fallguard_consent(db, p)
    secret = "call me on 08000000000 " * 400
    answers = [{"question_id": "A1", "answer": secret}, {"question_id": "A4", "answer": 0}, {"question_id": "A5", "answer": 0},
               {"question_id": "A6", "answer": 0}, {"question_id": "B8", "answer": ["<b>x</b>", secret]}, {"question_id": "B2", "answer": True}]
    made = client.post(f"{API}/submit", json={"answers": answers, "date_of_birth": "1990-01-01"}, headers=auth_headers(p.user)).json()
    qa = dict(next(b for b in blocks_for(db, made["id"]) if b[0] == "qa")[1])
    assert "08000000000" not in all_text(blocks_for(db, made["id"])) and "<b>" not in all_text(blocks_for(db, made["id"]))
    assert not any("fallen" in q for q in qa) and not any("conditions" in q.lower() and "x" in a for q, a in qa.items())  # A1 and B8 dropped
    assert any(a == "Never" for a in qa.values())  # the valid ones are kept
    r = pdf(client, p.user, made["id"])
    assert r.status_code == 200 and r.content.startswith(b"%PDF-")


def test_the_date_is_the_lagos_date_of_the_stored_utc_time():
    assert fallguard_pdf.assessment_date_text(datetime(2026, 11, 30, 23, 30)) == "1 December 2026"  # 00:30 in Lagos
    assert fallguard_pdf.assessment_date_text(datetime(2026, 11, 30, 10, 0)) == "30 November 2026"
    assert fallguard_pdf.assessment_date_text(None) == ""


# --- the rendering ------------------------------------------------------------------------------------------------------------------

@pytest.mark.skipif(shutil.which("pdftotext") is None, reason="poppler's pdftotext is not installed here")
def test_the_rendered_pdf_reads_back_with_the_name_diacritics_and_the_tier_word(client, db, patient):
    made = submit(client, patient.user, APPENDIX_A_ANSWERS)
    body = pdf(client, patient.user, made["id"]).content
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "r.pdf"
        path.write_bytes(body)
        out = subprocess.run(["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, check=True).stdout
    assert "Adébáyọ̀ Ọlá Ṣodipo".replace("̀", "").replace("́", "") in out.replace("̀", "").replace("́", "") or "Ọlá" in out
    assert fallguard_pdf.TIER_LABELS[made["result"]["final_tier"]] in out
    assert "Why this result" in out and "Your answers" in out and "Page 1" in out


def test_a_very_long_name_and_many_recommendations_paginate_without_failing():
    blocks = [("title", "t"), ("kv", "Name", "N" * 400), ("h2", "x"), ("bullets", [("word " * 120).strip()] * 40),
              ("qa", [("Question " * 15, "Answer " * 10)] * 60), ("p", "d"), ("small", "v")]
    out = fallguard_pdf.render(blocks)
    assert out.startswith(b"%PDF-") and out.count(b"/Type /Page\n") + out.count(b"/Type /Page ") >= 2


# --- the audit table ----------------------------------------------------------------------------------------------------------------

def test_the_audit_rows_cannot_be_changed(client, db, patient):
    made = submit(client, patient.user, LOW_ANSWERS)
    pdf(client, patient.user, made["id"])
    row = db.query(FallGuardAuditLog).one()
    row.action = "X"
    with pytest.raises(RuntimeError, match="append-only"):
        db.commit()
    db.rollback()
    with pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("DELETE FROM fg_audit_log"))
    db.rollback()
