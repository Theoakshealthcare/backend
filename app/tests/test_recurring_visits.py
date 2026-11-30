"""Slice 4a-pre: recurring visits (docs/plans/2026-11-30-recurring-visits.md).

One booking, one caregiver, many scheduled visit days. The booking mirrors the CURRENT day, so the existing visit actions keep
working; the day rows are the record. Tests place the day windows relative to the real clock because the action endpoint reads it.
"""

from datetime import date, datetime, timedelta, timezone

import pytest

from app.core.security import decrypt, encrypt
from app.db.models.booking import Booking, BookingDispatchWave, BookingNotification, BookingStatus
from app.db.models.dropout import CaregiverDropout
from app.db.models.visit_day import BookingVisitDay
from app.services import dispatch, earnings, visit_days
from app.services.recurring_visits import RecurrenceError, create_recurring_booking
from app.tests.factories import auth_headers, make_admin, make_caregiver, make_patient
from app.tests.test_caregiver_earnings import txs

API = "/api/v1/booking"
ACTION = f"{API}/caregiver/action"
ADMIN = "/api/v1/admin/bookings"
TERMS = {"visit_share_percent": 70, "hold_hours": 24, "late_fee_share_percent": 80, "short_visit_min_percent": 50}
CODE = "4821"


@pytest.fixture(autouse=True)
def _no_dispatch(monkeypatch):
    monkeypatch.setattr(dispatch, "start_dispatch", lambda db, booking_id, now=None: None)


def recipe(**kw):
    base = {"pattern": "daily", "start_date": "2030-01-01", "end_date": "2030-01-30", "start_local": "09:00",
            "minutes_per_day": 240}
    base.update(kw)
    return base


def make_series(db, *, patient=None, n=3, **kw):
    """A paid recurring booking with ``n`` daily visits (the recipe is the 'dates' pattern)."""
    dates = [(date(2030, 1, 1) + timedelta(days=i)).isoformat() for i in range(n)]
    booking = create_recurring_booking(
        db, patient_id=(patient or make_patient(db)).id, service_type="nurse", assistance_type="home_visit",
        recurrence={"pattern": "dates", "dates": dates, "start_local": "09:00", "minutes_per_day": 240},
        patient_address="1 Test Close, Lekki", patient_latitude=6.4474, patient_longitude=3.4723, patient_city="Lagos",
        patient_state="Lagos", booking_for="myself", total_amount_kobo=10_000_000, service_fee_kobo=9_000_000,
        platform_fee_kobo=1_000_000, paid=True, earnings_terms=kw.pop("earnings_terms", TERMS))
    db.commit()
    return booking


def place(db, booking, first_start, step=timedelta(days=1)):
    """Move the day windows to real-clock times: day i starts at ``first_start + (i - 1) * step`` (four hours long)."""
    for d in visit_days.days_of(db, booking):
        d.starts_at = first_start + (d.day_index - 1) * step
        d.ends_at = d.starts_at + timedelta(hours=4)
    db.flush()
    visit_days.sync_to_day(booking, visit_days.current_day(visit_days.days_of(db, booking)))
    db.commit()


def assign(db, booking, cg):
    """What a caregiver's accept leaves behind (status, code), then the series hook."""
    booking.caregiver_id, booking.status, booking.dispatch_state = cg.id, BookingStatus.ACCEPTED, "matched"
    booking.visit_code_enc = encrypt(CODE)
    visit_days.on_assigned(db, booking)
    db.commit()


def accepted_series(db, cg=None, n=3, soon_minutes=30, **kw):
    cg = cg or make_caregiver(db)
    booking = make_series(db, n=n, **kw)
    place(db, booking, datetime.utcnow() + timedelta(minutes=soon_minutes))
    assign(db, booking, cg)
    return cg, booking


def act(client, booking, cg, action, **extra):
    return client.post(f"{ACTION}/{booking.id}", json={"action": action, **extra}, headers=auth_headers(cg.user))


def fresh(db, booking):
    db.expire_all()
    return db.get(Booking, booking.id)


def days(db, booking):
    db.expire_all()
    return db.query(BookingVisitDay).filter_by(booking_id=booking.id).order_by(BookingVisitDay.day_index).all()


def run_day(client, booking, cg, code=CODE, db=None):
    """Start the current day, pretend the caregiver was on site for the whole four hours, complete it."""
    assert act(client, booking, cg, "start", visit_code=code).status_code == 200
    from app.db.session import SessionLocal
    with SessionLocal() as other:  # age the start by four hours (the endpoint stamps the real clock)
        row = other.get(Booking, booking.id)
        aged = datetime.utcnow() - timedelta(hours=4)
        row.actual_start_time = aged
        day = visit_days.current_day(visit_days.days_of(other, row))
        day.actual_start_time = aged
        other.commit()
    r = act(client, booking, cg, "complete")
    assert r.status_code == 200, r.text
    return r.json()["booking"]


def move_current_day_into_the_start_gate(db, booking, minutes_from_now=10):
    d = visit_days.current_day(visit_days.days_of(db, booking))
    d.starts_at = datetime.utcnow() + timedelta(minutes=minutes_from_now)
    d.ends_at = d.starts_at + timedelta(hours=4)
    visit_days.sync_to_day(booking, d)
    db.commit()


# === the recipe ===========================================================================================================
def test_daily_for_30_days_is_30_windows_of_four_hours_at_the_local_start():
    windows = visit_days.expand(recipe())
    assert len(windows) == 30
    first = windows[0]
    assert first.day_date == date(2030, 1, 1) and first.ends_at - first.starts_at == timedelta(hours=4)
    assert first.starts_at == datetime(2030, 1, 1, 8, 0)  # 09:00 in Lagos (UTC+1) is 08:00 UTC, naive
    assert windows[-1].day_date == date(2030, 1, 30)


def test_selected_weekdays_keep_only_those_days():
    windows = visit_days.expand(recipe(pattern="weekdays", weekdays=[0, 2, 4], end_date="2030-01-14"))
    assert {w.day_date.weekday() for w in windows} == {0, 2, 4} and len(windows) == 6  # 2030-01-01 is a Tuesday


@pytest.mark.parametrize("per_week, offsets", [(1, [0]), (2, [0, 4]), (3, [0, 2, 5]), (4, [0, 2, 4, 5]), (7, list(range(7)))])
def test_n_visits_a_week_spread_over_each_seven_day_block(per_week, offsets):
    windows = visit_days.expand(recipe(pattern="per_week", visits_per_week=per_week, end_date="2030-01-21"))
    start = date(2030, 1, 1)
    assert [(w.day_date - start).days for w in windows] == [b * 7 + o for b in range(3) for o in offsets]


def test_an_explicit_list_of_dates_is_sorted_and_deduplicated():
    windows = visit_days.expand({"pattern": "dates", "dates": ["2030-02-03", "2030-02-01", "2030-02-01"],
                                 "start_local": "14:30", "minutes_per_day": 90})
    assert [w.day_date.isoformat() for w in windows] == ["2030-02-01", "2030-02-03"]
    assert windows[0].ends_at - windows[0].starts_at == timedelta(minutes=90)


@pytest.mark.parametrize("bad", [
    {"pattern": "monthly"}, {"minutes_per_day": 0}, {"minutes_per_day": 1441}, {"start_local": "9am"},
    {"end_date": "2029-12-31"}, {"pattern": "weekdays", "weekdays": []}, {"pattern": "weekdays", "weekdays": [7]},
    {"pattern": "per_week", "visits_per_week": 0}, {"pattern": "per_week", "visits_per_week": 8},
    {"tz": "Mars/Olympus"}, {"end_date": "2030-06-30"},  # 181 daily days: over the 93-day cap
    {"pattern": "dates", "dates": []}, {"start_date": "soon"}])
def test_a_bad_recipe_is_refused_with_a_reason(bad):
    with pytest.raises(RecurrenceError):
        visit_days.expand(recipe(**bad))


def test_the_stored_recipe_carries_the_span_and_the_count():
    stored = visit_days.normalise(recipe(pattern="weekdays", weekdays=[0], end_date="2030-01-30"))
    assert (stored["start_date"], stored["end_date"], stored["visit_days"], stored["tz"]) == (
        "2030-01-07", "2030-01-28", 4, "Africa/Lagos")  # the span is the first and last real visit day (2030-01-01 is a Tuesday)


# === creating a series ====================================================================================================
def test_a_series_is_one_pending_booking_with_one_row_per_day_and_the_first_day_on_the_booking(db):
    booking = make_series(db, n=3)
    assert (booking.status, booking.caregiver_id, booking.duration_minutes) == (BookingStatus.PENDING, None, 240)
    assert booking.recurrence["visit_days"] == 3 and booking.recurrence["pattern"] == "dates"
    rows = days(db, booking)
    assert [(d.day_index, d.status) for d in rows] == [(1, "scheduled"), (2, "scheduled"), (3, "scheduled")]
    assert (booking.scheduled_date, booking.scheduled_end_date) == (rows[0].starts_at, rows[0].ends_at)
    assert booking.visit_code_enc is None and all(d.visit_code_enc is None for d in rows)


def test_an_ordinary_booking_has_no_recurrence_and_no_day_rows_and_its_views_say_so(db, client):
    from app.tests.factories import make_booking
    cg = make_caregiver(db)
    patient = make_patient(db)
    b = make_booking(db, patient, cg, status=BookingStatus.ACCEPTED, visit_code="1234")
    assert b.recurrence is None and days(db, b) == []
    body = client.get(f"{API}/booking/{b.id}", headers=auth_headers(cg.user)).json()
    assert body["recurrence"] is None and body["visit_day"] is None
    home = client.get("/api/v1/caregiver/home", headers=auth_headers(cg.user))
    assert home.status_code == 200, home.text
    visit = (home.json()["today_visits"] + home.json()["upcoming_visits"])[0]
    assert visit["recurrence"] is None and visit["visit_day"] is None


# === accept once, then the day-aware actions ==============================================================================
def offer(db, booking, cg):
    db.add(BookingNotification(booking_id=booking.id, caregiver_id=cg.id, title="t", message="m", notification_type="new_booking"))
    db.commit()


def test_a_caregiver_accepts_the_whole_series_once_and_day_one_adopts_the_code(db, client):
    cg = make_caregiver(db)
    booking = make_series(db)
    place(db, booking, datetime.utcnow() + timedelta(hours=3))
    offer(db, booking, cg)
    r = act(client, booking, cg, "accept")
    assert r.status_code == 200, r.text
    body = r.json()["booking"]
    assert body["status"] == "accepted" and body["recurrence"]["visit_days"] == 3
    assert body["visit_day"]["day_index"] == 1 and body["visit_day"]["days_total"] == 3
    b = fresh(db, booking)
    rows = days(db, booking)
    assert b.caregiver_id == cg.id and rows[0].visit_code_enc == b.visit_code_enc is not None
    assert all(d.visit_code_enc is None for d in rows[1:])  # later days get their code when they become current
    assert [d.status for d in rows] == ["scheduled"] * 3
    again = act(client, booking, make_caregiver(db), "accept")
    assert again.status_code == 403  # nobody else was offered it, and it is taken


def test_a_whole_day_on_my_way_arrived_start_complete_then_the_next_day_is_current(db, client, monkeypatch):
    cg, booking = accepted_series(db)
    seen = []
    monkeypatch.setattr(earnings, "on_visit_day_completed", lambda db_, b, d, now: seen.append((d.day_index, d.status, b.status)))
    day1_code = fresh(db, booking).visit_code_enc

    assert act(client, booking, cg, "on_my_way", visit_day=1).status_code == 200
    assert act(client, booking, cg, "arrived", visit_day=1).status_code == 200
    d1 = days(db, booking)[0]
    assert d1.on_my_way_at is not None and d1.arrived_at is not None and d1.status == "scheduled"
    assert fresh(db, booking).status == BookingStatus.EN_ROUTE

    wrong = act(client, booking, cg, "start", visit_code="0000")
    assert wrong.status_code == 400 and days(db, booking)[0].status == "scheduled"
    assert act(client, booking, cg, "start", visit_code=CODE).status_code == 200
    d1 = days(db, booking)[0]
    assert d1.status == "in_progress" and d1.caregiver_id == cg.id and d1.actual_start_time is not None
    assert fresh(db, booking).status == BookingStatus.IN_PROGRESS

    done = act(client, booking, cg, "complete", visit_day=1).json()["booking"]
    assert seen == [(1, "completed", BookingStatus.IN_PROGRESS)]  # the per-day event fired once, inside the transaction
    d1, d2, d3 = days(db, booking)
    assert (d1.status, d2.status, d3.status) == ("completed", "scheduled", "scheduled") and d1.actual_end_time is not None
    b = fresh(db, booking)
    assert b.status == BookingStatus.ACCEPTED and (b.scheduled_date, b.scheduled_end_date) == (d2.starts_at, d2.ends_at)
    assert b.on_my_way_at is None and b.arrived_at is None
    assert b.visit_code_enc == d2.visit_code_enc and b.visit_code_enc != day1_code  # a new code for the new day
    assert done["visit_day"]["day_index"] == 2 and done["visit_day"]["days_completed"] == 1
    assert txs(db, cg, type="earning") == []  # nothing is credited until the series closes


def test_the_last_day_closes_the_series_and_credits_one_earning(db, client):
    cg, booking = accepted_series(db, n=2)
    run_day(client, booking, cg)
    move_current_day_into_the_start_gate(db, booking)
    code2 = decrypt(fresh(db, booking).visit_code_enc)
    body = run_day(client, booking, cg, code=code2)
    b = fresh(db, booking)
    assert b.status == BookingStatus.COMPLETED and body["status"] == "completed"
    assert [d.status for d in days(db, booking)] == ["completed", "completed"]
    [tx] = txs(db, cg, type="earning")
    assert tx.amount == earnings.share(9_000_000, 70) and tx.status == "pending_clearance"
    assert act(client, booking, cg, "complete").status_code in (409, 403)  # nothing left to complete
    assert len(txs(db, cg, type="earning")) == 1


def test_chat_stays_open_for_the_series_and_closes_a_day_after_it_completes(db, client):
    from app.services import visit_windows
    cg, booking = accepted_series(db, n=2)
    run_day(client, booking, cg)
    assert visit_windows.chat_window(fresh(db, booking), datetime.utcnow()).open is True
    move_current_day_into_the_start_gate(db, booking)
    run_day(client, booking, cg, code=decrypt(fresh(db, booking).visit_code_enc))
    b = fresh(db, booking)
    window = visit_windows.chat_window(b, b.actual_end_time + timedelta(hours=25))
    assert window.open is False and visit_windows.chat_window(b, b.actual_end_time + timedelta(hours=23)).open is True


def test_a_note_can_start_after_any_day_for_the_usual_grace_and_not_for_an_ordinary_accepted_booking(db, client):
    from app.services import visit_windows
    cg, booking = accepted_series(db, n=2)
    run_day(client, booking, cg)
    b = fresh(db, booking)
    assert b.status == BookingStatus.ACCEPTED
    grace = timedelta(minutes=120)
    assert visit_windows.can_start_note(cg, b, b.actual_end_time + grace - timedelta(minutes=1)) is True
    assert visit_windows.can_start_note(cg, b, b.actual_end_time + grace + timedelta(minutes=1)) is False
    ordinary = Booking(status=BookingStatus.ACCEPTED, recurrence=None, actual_end_time=b.actual_end_time)
    assert visit_windows.can_start_note(cg, ordinary, b.actual_end_time) is False


# === the guards ===========================================================================================================
def test_a_stale_day_is_refused_with_a_code_and_changes_nothing(db, client):
    cg, booking = accepted_series(db)
    r = act(client, booking, cg, "on_my_way", visit_day=2)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_day_not_current"
    assert fresh(db, booking).status == BookingStatus.ACCEPTED and days(db, booking)[0].on_my_way_at is None


def test_start_is_refused_before_the_day_s_gate_for_a_series(db, client):
    cg, booking = accepted_series(db, soon_minutes=300)  # starts in five hours: the gate opens an hour before
    r = act(client, booking, cg, "start", visit_code=CODE)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_day_not_started_yet"
    assert days(db, booking)[0].status == "scheduled"


def test_a_caregiver_cannot_cancel_while_a_day_is_in_progress(db, client):
    cg, booking = accepted_series(db)
    assert act(client, booking, cg, "start", visit_code=CODE).status_code == 200
    r = act(client, booking, cg, "cancel")
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_day_in_progress"
    assert fresh(db, booking).caregiver_id == cg.id


def test_reschedule_of_a_series_is_refused_clearly(db, client):
    cg, booking = accepted_series(db, soon_minutes=60 * 72)
    patient_user = booking.patient.user
    r = client.post(f"{API}/{booking.id}/reschedule", headers=auth_headers(patient_user),
                    json={"new_scheduled_date": (datetime.utcnow() + timedelta(days=10)).isoformat()})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "series_not_reschedulable"
    listed = client.get(f"{API}/patient/bookings", headers=auth_headers(patient_user)).json()[0]
    assert listed["can_reschedule"] is False


def test_the_patient_cannot_cancel_a_series_in_the_app(db, client):
    cg, booking = accepted_series(db, soon_minutes=60 * 72)
    h = auth_headers(booking.patient.user)
    for r in (client.get(f"{API}/{booking.id}/cancel-terms", headers=h), client.post(f"{API}/{booking.id}/cancel", headers=h)):
        assert r.status_code == 409 and r.json()["detail"]["code"] == "series_not_cancellable_by_patient"
    assert fresh(db, booking).status == BookingStatus.ACCEPTED


# === missed days and attendance ===========================================================================================
def long_ago(db, booking, *, completed=0, caregiver=None):
    """Put every day far in the past; the first ``completed`` days were worked (4 h on site), the rest are untouched."""
    base = datetime.utcnow() - timedelta(days=10)
    for d in visit_days.days_of(db, booking):
        d.starts_at, d.ends_at = base + timedelta(days=d.day_index), base + timedelta(days=d.day_index, hours=4)
        if d.day_index <= completed:
            d.status, d.caregiver_id = "completed", caregiver.id
            d.actual_start_time, d.actual_end_time = d.starts_at, d.ends_at
    db.commit()


def test_the_sweep_marks_a_day_missed_only_after_the_grace_and_moves_the_mirror_on(db):
    cg, booking = accepted_series(db, n=2)
    d1 = days(db, booking)[0]
    d1.starts_at = datetime.utcnow() - timedelta(hours=6)
    d1.ends_at = d1.starts_at + timedelta(hours=4)  # ended two hours ago
    db.commit()
    assert visit_days.sweep_missed(db, datetime.utcnow() - timedelta(minutes=90)) == 0  # inside the grace an hour after the end
    assert visit_days.sweep_missed(db) == 1
    d1, d2 = days(db, booking)
    assert (d1.status, d1.caregiver_id, d2.status) == ("missed", cg.id, "scheduled")
    b = fresh(db, booking)
    assert b.status == BookingStatus.ACCEPTED and b.scheduled_date == d2.starts_at
    assert visit_days.sweep_missed(db) == 0  # idempotent


def test_a_day_left_in_progress_is_never_marked_missed(db, client):
    cg, booking = accepted_series(db, n=2)
    assert act(client, booking, cg, "start", visit_code=CODE).status_code == 200
    d1 = days(db, booking)[0]
    d1.ends_at = datetime.utcnow() - timedelta(hours=5)
    d1.starts_at = d1.ends_at - timedelta(hours=4)
    db.commit()
    assert visit_days.sweep_missed(db) == 0 and days(db, booking)[0].status == "in_progress"


def test_a_series_nobody_attended_closes_cancelled_with_no_earning(db):
    cg, booking = accepted_series(db, n=2)
    long_ago(db, booking)
    assert visit_days.sweep_missed(db) == 2
    b = fresh(db, booking)
    assert (b.status, b.cancel_reason) == (BookingStatus.CANCELLED, "series_not_attended") and b.refund_required is False
    assert txs(db, cg, type="earning") == []


@pytest.mark.parametrize("worked, total, held", [(1, 4, True), (2, 4, False), (3, 4, False), (1, 3, True), (2, 3, False)])
def test_short_attendance_holds_the_one_earning_and_exactly_the_threshold_does_not(db, worked, total, held):
    cg, booking = accepted_series(db, n=total)
    long_ago(db, booking, completed=worked, caregiver=cg)
    assert visit_days.sweep_missed(db) == total - worked
    b = fresh(db, booking)
    assert b.status == BookingStatus.COMPLETED
    [tx] = txs(db, cg, type="earning")
    if held:
        assert tx.status == "held" and tx.status_reason == visit_days.attendance_hold_reason(50)
    else:
        assert tx.status == "pending_clearance"


def test_a_short_day_does_not_count_as_attended(db, client):
    """Day 1 was worked for 30 of 240 minutes (short), day 2 was missed by the caregiver, day 3 is a full day: one attended day
    of three scheduled is 33 %, held. If the short day counted as attended it would be 2 of 3 and clear."""
    cg, booking = accepted_series(db, n=3)
    d1, d2, d3 = days(db, booking)
    d1.status, d1.caregiver_id = "completed", cg.id
    d1.actual_start_time = datetime.utcnow() - timedelta(days=2, hours=5)
    d1.actual_end_time = d1.actual_start_time + timedelta(minutes=30)
    d1.starts_at, d1.ends_at = d1.actual_start_time, d1.actual_start_time + timedelta(hours=4)
    d2.status, d2.caregiver_id = "missed", cg.id
    d2.starts_at, d2.ends_at = datetime.utcnow() - timedelta(days=1, hours=5), datetime.utcnow() - timedelta(days=1, hours=1)
    d3.starts_at = datetime.utcnow() - timedelta(minutes=5)
    d3.ends_at = d3.starts_at + timedelta(hours=4)
    visit_days.sync_to_day(booking, d3)
    db.commit()
    run_day(client, booking, cg, code=CODE)
    [tx] = txs(db, cg, type="earning")
    assert tx.status == "held" and tx.status_reason == visit_days.attendance_hold_reason(50)


def test_exactly_half_attended_is_not_held(db):
    cg, booking = accepted_series(db, n=2)
    long_ago(db, booking, completed=1, caregiver=cg)
    visit_days.sweep_missed(db)
    assert txs(db, cg, type="earning")[0].status == "pending_clearance"


# === drop-out and replacement =============================================================================================
def test_a_caregiver_who_drops_out_mid_series_hands_the_remaining_days_to_a_replacement_and_finance_splits_the_money(db, client):
    a, booking = accepted_series(db, n=3)
    run_day(client, booking, a)
    move_current_day_into_the_start_gate(db, booking)
    assert act(client, booking, a, "cancel").status_code == 200
    b = fresh(db, booking)
    assert (b.status, b.caregiver_id, b.visit_code_enc, b.dispatch_state, b.dropout_state) == (
        BookingStatus.PENDING, None, None, "dispatching", None)
    assert db.query(CaregiverDropout).filter_by(booking_id=b.id, caregiver_id=a.id).count() == 1
    d1, d2, d3 = days(db, booking)
    assert (d1.status, d1.caregiver_id, d2.status, d3.status) == ("completed", a.id, "scheduled", "scheduled")
    assert b.scheduled_date == d2.starts_at

    replacement = make_caregiver(db)
    offer(db, booking, replacement)
    assert act(client, booking, a, "accept").status_code == 403  # never offered again to whoever dropped
    assert act(client, booking, replacement, "accept").status_code == 200
    code2 = decrypt(fresh(db, booking).visit_code_enc)
    run_day(client, booking, replacement, code=code2)
    move_current_day_into_the_start_gate(db, booking)
    run_day(client, booking, replacement, code=decrypt(fresh(db, booking).visit_code_enc))
    assert fresh(db, booking).status == BookingStatus.COMPLETED
    assert visit_days.completed_days_by_caregiver(db, fresh(db, booking)) == {a.id: 1, replacement.id: 2}
    [tx] = txs(db, caregiver=None, type="earning")
    assert tx.caregiver_id == replacement.id and tx.status == "held" and tx.status_reason == visit_days.HOLD_CHANGED_HANDS


def test_a_series_that_ends_with_nobody_on_it_credits_the_last_worker_held(db, client):
    a, booking = accepted_series(db, n=2)
    run_day(client, booking, a)
    move_current_day_into_the_start_gate(db, booking)
    assert act(client, booking, a, "cancel").status_code == 200
    d2 = days(db, booking)[1]
    d2.starts_at, d2.ends_at = datetime.utcnow() - timedelta(hours=8), datetime.utcnow() - timedelta(hours=4)
    db.commit()
    assert visit_days.sweep_missed(db) == 1
    b = fresh(db, booking)
    assert b.status == BookingStatus.COMPLETED and b.caregiver_id == a.id
    [tx] = txs(db, a, type="earning")
    assert tx.status == "held" and tx.status_reason == visit_days.HOLD_UNSTAFFED_TAIL
    assert days(db, booking)[1].status == "missed" and days(db, booking)[1].caregiver_id is None


# === admin ================================================================================================================
def test_admin_sees_the_recipe_and_every_day_and_never_a_code(db, client):
    cg, booking = accepted_series(db, n=3)
    run_day(client, booking, cg)
    h = auth_headers(make_admin(db, ["super_admin"], password=None))
    detail = client.get(f"{ADMIN}/{booking.id}", headers=h)
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["recurrence"]["pattern"] == "dates" and [d["status"] for d in body["visit_days"]] == [
        "completed", "scheduled", "scheduled"]
    assert body["visit_days"][0]["caregiver_id"] == str(cg.id) and "visit_code" not in str(body["visit_days"]).lower()


def test_an_ordinary_booking_shows_no_days_to_admin(db, client):
    from app.tests.factories import make_booking
    b = make_booking(db, make_patient(db), make_caregiver(db), status=BookingStatus.ACCEPTED)
    h = auth_headers(make_admin(db, ["super_admin"], password=None))
    body = client.get(f"{ADMIN}/{b.id}", headers=h).json()
    assert body["recurrence"] is None and body["visit_days"] == []


def test_admin_cancel_cancels_the_days_that_have_not_happened_and_keeps_the_worked_ones(db, client):
    cg, booking = accepted_series(db, n=3)
    run_day(client, booking, cg)
    h = auth_headers(make_admin(db, ["super_admin"], password=None))
    r = client.post(f"{ADMIN}/{booking.id}/cancel", headers=h,
                    json={"reason_code": "duplicate", "reason": "test", "refund": "none"})
    assert r.status_code == 200, r.text
    assert [d.status for d in days(db, booking)] == ["completed", "cancelled", "cancelled"]
    assert fresh(db, booking).status == BookingStatus.CANCELLED


def test_admin_cannot_correct_the_status_of_a_series_as_a_whole(db, client):
    cg, booking = accepted_series(db)
    h = auth_headers(make_admin(db, ["super_admin"], password=None))
    r = client.post(f"{ADMIN}/{booking.id}/correct-status", headers=h, json={"status": "completed", "reason": "forgot to check out"})
    assert r.status_code == 409 and fresh(db, booking).status == BookingStatus.ACCEPTED


def test_an_admin_assignment_of_a_pending_series_gives_the_current_day_the_code(db):
    from app.services.admin_bookings import AdminBookingService
    booking = make_series(db)
    place(db, booking, datetime.utcnow() + timedelta(hours=5))
    cg = make_caregiver(db)
    booking = db.get(Booking, booking.id)
    AdminBookingService(db)._accept_effects(booking, cg.id, datetime.utcnow(), "assigned_by_admin")
    db.commit()
    d1 = days(db, booking)[0]
    assert d1.visit_code_enc == fresh(db, booking).visit_code_enc is not None


# === the caregiver app ====================================================================================================
def test_home_shows_a_series_as_todays_visit_with_its_day_and_counts(db, client):
    cg, booking = accepted_series(db, n=3, soon_minutes=20)
    run_day(client, booking, cg)
    h = auth_headers(cg.user)
    home = client.get("/api/v1/caregiver/home", headers=h).json()
    entries = home["today_visits"] + home["upcoming_visits"]
    assert len(entries) == 1 and entries[0]["id"] == str(booking.id)
    assert entries[0]["visit_day"]["day_index"] == 2 and entries[0]["visit_day"]["days_completed"] == 1
    assert entries[0]["recurrence"]["visit_days"] == 3


def test_an_offered_series_carries_its_recipe_so_the_caregiver_sees_what_they_accept(db, client):
    cg = make_caregiver(db)
    booking = make_series(db)
    place(db, booking, datetime.utcnow() + timedelta(hours=3))
    offer(db, booking, cg)
    home = client.get("/api/v1/caregiver/home", headers=auth_headers(cg.user)).json()
    assert home["open_offers"][0]["recurrence"]["visit_days"] == 3


# === notes across days: late offline sync and append-only (care notes #99) ===============================================
def _day_one_long_ago(db, booking, cg):
    """Day 1 was worked 9 h to 5 h ago (past the 2 h note grace), the booking sits `accepted` waiting for day 2."""
    d1, d2, _ = days(db, booking)  # one fetch: days() expires the session, which would drop an unflushed change
    d1.status, d1.caregiver_id = "completed", cg.id
    d1.actual_start_time, d1.actual_end_time = datetime.utcnow() - timedelta(hours=9), datetime.utcnow() - timedelta(hours=5)
    b = db.get(Booking, booking.id)
    b.actual_start_time, b.actual_end_time = d1.actual_start_time, d1.actual_end_time
    d2.starts_at = datetime.utcnow() + timedelta(hours=20)
    d2.ends_at = d2.starts_at + timedelta(hours=4)
    visit_days.sync_to_day(b, d2)
    db.commit()


def test_a_note_written_on_day_one_still_syncs_between_days_and_stays_append_only(db, client):
    cg, booking = accepted_series(db, n=3)
    _day_one_long_ago(db, booking, cg)
    h = auth_headers(cg.user)
    url = f"{API}/notes/{booking.id}/create"
    inside_day_one = (datetime.utcnow() - timedelta(hours=7)).isoformat()
    r = client.post(url, headers=h, json={"title": "Day 1", "content": "Wrote this on the phone", "client_created_at": inside_day_one})
    assert r.status_code == 200, r.text  # the booking is `accepted` now, yet the note belongs to day 1's window
    note_id = r.json()["id"]
    between_days = (datetime.utcnow() - timedelta(hours=3)).isoformat()  # after day 1 plus the grace, before day 2
    refused = client.post(url, headers=h, json={"title": "Gap", "content": "x", "client_created_at": between_days})
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "visit_not_active"
    for method in (client.put, client.delete):  # append-only holds for a series exactly as for any booking
        final = method(f"{API}/notes/{booking.id}/{note_id}", headers=h, **({"json": {"title": "edit", "content": "edit"}} if method is client.put else {}))
        assert final.status_code == 409, final.text


def test_a_late_note_must_be_inside_a_day_this_caregiver_worked(db, client):
    cg, booking = accepted_series(db, n=3)
    _day_one_long_ago(db, booking, cg)
    other = make_caregiver(db)
    b = fresh(db, booking)
    inside = datetime.utcnow() - timedelta(hours=7)
    assert visit_days.written_during_a_day(db, b, cg.id, inside) is True
    assert visit_days.written_during_a_day(db, b, other.id, inside) is False  # another person's day
    assert visit_days.written_during_a_day(db, b, cg.id, datetime.utcnow() - timedelta(hours=10)) is False  # before the day began
    just_after = datetime.utcnow() - timedelta(hours=5) + timedelta(minutes=119)
    assert visit_days.written_during_a_day(db, b, cg.id, just_after) is True  # inside the grace
    assert visit_days.written_during_a_day(db, b, cg.id, just_after, grace_ok=False) is False  # a non-nurse route has no grace


def test_a_cancelled_series_or_day_takes_no_late_entry(db, client):
    cg, booking = accepted_series(db, n=3)
    _day_one_long_ago(db, booking, cg)
    inside = datetime.utcnow() - timedelta(hours=7)
    b = fresh(db, booking)
    d1 = days(db, booking)[0]
    d1.status = "cancelled"  # e.g. an admin cancelled the series while the day was open: a start stamp, no end
    d1.actual_end_time = None
    db.commit()
    assert visit_days.written_during_a_day(db, fresh(db, booking), cg.id, inside) is False
    d1 = days(db, booking)[0]
    d1.status, d1.actual_end_time = "completed", datetime.utcnow() - timedelta(hours=5)
    b = fresh(db, booking)
    b.status = BookingStatus.CANCELLED
    db.commit()
    from app.services import offline_entries
    assert offline_entries.late_entry_allowed(cg, fresh(db, booking), inside, datetime.utcnow()) is False
