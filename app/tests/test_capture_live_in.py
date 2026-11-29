"""Writes the live captures behind docs/fe-integration-guide-patient-live-in.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_LIVE_IN=1 poetry run pytest app/tests/test_capture_live_in.py -q

Paystack is the fake transport. The catalogue maximum for the nurse is lowered to 480 minutes first, so the captures show
the Live-in length (1440) being accepted ABOVE the maximum. Data is placeholder.
"""

import json
import os
from pathlib import Path

import pytest

from app.db.models.service_catalog import ServiceCatalog
from app.tests.booking_fixtures import make_prices
from app.tests.factories import auth_headers, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_LIVE_IN"), reason="capture run only")

OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "live-in"
API = "/api/v1/booking"


def _save(name, response):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps({"status": response.status_code, "body": response.json()}, indent=2) + "\n")


def test_capture(db, client, fake_paystack):
    make_prices(db, multipliers=None, base_fee_kobo=1_000_000)
    db.query(ServiceCatalog).filter(ServiceCatalog.service_type == "nurse").update({"max_minutes": 480})
    db.commit()
    patient = make_patient(db)
    headers = auth_headers(patient.user)
    _save("01-services-with-live-in", client.get(f"{API}/services", headers=headers))
    _save("02-preview-live-in-1440", client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1440}))
    _save("03-preview-8h-480", client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 480}))
    _save("04-preview-1380-refused", client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1380}))
    _save("05-create-live-in-1440", client.post(f"{API}/create", headers=headers, json=dict(
        service_type="nurse", assistance_type="Personal care, Medication assistance", condition="Diabetes, Hypertension",
        duration_minutes=1440, scheduled_date="2030-01-01T10:00:00", patient_address="1 Test Close", patient_latitude=6.4,
        patient_longitude=3.4, patient_city="Lagos", patient_state="Lagos", booking_for="My Mother")))
