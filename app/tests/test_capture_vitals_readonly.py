"""Writes the live captures behind docs/fe-integration-guide-patient-vitals-readonly.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_VITALS_READONLY=1 poetry run pytest app/tests/test_capture_vitals_readonly.py -q
"""

import json
import os
import re
from pathlib import Path

import pytest

from app.db.models.booking import BookingStatus
from app.tests.factories import auth_headers, make_booking, make_caregiver, make_patient

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_VITALS_READONLY"), reason="capture run only")
OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "patient-vitals-readonly"
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def _scrub(value, ids):
    """Real ids become obvious placeholders; every other field is kept as returned."""
    text = json.dumps(value, ensure_ascii=False)
    for real, label in ids.items():
        text = text.replace(real, label)
    return json.loads(text)


def _save(name, r, ids, note=None, body=None):
    doc = {
        "request": {"method": r.request.method, "path": _scrub(r.request.url.path, ids), "auth": "Bearer <ACCESS_TOKEN_JWT>",
                    "body": _scrub(body, ids)},
        "response": {"status_code": r.status_code, "body": _scrub(r.json(), ids)},
    }
    if note:
        doc["note"] = note
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def test_capture(db, client):
    patient = make_patient(db, full_name="Placeholder Patient", email="vitals-ro@example.com", phone_number="+2340000720101")
    caregiver = make_caregiver(db, full_name="Placeholder Caregiver", email="vitals-ro-cg@example.com",
                               phone_number="+2340000720102")
    stranger = make_caregiver(db, full_name="Placeholder Stranger", email="vitals-ro-cg2@example.com",
                              phone_number="+2340000720103")
    make_booking(db, patient, caregiver, status=BookingStatus.IN_PROGRESS)
    ids = {str(patient.id): "<PATIENT_ID>", str(patient.user_id): "<PATIENT_USER_ID>",
           str(caregiver.user_id): "<CAREGIVER_USER_ID>", str(caregiver.id): "<CAREGIVER_ID>"}
    body = {"patient_id": str(patient.id), "recorded_by_user_id": str(patient.user_id), "vital_type": "heart_rate",
            "value": "84", "unit": "bpm", "source": "manual"}

    r = client.post("/api/v1/vitals/", json=body, headers=auth_headers(patient.user))
    _save("001-patient-create-refused.json", r, ids, "A patient cannot add a reading: 403 with this sentence.", body)
    assert r.status_code == 403

    cg_body = {**body, "recorded_by_user_id": str(caregiver.user_id)}
    r = client.post("/api/v1/vitals/", json=cg_body, headers=auth_headers(caregiver.user))
    _save("002-caregiver-create-ok.json", r, ids, "The caregiver app's entry call, during an in-progress visit: unchanged.",
          cg_body)
    assert r.status_code == 200
    vital_id = r.json()["id"]
    ids[vital_id] = "<VITAL_ID>"

    r = client.put(f"/api/v1/vitals/{vital_id}", json={"value": "60"}, headers=auth_headers(patient.user))
    _save("003-patient-edit-refused.json", r, ids, "A patient cannot edit a caregiver's reading.", {"value": "60"})
    assert r.status_code == 403

    r = client.delete(f"/api/v1/vitals/{vital_id}", headers=auth_headers(patient.user))
    _save("004-patient-delete-refused.json", r, ids, "A patient cannot delete a reading.")
    assert r.status_code == 403

    r = client.get(f"/api/v1/vitals/{patient.id}", headers=auth_headers(patient.user))
    _save("005-patient-list-ok.json", r, ids, "Reading stays open to the patient; the Normal/High/Low flag rides on each row.")
    assert r.status_code == 200

    stranger_body = {**body, "recorded_by_user_id": str(stranger.user_id)}
    r = client.post("/api/v1/vitals/", json=stranger_body, headers=auth_headers(stranger.user))
    ids[str(stranger.user_id)] = "<OTHER_CAREGIVER_USER_ID>"
    _save("006-caregiver-without-visit-refused.json", r, ids,
          "A caregiver with no in-progress visit and no grant is refused with the older sentence.", stranger_body)
    assert r.status_code == 403
