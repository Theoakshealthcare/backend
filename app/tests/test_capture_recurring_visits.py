"""Writes the live captures behind docs/fe-integration-guide-recurring-visits.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_RECURRING_VISITS=1 poetry run pytest app/tests/test_capture_recurring_visits.py -q

Every body is the app's real response. Data is placeholder (the factories' fake names, a fixed demo visit code).
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.core.security import decrypt
from app.db.models.booking import Booking
from app.services import visit_days
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.test_recurring_visits import (  # noqa: F401  (fixtures and helpers)
    CODE, _no_dispatch, make_series, move_current_day_into_the_start_gate, offer, place,
)

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_RECURRING_VISITS"), reason="capture run only")

OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "recurring-visits"
API = "/api/v1/booking"
ADMIN = "/api/v1/admin/bookings"
HOME = "/api/v1/caregiver/home"


def _save(name, response, body=None, who="caregiver"):
    request = response.request
    doc = {
        "request": {"method": request.method, "path": request.url.path,
                    "auth": f"Bearer <{who.upper()}_ACCESS_TOKEN_JWT>" if request.headers.get("authorization") else None, "body": body},
        "response": {"status_code": response.status_code, "body": response.json()},
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{name}.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str) + "\n")


def test_capture(db, client):
    cg, patient = make_caregiver(db), make_patient(db)
    booking = make_series(db, patient=patient, n=3)
    place(db, booking, datetime.utcnow() + timedelta(minutes=30))
    ch, ph = auth_headers(cg.user), auth_headers(patient.user)
    admin_h = auth_headers(make_admin(db, ["super_admin"], password=None))
    act = f"{API}/caregiver/action/{booking.id}"

    offer(db, booking, cg)
    _save("01-home-with-the-offer", client.get(HOME, headers=ch))
    _save("02-accept-the-whole-series", client.post(act, headers=ch, json={"action": "accept"}), {"action": "accept"})
    db.expire_all()
    _save("03-patient-reads-todays-code", client.get(f"{API}/booking/{booking.id}", headers=ph), who="patient")
    _save("04-stale-day-refused", client.post(act, headers=ch, json={"action": "on_my_way", "visit_day": 2}),
          {"action": "on_my_way", "visit_day": 2})
    for name, body in (("05-on-my-way", {"action": "on_my_way", "visit_day": 1}), ("06-arrived", {"action": "arrived", "visit_day": 1}),
                       ("07-start-wrong-code", {"action": "start", "visit_day": 1, "visit_code": "0000"})):
        _save(name, client.post(act, headers=ch, json=body), body)
    db.expire_all()
    code = decrypt(db.get(Booking, booking.id).visit_code_enc)
    body = {"action": "start", "visit_day": 1, "visit_code": "<TODAYS_CODE>"}
    _save("08-start", client.post(act, headers=ch, json={**body, "visit_code": code}), body)
    _save("09-cancel-while-in-progress-refused", client.post(act, headers=ch, json={"action": "cancel"}), {"action": "cancel"})
    body = {"action": "complete", "visit_day": 1}
    _save("10-complete-day-1", client.post(act, headers=ch, json=body), body)
    _save("11-home-after-day-1", client.get(HOME, headers=ch))
    _save("12-start-too-early-refused", client.post(act, headers=ch, json={"action": "start", "visit_code": CODE}),
          {"action": "start", "visit_code": CODE})
    _save("13-admin-detail", client.get(f"{ADMIN}/{booking.id}", headers=admin_h), who="admin")
    _save("14-patient-reschedule-refused", client.post(
        f"{API}/{booking.id}/reschedule", headers=ph, json={"new_scheduled_date": (datetime.utcnow() + timedelta(days=10)).isoformat()}),
        {"new_scheduled_date": "<ISO_DATETIME>"}, who="patient")
    _save("15-patient-cancel-terms-refused", client.get(f"{API}/{booking.id}/cancel-terms", headers=ph), who="patient")

    # day 2 and day 3, then the series closes and the one earning exists
    for index in (2, 3):
        db.expire_all()
        row = db.get(Booking, booking.id)
        move_current_day_into_the_start_gate(db, row)
        db.expire_all()
        code = decrypt(db.get(Booking, booking.id).visit_code_enc)
        client.post(act, headers=ch, json={"action": "start", "visit_code": code})
        aged = datetime.utcnow() - timedelta(hours=4)
        row = db.get(Booking, booking.id)
        row.actual_start_time = aged
        visit_days.current_day(visit_days.days_of(db, row)).actual_start_time = aged
        db.commit()
        response = client.post(act, headers=ch, json={"action": "complete", "visit_day": index})
        if index == 3:
            _save("16-complete-last-day-closes-the-series", response, {"action": "complete", "visit_day": 3})
    _save("17-admin-detail-after-close", client.get(f"{ADMIN}/{booking.id}", headers=admin_h), who="admin")
