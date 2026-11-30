"""The "Live-in" length: one extra, configurable length (``LIVE_IN_MINUTES``, 24 hours by default) that a bookable service
accepts even above its catalogue maximum. It is priced by the ordinary rule, so it has no price of its own."""

from datetime import datetime, timedelta

import pytest

from app.core.config import settings
from app.db.models.booking import Booking, BookingStatus
from app.db.models.service_catalog import ServiceCatalog
from app.services import visit_windows
from app.tests.booking_fixtures import make_prices
from app.tests.factories import auth_headers, make_patient
from app.tests.fake_meta import fake_paystack  # noqa: F401  (fixture)

API = "/api/v1/booking"
START = "2030-01-01T10:00:00"


def create_body(**extra):
    return dict(service_type="nurse", assistance_type="x", scheduled_date=START, patient_address="1 Test Close",
                patient_latitude=6.4, patient_longitude=3.4, patient_city="Lagos", patient_state="Lagos",
                booking_for="myself", **extra)


def _cap_nurse_at(db, max_minutes):
    db.query(ServiceCatalog).filter(ServiceCatalog.service_type == "nurse").update({"max_minutes": max_minutes})
    db.commit()


def test_the_services_list_offers_the_live_in_length(db, client):
    make_prices(db, multipliers=None)
    patient = make_patient(db)
    rows = client.get(f"{API}/services", headers=auth_headers(patient.user)).json()["services"]
    assert [r["live_in_minutes"] for r in rows] == [1440]


def test_it_is_accepted_above_the_catalogue_maximum_and_nothing_else_above_it_is(db, client):
    make_prices(db, multipliers=None, base_fee_kobo=1_000_000)
    _cap_nurse_at(db, 480)  # a visit may be 8 hours at most
    assert client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 480}).status_code == 200
    r = client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1380})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_duration"
    assert r.json()["detail"]["allowed_minutes"][-2:] == [480, 1440]  # the error lists live-in beside the ordinary lengths
    live = client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1440})
    assert live.status_code == 200, live.text
    # the same rule as any other length: base fee x multiplier x hours (24 x 10,000 naira), then the platform fee
    assert live.json()["service_fee"] == 240000.0 and live.json()["duration_minutes"] == 1440


def test_the_length_is_a_setting_not_code(db, client, monkeypatch):
    make_prices(db, multipliers=None)
    _cap_nurse_at(db, 480)
    monkeypatch.setattr(settings, "LIVE_IN_MINUTES", 720)
    assert client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 720}).status_code == 200
    assert client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1440}).status_code == 422
    patient = make_patient(db)
    rows = client.get(f"{API}/services", headers=auth_headers(patient.user)).json()["services"]
    assert rows[0]["live_in_minutes"] == 720


def test_zero_switches_it_off(db, client, monkeypatch):
    make_prices(db, multipliers=None)
    _cap_nurse_at(db, 480)
    monkeypatch.setattr(settings, "LIVE_IN_MINUTES", 0)
    r = client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1440})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_duration"
    patient = make_patient(db)
    rows = client.get(f"{API}/services", headers=auth_headers(patient.user)).json()["services"]
    assert rows[0]["live_in_minutes"] is None


def test_a_live_in_booking_is_created_ends_24_hours_later_and_charges_the_previewed_total(db, client, fake_paystack):
    make_prices(db, multipliers=None, base_fee_kobo=1_000_000)
    _cap_nurse_at(db, 480)
    patient = make_patient(db)
    preview = client.post(f"{API}/preview", json={"service_type": "nurse", "duration_minutes": 1440}).json()
    r = client.post(f"{API}/create", json=create_body(duration_minutes=1440), headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    booking = db.query(Booking).one()
    assert booking.duration_minutes == 1440 and booking.duration_hours == 24
    assert booking.scheduled_end_date - booking.scheduled_date == timedelta(hours=24)
    assert r.json()["total_amount"] == preview["total_amount"]
    assert booking.total_amount_kobo == fake_paystack.initialised[0]["amount"]


@pytest.mark.parametrize("hours_after_end,open_", [(23, True), (25, False)])
def test_the_windows_that_follow_the_visit_start_from_its_end_not_its_start(db, hours_after_end, open_):
    """Chat (and typed notes) close a fixed time after the visit ENDED; for a 24-hour stay that is the end, not the start."""
    end = datetime.utcnow() - timedelta(hours=hours_after_end)
    booking = Booking(status=BookingStatus.COMPLETED, duration_minutes=1440, scheduled_date=end - timedelta(hours=24),
                      scheduled_end_date=end, actual_end_time=None)
    window = visit_windows.chat_window(booking, datetime.utcnow())
    assert window.open is open_
    assert window.closes_at == end + timedelta(hours=settings.CHAT_OPEN_HOURS_AFTER_VISIT)
