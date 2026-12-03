"""Sim pass 2, M-2: the caregiver's booking views carry ``actual_start_time``, the moment the visit really started (UTC), so the app's
clock-out timer and its "your pay is held for Finance review" warning survive an app reload. Read-only exposure: the value is the
same column the short-visit hold reads (``earnings.is_short_visit`` for an ordinary booking, the visit day's own
``actual_start_time`` for a series day: ``visit_days._is_short_day``). Only the booking's assigned caregiver sees it."""

from datetime import datetime, timedelta

import pytest

from app.core.security import decrypt
from app.db.models.booking import Booking, BookingNotification, BookingStatus
from app.services import dispatch
from app.tests.factories import auth_headers, make_booking, make_caregiver, make_patient
from app.tests.test_recurring_visits import (
    CODE, accepted_series, act, days, fresh, move_current_day_into_the_start_gate, run_day,
)

API = "/api/v1/booking"
TERMS = {"visit_share_percent": 70, "hold_hours": 24, "late_fee_share_percent": 80, "short_visit_min_percent": 50}


@pytest.fixture(autouse=True)
def _no_dispatch(monkeypatch):
    monkeypatch.setattr(dispatch, "start_dispatch", lambda db, booking_id, now=None: None)


def iso(value: datetime) -> str:
    return value.isoformat()


def views(client, booking, cg):
    """Every caregiver view of one booking: detail, the bookings list, the notification list (one row per booking here)."""
    h = auth_headers(cg.user)
    detail = client.get(f"{API}/booking/{booking.id}", headers=h)
    assert detail.status_code == 200, detail.text
    listed = [b for b in client.get(f"{API}/caregiver/bookings", headers=h).json() if b["id"] == str(booking.id)]
    noted = [n["booking"] for n in client.get(f"{API}/caregiver/notifications", headers=h).json()
             if n["booking_id"] == str(booking.id)]
    return [detail.json(), *listed, *noted]


def ordinary(db, cg):
    start = datetime.utcnow() + timedelta(minutes=30)  # inside the arrival window; relative to the real clock the endpoint reads
    b = make_booking(db, make_patient(db), cg, status=BookingStatus.ACCEPTED, visit_code="4321", earnings_terms=TERMS,
                     scheduled_date=start, scheduled_end_date=start + timedelta(hours=4))
    db.add(BookingNotification(booking_id=b.id, caregiver_id=cg.id, title="t", message="m", notification_type="new_booking"))
    db.commit()
    return b


# --- an ordinary booking ---------------------------------------------------------------------------------------------------------
def test_an_ordinary_booking_carries_its_start_on_every_caregiver_view_null_before(db, client):
    cg = make_caregiver(db)
    b = ordinary(db, cg)
    before = views(client, b, cg)
    assert len(before) == 3 and all(v["actual_start_time"] is None for v in before)

    started = act(client, b, cg, "start", visit_code="4321")
    assert started.status_code == 200, started.text
    stamp = fresh(db, b).actual_start_time
    assert stamp is not None
    assert started.json()["booking"]["actual_start_time"] == iso(stamp)
    after = views(client, b, cg)
    assert len(after) == 3 and all(v["actual_start_time"] == iso(stamp) for v in after)  # the column is_short_visit reads
    assert all(v["visit_day"] is None for v in after)  # an ordinary booking has no visit day


def test_nobody_but_the_assigned_caregiver_sees_the_start(db, client):
    cg, other = make_caregiver(db), make_caregiver(db)
    b = ordinary(db, cg)
    assert act(client, b, cg, "start", visit_code="4321").status_code == 200
    patient = db.get(Booking, b.id).patient
    assert client.get(f"{API}/booking/{b.id}", headers=auth_headers(patient.user)).json()["actual_start_time"] is None
    db.add(BookingNotification(booking_id=b.id, caregiver_id=other.id, title="t", message="m", notification_type="new_booking"))
    db.commit()
    offered = client.get(f"{API}/caregiver/bookings?status=new_requests", headers=auth_headers(other.user)).json()
    assert [o["actual_start_time"] for o in offered if o["id"] == str(b.id)] == [None]


# --- a series day ----------------------------------------------------------------------------------------------------------------
def test_a_series_day_carries_the_days_own_start_in_visit_day_and_at_the_top(db, client):
    cg, booking = accepted_series(db, n=3)
    db.add(BookingNotification(booking_id=booking.id, caregiver_id=cg.id, title="t", message="m", notification_type="new_booking"))
    db.commit()
    before = views(client, booking, cg)
    assert all(v["actual_start_time"] is None and v["visit_day"]["actual_start_time"] is None for v in before)

    started = act(client, booking, cg, "start", visit_code=CODE)
    assert started.status_code == 200, started.text
    day1 = days(db, booking)[0]
    assert day1.status == "in_progress" and day1.actual_start_time is not None
    body = started.json()["booking"]
    assert body["visit_day"]["actual_start_time"] == body["actual_start_time"] == iso(day1.actual_start_time)
    for v in views(client, booking, cg):
        assert v["visit_day"]["day_index"] == 1
        assert v["visit_day"]["actual_start_time"] == v["actual_start_time"] == iso(day1.actual_start_time)  # _is_short_day reads it


def test_the_next_series_day_is_not_timed_from_the_previous_days_start(db, client):
    # The booking row keeps the previous day's actual_start_time after a day completes (the flow reset clears only the on-my-way
    # and arrived stamps). The views must show the CURRENT day's start, so day 2 reads null until it is started.
    cg, booking = accepted_series(db, n=3)
    done = run_day(client, booking, cg)
    assert done["visit_day"]["day_index"] == 2
    assert done["actual_start_time"] is None and done["visit_day"]["actual_start_time"] is None
    assert fresh(db, booking).actual_start_time is not None  # the stale mirror is really there
    for v in views(client, booking, cg):
        assert v["visit_day"]["day_index"] == 2 and v["actual_start_time"] is None and v["visit_day"]["actual_start_time"] is None

    move_current_day_into_the_start_gate(db, fresh(db, booking))
    started = act(client, booking, cg, "start", visit_code=decrypt(fresh(db, booking).visit_code_enc))
    assert started.status_code == 200, started.text
    day2 = days(db, booking)[1]
    assert started.json()["booking"]["actual_start_time"] == started.json()["booking"]["visit_day"]["actual_start_time"] \
        == iso(day2.actual_start_time)


def test_the_family_and_an_offer_holder_never_get_the_series_days_start(db, client):
    cg, booking = accepted_series(db, n=2)
    assert act(client, booking, cg, "start", visit_code=CODE).status_code == 200
    patient = fresh(db, booking).patient
    seen = client.get(f"{API}/booking/{booking.id}", headers=auth_headers(patient.user)).json()
    assert seen["actual_start_time"] is None and "actual_start_time" not in seen["visit_day"]
