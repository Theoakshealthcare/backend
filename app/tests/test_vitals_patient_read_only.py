"""A patient reads their vitals and never writes them: a caregiver records them at a visit.

The caregiver app records through `POST /api/v1/vitals/` as a caregiver user; that path keeps working
(see test_vitals_access.py). These tests pin the patient side: 403 on create, edit and delete, with the
sentence the app can show, while reading, the CSV report and the AI notes stay open to the patient.
"""

import pytest

from app.api.v1.endpoints.vitals import PATIENT_CANNOT_WRITE
from app.db.models.booking import BookingStatus
from app.db.models.patient_vital import PatientVital
from app.tests.factories import auth_headers, make_booking, make_caregiver, make_patient

URL = "/api/v1/vitals/"


def _body(patient, recorder):
    return {"patient_id": str(patient.id), "recorded_by_user_id": str(recorder.id),
            "vital_type": "heart_rate", "value": "84", "unit": "bpm"}


def _recorded_by_caregiver(db, client, patient, caregiver):
    make_booking(db, patient, caregiver, status=BookingStatus.IN_PROGRESS)
    r = client.post(URL, json=_body(patient, caregiver.user), headers=auth_headers(caregiver.user))
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_a_patient_cannot_create_a_reading_for_themselves(db, client):
    patient = make_patient(db)
    r = client.post(URL, json=_body(patient, patient.user), headers=auth_headers(patient.user))
    assert r.status_code == 403
    assert r.json() == {"detail": PATIENT_CANNOT_WRITE}
    assert db.query(PatientVital).filter(PatientVital.patient_id == patient.id).count() == 0


def test_a_patient_gets_the_same_refusal_for_another_patient_so_nothing_leaks(db, client):
    patient, other = make_patient(db), make_patient(db)
    r = client.post(URL, json=_body(other, patient.user), headers=auth_headers(patient.user))
    assert r.status_code == 403 and r.json() == {"detail": PATIENT_CANNOT_WRITE}


def test_a_patient_cannot_edit_or_delete_a_reading_a_caregiver_recorded(db, client):
    patient, caregiver = make_patient(db), make_caregiver(db)
    vital_id = _recorded_by_caregiver(db, client, patient, caregiver)
    headers = auth_headers(patient.user)

    put = client.put(f"{URL}{vital_id}", json={"value": "60"}, headers=headers)
    assert put.status_code == 403 and put.json() == {"detail": PATIENT_CANNOT_WRITE}
    assert client.delete(f"{URL}{vital_id}", headers=headers).status_code == 403

    row = db.query(PatientVital).filter(PatientVital.id == vital_id).one()
    assert row.value == "84"  # untouched


def test_a_patient_gets_the_refusal_even_for_a_reading_that_does_not_exist(db, client):
    patient = make_patient(db)
    ghost = "00000000-0000-0000-0000-000000000000"
    assert client.put(f"{URL}{ghost}", json={"value": "60"}, headers=auth_headers(patient.user)).status_code == 403
    assert client.delete(f"{URL}{ghost}", headers=auth_headers(patient.user)).status_code == 403


def test_a_caregiver_on_a_visit_creates_but_can_no_longer_edit_or_delete(db, client):
    patient, caregiver = make_patient(db), make_caregiver(db)
    vital_id = _recorded_by_caregiver(db, client, patient, caregiver)
    headers = auth_headers(caregiver.user)

    put = client.put(f"{URL}{vital_id}", json={"value": "90"}, headers=headers)
    assert put.status_code == 409 and put.json()["detail"]["code"] == "entry_is_final"
    delete = client.delete(f"{URL}{vital_id}", headers=headers)
    assert delete.status_code == 409 and delete.json()["detail"]["code"] == "entry_is_final"
    assert client.get(f"{URL}{patient.id}", headers=headers).json()[0]["value"] == "84"  # untouched


def test_a_patient_still_reads_the_list_the_report_and_sees_the_badge(db, client):
    patient, caregiver = make_patient(db), make_caregiver(db)
    _recorded_by_caregiver(db, client, patient, caregiver)
    headers = auth_headers(patient.user)

    listed = client.get(f"{URL}{patient.id}", headers=headers)
    assert listed.status_code == 200
    rows = listed.json()
    assert [v["value"] for v in rows] == ["84"]
    assert rows[0]["flag"]["status"] == "normal"
    assert client.get(f"{URL}{patient.id}/download", headers=headers).status_code == 200


@pytest.mark.parametrize("method", ["post", "put", "delete"])
def test_the_write_routes_still_need_a_login(client, method):
    r = getattr(client, method)(URL if method == "post" else f"{URL}00000000-0000-0000-0000-000000000000",
                                **({"json": {}} if method != "delete" else {}))
    assert r.status_code in (401, 403)
