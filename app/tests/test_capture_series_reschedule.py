"""Writes the live captures behind docs/fe-integration-guide-patient-series-reschedule.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_SERIES_RESCHEDULE=1 poetry run pytest app/tests/test_capture_series_reschedule.py -q

Expo is the fake transport (a push never leaves the machine). Paystack is not involved: the series is created already paid, as a
care-package slot will be. Data is placeholder (the factories' fake names).
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.db.models.booking import BookingStatus
from app.db.models.push_token import PushToken
from app.db.models.visit_day import BookingVisitDay
from app.services import dispatch, visit_days
from app.services.recurring_visits import create_recurring_booking
from app.tests.factories import auth_headers, make_admin, make_booking, make_caregiver, make_patient
from app.tests.policy_helpers import set_policy
from app.tests.test_recurring_visits import TERMS, assign

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_SERIES_RESCHEDULE"), reason="capture run only")
OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "series-reschedule"
API = "/api/v1/booking"


def _write(name, doc):
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(doc, indent=2, ensure_ascii=False, default=str) + "\n")


def _http(r, method="GET", body=None, query=None, who="patient"):
    return {
        "request": {"method": method, "path": r.request.url.path, "query": query,
                    "auth": f"Bearer <{who.upper()}_ACCESS_TOKEN_JWT>", "body": body},
        "response": {"status_code": r.status_code, "body": r.json() if r.content else None},
    }


def _iso(dt):
    return dt.isoformat()


def test_capture(db, client, expo, monkeypatch):
    monkeypatch.setattr(dispatch, "start_dispatch", lambda db, booking_id, now=None: None)
    set_policy(db)
    patient = make_patient(db, full_name="Placeholder Ada Okafor")
    cg = make_caregiver(db, full_name="Placeholder Chidi Nwosu")
    db.add(PushToken(user_id=cg.user_id, token="ExponentPushToken[placeholder-caregiver]", platform="ios"))
    first = datetime.utcnow().date() + timedelta(days=3)
    dates = [(first + timedelta(days=2 * i)).isoformat() for i in range(5)]   # a visit every second day
    booking = create_recurring_booking(
        db, patient_id=patient.id, service_type="nurse", assistance_type="home_visit",
        recurrence={"pattern": "dates", "dates": dates, "start_local": "09:00", "minutes_per_day": 240},
        patient_address="1 Placeholder Close, Lekki", patient_latitude=6.4474, patient_longitude=3.4723,
        patient_city="Lagos", patient_state="Lagos", booking_for="myself", total_amount_kobo=10_000_000,
        service_fee_kobo=9_000_000, platform_fee_kobo=1_000_000, paid=True, earnings_terms=TERMS)
    db.commit()
    assign(db, booking, cg)
    p, c = auth_headers(patient.user), auth_headers(cg.user)

    def days():
        db.expire_all()
        return db.query(BookingVisitDay).filter_by(booking_id=booking.id).order_by(BookingVisitDay.day_index).all()

    d1, d2, d3, d4, d5 = days()
    s2, s3, s4, s5 = d2.starts_at, d3.starts_at, d4.starts_at, d5.starts_at   # the ORIGINAL starts: the days move below
    path = f"{API}/{booking.id}/visit-days"

    r = client.get(path, headers=p)
    _write("001-p-visit-days.json", _http(r))
    r = client.get(f"{path}/{d2.id}/reschedule-terms", headers=p)
    _write("002-p-terms.json", _http(r))
    good = s2 + timedelta(days=1, hours=2)   # the day between two visits, two hours later in the day
    q = {"new_scheduled_date": _iso(good)}
    r = client.get(f"{path}/{d2.id}/reschedule-terms", headers=p, params=q)
    _write("003-p-terms-with-target.json", _http(r, query=q))
    q = {"new_scheduled_date": _iso(s3 + timedelta(hours=6))}   # the 3rd visit's own date
    r = client.get(f"{path}/{d2.id}/reschedule-terms", headers=p, params=q)
    _write("004-p-terms-target-another-visit-that-day.json", _http(r, query=q))
    q = {"new_scheduled_date": _iso(s5 + timedelta(days=2))}   # past the last date of the booking
    r = client.get(f"{path}/{d2.id}/reschedule-terms", headers=p, params=q)
    _write("005-p-terms-target-outside-series.json", _http(r, query=q))

    body = {"new_scheduled_date": _iso(good), "request_id": "00000000-0000-4000-8000-000000000001", "accepted_total_kobo": 10_000_000}
    expo.messages.clear()
    r = client.post(f"{path}/{d2.id}/reschedule", headers=p, json=body)
    _write("006-p-reschedule.json", _http(r, "POST", body))
    _write("007-expo-push-to-caregiver.json", {
        "note": "What the fake Expo transport received for the caregiver (placeholder token).",
        "observed": [m for m in expo.messages if m["data"].get("type") == "booking_visit_day_rescheduled"]})
    r = client.post(f"{path}/{d2.id}/reschedule", headers=p, json=body)
    _write("008-p-reschedule-replay.json", _http(r, "POST", body))
    r = client.get(f"{API}/caregiver/notifications", headers=c)
    doc = _http(r, who="caregiver")
    for item in doc["response"]["body"]:   # the booking object is long and carries the patient's details: keep what matters here
        item["booking"] = {k: item["booking"][k] for k in ("id", "booking_code", "status", "caregiver_id", "scheduled_date",
                                                           "scheduled_end_date", "recurrence", "visit_day")}
    doc["note"] = "Each item's booking is trimmed to the fields that matter for the notice; the real item carries the full booking."
    _write("009-c-notifications-notice.json", doc)
    r = client.get(path, headers=p)
    _write("010-p-visit-days-after-first-move.json", _http(r))

    # the free reschedules of THIS day: a second, then the limit
    body2 = {"new_scheduled_date": _iso(s2 + timedelta(days=3)), "request_id": "00000000-0000-4000-8000-000000000002"}
    r = client.post(f"{path}/{d2.id}/reschedule", headers=p, json=body2)
    _write("011-p-reschedule-second-free-one.json", _http(r, "POST", body2))
    r = client.get(path, headers=p)   # the second move jumped over the 3rd visit: the open days are renumbered
    _write("020-p-visit-days-after-the-jump.json", _http(r))
    body3 = {"new_scheduled_date": _iso(s2 + timedelta(days=1)), "request_id": "00000000-0000-4000-8000-000000000003"}
    r = client.post(f"{path}/{d2.id}/reschedule", headers=p, json=body3)
    _write("012-p-reschedule-limit-reached.json", _http(r, "POST", body3))

    # the caregiver has another visit then
    db.expire_all()
    other = make_patient(db)
    clash_day = s4 + timedelta(days=1)
    make_booking(db, other, cg, status=BookingStatus.ACCEPTED, visit_code="1111",
                 scheduled_date=clash_day, scheduled_end_date=clash_day + timedelta(hours=4))
    body4 = {"new_scheduled_date": _iso(clash_day + timedelta(hours=1)), "request_id": "00000000-0000-4000-8000-000000000004"}
    r = client.post(f"{path}/{d3.id}/reschedule", headers=p, json=body4)
    _write("013-p-reschedule-caregiver-unavailable.json", _http(r, "POST", body4))

    # a day inside the 12 hour window, then the same for the whole booking
    row = db.get(BookingVisitDay, d1.id)
    row.starts_at = datetime.utcnow() + timedelta(hours=3)
    row.ends_at = row.starts_at + timedelta(hours=4)
    visit_days.sync_to_day(booking, row)
    db.commit()
    r = client.get(f"{path}/{d1.id}/reschedule-terms", headers=p)
    _write("014-p-terms-window-closed.json", _http(r))
    body5 = {"new_scheduled_date": _iso(s4 + timedelta(days=1))}
    r = client.post(f"{path}/{d1.id}/reschedule", headers=p, json=body5)
    _write("015-p-reschedule-window-closed.json", _http(r, "POST", body5))
    body6 = {"new_scheduled_date": _iso(datetime.utcnow() + timedelta(days=20))}
    r = client.post(f"{API}/{booking.id}/reschedule", headers=p, json=body6)
    _write("016-p-whole-series-refused.json", _http(r, "POST", body6))
    other_patient = auth_headers(make_patient(db).user)
    r = client.post(f"{path}/{d3.id}/reschedule", headers=other_patient, json=body5)
    _write("017-p-not-your-booking.json", _http(r, "POST", body5))
    r = client.get(f"{API}/booking/{booking.id}", headers=p)
    _write("018-p-booking-view.json", _http(r))
    admin_h = auth_headers(make_admin(db, ["super_admin"], password=None))
    r = client.get(f"/api/v1/admin/bookings/{booking.id}", headers=admin_h)
    _write("019-a-booking-detail-history.json", _http(r, who="admin"))
