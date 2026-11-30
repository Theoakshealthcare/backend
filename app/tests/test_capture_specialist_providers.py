"""Writes the live captures behind docs/fe-integration-guide-specialist-providers.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_SPECIALIST_PROVIDERS=1 poetry run pytest app/tests/test_capture_specialist_providers.py -q

then `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-specialist-providers.md docs/fe-captures/specialist-providers`.
It follows one physiotherapist from sign-up to a matched provider, then the carer path and the unpriced-service refusals.
"""

import io
import json
import os
from datetime import datetime
from pathlib import Path

import pytest

from app.db.models.booking import CaregiverLocation
from app.db.models.caregiver import Caregiver
from app.tests.booking_fixtures import make_prices
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_SPECIALIST_PROVIDERS"), reason="capture run only")
OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "specialist-providers"
API = "/api/v1"


def _save(name, r, *, auth="Bearer <ACCESS_TOKEN_JWT>", body=None, note=None, method=None):
    doc = {
        "request": {"method": method or r.request.method, "path": r.request.url.path,
                    "query": r.request.url.query.decode() if r.request.url.query else None, "auth": auth, "body": body},
        "response": {"status_code": r.status_code, "body": r.json()},
    }
    if note:
        doc["note"] = note
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str) + "\n")
    return r


def _upload(client, user, **form):
    return client.post(f"{API}/caregiver/documents/upload", headers=auth_headers(user),
                       data={"document_type": "license", **form},
                       files={"file": ("licence.pdf", io.BytesIO(b"%PDF-1.4 placeholder"), "application/pdf")})


def test_capture(db, client):
    admin = make_admin(db)
    ah = auth_headers(admin)

    # --- what the sign-up screen reads
    _save("010-form-options.json", client.get(f"{API}/caregiver/form-options"), auth=None,
          note="Public. Only `roles` is new in shape: each role now carries its licence wording (the rest of the body, trimmed in the guide, is unchanged).")

    # --- a physiotherapist signs up
    physio = make_caregiver(db, approved=False, full_name="Placeholder Physio", profile_status="incomplete",
                            applying_as=["physiotherapist", "caregiver"], terms_accepted=True, privacy_policy_accepted=True,
                            background_check_consent=True, identity_verification_status="verified",
                            background_check_status="cleared")
    ph = auth_headers(physio.user)
    _save("020-upload-licence.json", _upload(client, physio.user, service_type="physiotherapist",
                                              issuing_body="Placeholder Council", reference_number="PL-0000"),
          note="multipart/form-data: file, document_type=license, service_type, issuing_body, reference_number.")
    _save("021-upload-unknown-role.json", _upload(client, physio.user, service_type="wizard"))
    _save("022-my-documents.json", client.get(f"{API}/caregiver/documents", headers=ph),
          note="The caregiver's own uploads and, per role they apply as, the licence asked for and where it stands.")
    physio.profile_status = "under_review"
    db.commit()

    # --- the admin works the application
    _save("030-admin-detail-before.json", client.get(f"{API}/admin/caregivers/{physio.id}", headers=ah),
          note="Trimmed in the guide to `requested_skills`, `skills`, `licence_checklist` and the new document fields.")
    _save("031-approve-refused-no-skill.json", client.post(f"{API}/admin/caregivers/{physio.id}/approve", headers=ah),
          note="The licence is still pending; no skill has been granted.")
    doc_id = client.get(f"{API}/admin/caregivers/{physio.id}", headers=ah).json()["documents"][0]["id"]
    _save("032-verify-licence.json", client.post(f"{API}/admin/caregivers/documents/{doc_id}/decision", headers=ah,
                                                  json={"decision": "verified"}), body={"decision": "verified"})
    _save("033-grant-skills.json", client.put(f"{API}/admin/caregivers/{physio.id}/skills", headers=ah,
                                               json={"skills": [{"service_type": "physiotherapist"}]}),
          body={"skills": [{"service_type": "physiotherapist"}]})
    _save("034-approve.json", client.post(f"{API}/admin/caregivers/{physio.id}/approve", headers=ah))
    _save("035-grant-doctor-refused.json", client.put(
        f"{API}/admin/caregivers/{physio.id}/skills", headers=ah,
        json={"skills": [{"service_type": "physiotherapist"}, {"service_type": "doctor"}]}),
          body={"skills": [{"service_type": "physiotherapist"}, {"service_type": "doctor"}]},
          note="An approved provider cannot be given a licensed role without its verified licence.")

    # --- a carer needs no licence by default
    carer = make_caregiver(db, approved=False, full_name="Placeholder Carer", applying_as=["caregiver"],
                           terms_accepted=True, privacy_policy_accepted=True, background_check_consent=True,
                           identity_verification_status="verified", background_check_status="cleared")
    client.put(f"{API}/admin/caregivers/{carer.id}/skills", headers=ah, json={"skills": [{"service_type": "caregiver"}]})
    _save("040-carer-approve-no-licence.json", client.post(f"{API}/admin/caregivers/{carer.id}/approve", headers=ah))

    # --- lists
    other = make_caregiver(db, approved=False, full_name="Placeholder Applicant", applying_as=["doctor"])
    _save("050-list-requested-role.json", client.get(f"{API}/admin/caregivers", headers=ah,
                                                      params={"profile_status": "under_review", "requested_role": "doctor"}),
          note="Applicants who asked to apply as a doctor.")
    _save("051-list-approved-by-skill.json", client.get(f"{API}/admin/caregivers", headers=ah,
                                                         params={"profile_status": "approved", "skill": "physiotherapist"}),
          note="The approved physiotherapists.")
    db.add(CaregiverLocation(caregiver_id=physio.id, latitude=6.5, longitude=3.4, is_available=True, is_active=True,
                             updated_at=datetime.utcnow()))
    db.commit()
    _save("052-specialties.json", client.get(f"{API}/admin/caregivers/specialties", headers=ah))

    # --- the owner's role rules
    _save("060-roles.json", client.get(f"{API}/admin/provider-roles", headers=ah))
    body = {"licence_required": True, "licence_label": "Care certificate", "reason": "Placeholder: owner decision"}
    _save("061-role-update.json", client.put(f"{API}/admin/provider-roles/caregiver", headers=ah, json=body), body=body)
    _save("062-role-unknown.json", client.put(f"{API}/admin/provider-roles/wizard", headers=ah, json=body), body=body)
    client.put(f"{API}/admin/provider-roles/caregiver", headers=ah,
               json={"licence_required": False, "licence_label": "Care certificate or reference (optional)"})

    # --- the caregiver app's home
    _save("070-home-roles.json", client.get(f"{API}/caregiver/home", headers=ph),
          note="Trimmed in the guide to `roles`; the rest of the home body is unchanged.")

    # --- the specialist services are not bookable on their own
    make_prices(db, enable_services=False, multipliers={"nurse": 1.0})
    patient = make_patient(db)
    _save("080-services-patient.json", client.get(f"{API}/booking/services", headers=auth_headers(patient.user)),
          note="Only the nurse: the specialists have no price and are not enabled.")
    pbody = {"service_type": "physiotherapist", "duration_hours": 1}
    _save("081-preview-physio.json", client.post(f"{API}/booking/preview", json=pbody), auth=None, body=pbody,
          note="No price: a clear refusal, never a zero price.")
    _save("082-admin-catalogue.json", client.get(f"{API}/admin/service-catalog", headers=ah),
          note="The specialist rows: priced false, bookable false, a 60-minute shortest visit in 30-minute steps, maximum unchanged.")
