"""A patient moves ONE visit day of a recurring booking (``app/services/series_reschedule.py``).

Service calls take an explicit ``now`` so the 12 hour and 28 day boundaries are tested to the second; the HTTP tests use the real
clock. The default series has five visit days on odd December dates (5, 7, 9, 11, 13) at 09:00 Lagos (08:00 UTC), so the even
dates are free to move into. ``NOW`` is 2026-12-01 12:00 UTC.
"""

from datetime import date, datetime, timedelta

import pytest

from app.db.models.booking import Booking, BookingDispatchWave, BookingNotification, BookingReschedule, BookingStatus, PaymentStatus
from app.db.models.caregiver import CaregiverTransaction
from app.db.models.push_token import PushToken
from app.db.models.visit_day import BookingVisitDay
from app.services import booking_reschedule, dispatch, series_reschedule as sr, visit_days
from app.services.patient_booking_cancel import PatientCancelError
from app.services.recurring_visits import create_recurring_booking
from app.tests.factories import auth_headers, make_booking, make_caregiver, make_patient
from app.tests.policy_helpers import set_policy
from app.tests.test_recurring_visits import TERMS, assign

API = "/api/v1/booking"
NOW = datetime(2026, 12, 1, 12, 0, 0)
TOTAL = 10_000_000
ODD_DAYS = [date(2026, 12, d) for d in (5, 7, 9, 11, 13)]


@pytest.fixture(autouse=True)
def _env(db, monkeypatch):
    set_policy(db)   # the defaults: 12 hours, 2 free, 28 days
    monkeypatch.setattr(dispatch, "start_dispatch", lambda db, booking_id, now=None: None)


def at(day: date, hour: int = 9, minute: int = 0) -> datetime:
    """The naive-UTC moment of a Lagos (UTC+1) wall-clock time."""
    return datetime(day.year, day.month, day.day, hour, minute) - timedelta(hours=1)


def build(db, dates=None, *, patient=None, caregiver=True, paid=True):
    patient = patient or make_patient(db)
    booking = create_recurring_booking(
        db, patient_id=patient.id, service_type="nurse", assistance_type="home_visit",
        recurrence={"pattern": "dates", "dates": [d.isoformat() for d in (dates or ODD_DAYS)], "start_local": "09:00",
                    "minutes_per_day": 240},
        patient_address="1 Test Close, Lekki", patient_latitude=6.4474, patient_longitude=3.4723, patient_city="Lagos",
        patient_state="Lagos", booking_for="myself", total_amount_kobo=TOTAL, service_fee_kobo=9_000_000,
        platform_fee_kobo=1_000_000, paid=paid, earnings_terms=TERMS)
    db.commit()
    cg = None
    if caregiver:
        cg = make_caregiver(db)
        assign(db, booking, cg)
    return patient, cg, booking


def day_of(db, booking, index) -> BookingVisitDay:
    """The day that is now ``index``-th in the stored order (indexes move when open days are renumbered)."""
    db.expire_all()
    return db.query(BookingVisitDay).filter_by(booking_id=booking.id, day_index=index).one()


def all_days(db, booking):
    db.expire_all()
    return db.query(BookingVisitDay).filter_by(booking_id=booking.id).order_by(BookingVisitDay.day_index).all()


def go(db, patient, booking, day, new, now=NOW, **kw):
    return sr.reschedule(db, patient.user, booking.id, day.id, new, now=now, **kw)


def code_of(call):
    with pytest.raises(PatientCancelError) as err:
        call()
    return err.value.code


def reload(db, booking) -> Booking:
    db.expire_all()
    return db.get(Booking, booking.id)


def history(db, booking):
    db.expire_all()
    return db.query(BookingReschedule).filter_by(booking_id=booking.id).order_by(BookingReschedule.created_at).all()


# --- the happy path: one day moves, the caregiver stays ----------------------------------------------------------------
def test_one_day_moves_and_nothing_else_does(db, expo):
    patient, cg, booking = build(db)
    db.add(PushToken(user_id=cg.user_id, token="ExponentPushToken[series]", platform="ios"))
    db.commit()
    day2 = day_of(db, booking, 2)
    before = {d.id: (d.starts_at, d.ends_at, d.status) for d in all_days(db, booking) if d.id != day2.id}
    new = at(date(2026, 12, 8), 14)

    result = go(db, patient, booking, day2, new)

    moved = all_days(db, booking)
    row = next(d for d in moved if d.id == day2.id)
    assert (row.starts_at, row.ends_at, row.day_date) == (new, new + timedelta(hours=4), date(2026, 12, 8))   # same length
    assert {d.id: (d.starts_at, d.ends_at, d.status) for d in moved if d.id != day2.id} == before            # the rest untouched
    b = reload(db, booking)
    assert (b.status, b.caregiver_id, b.dispatch_state) == (BookingStatus.ACCEPTED, cg.id, "matched")      # kept, not re-dispatched
    assert b.reschedule_count == 0   # the whole-booking counter is not used by a day move
    assert db.query(BookingDispatchWave).filter_by(booking_id=booking.id).count() == 0
    assert (b.total_amount_kobo, b.payment_status) == (TOTAL, PaymentStatus.PAID)
    assert db.query(CaregiverTransaction).filter_by(booking_id=booking.id).count() == 0   # no earning appeared or went
    payload = result.as_dict()
    assert payload["already_rescheduled"] is False and payload["caregiver_kept"] is True
    assert payload["visit_day"]["starts_at"] == new and payload["previous_starts_at"] == at(date(2026, 12, 7))
    assert payload["reschedules_used"] == 1 and payload["reschedules_left"] == 1
    assert payload["price"]["handling"] == "none" and payload["price"]["difference_kobo"] == 0
    assert payload["price"]["new_amount_kobo"] == TOTAL


def test_the_caregiver_is_told_by_a_notice_and_a_push_and_keeps_the_job(db, expo):
    patient, cg, booking = build(db)
    db.add(PushToken(user_id=cg.user_id, token="ExponentPushToken[series]", platform="ios"))
    db.commit()
    go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)))
    notice = db.query(BookingNotification).filter_by(booking_id=booking.id, caregiver_id=cg.id,
                                                      notification_type="booking_update").one()
    assert notice.response == "info" and "visit day" in notice.message.lower()   # not a "new request"
    assert "Mon 7 Dec, 09:00" in notice.message and "Tue 8 Dec, 09:00" in notice.message   # in the series' own time zone
    assert any(m["to"] == "ExponentPushToken[series]" and m["data"] == {"type": sr.PUSH_TYPE, "booking_id": str(booking.id)}
               for m in expo.messages)
    # the patient's details never travel in the push
    assert all("Lekki" not in str(m) for m in expo.messages)


def test_the_notice_names_the_client_and_the_new_date_the_push_only_the_date(db, expo):
    # Sim pass 2, L-5: with two series she could not tell which one moved. The in-app notice names the client; the push (lock
    # screen) carries the new date and the booking code, never the client's name.
    patient, cg, booking = build(db)
    db.add(PushToken(user_id=cg.user_id, token="ExponentPushToken[series-l5]", platform="ios"))
    db.commit()
    go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)))
    notice = db.query(BookingNotification).filter_by(booking_id=booking.id, notification_type="booking_update").one()
    assert patient.full_name in notice.message and "Tue 8 Dec, 09:00" in notice.message
    (push,) = [m for m in expo.messages if m["to"] == "ExponentPushToken[series-l5]"]
    assert "Tue 8 Dec, 09:00" in push["body"] and booking.booking_code in push["body"]
    assert patient.full_name not in str(push)


def test_the_audit_row_records_the_move_without_a_price_or_a_released_caregiver(db):
    patient, cg, booking = build(db)
    go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)), request_id="req-1")
    (row,) = history(db, booking)
    assert (row.old_scheduled_date, row.new_scheduled_date) == (at(date(2026, 12, 7)), at(date(2026, 12, 8)))
    assert (row.price_handling, row.price_difference_kobo, row.released_caregiver_id) == ("none", 0, None)
    assert (row.requested_by_user_id, row.request_id) == (patient.user.id, "req-1")
    assert booking_reschedule.credit_owed_kobo(db, booking.id) == 0


# --- the order of the days and the mirror ---------------------------------------------------------------------------------
def test_open_days_are_renumbered_in_date_order_when_one_jumps_over_another(db):
    patient, cg, booking = build(db)
    ids = [d.id for d in all_days(db, booking)]               # d1..d5 by date
    go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 12)))   # d2 now after d4, before d5
    assert [d.id for d in all_days(db, booking)] == [ids[0], ids[2], ids[3], ids[1], ids[4]]
    assert [d.day_index for d in all_days(db, booking)] == [1, 2, 3, 4, 5]
    assert [d.day_date for d in all_days(db, booking)] == sorted(d.day_date for d in all_days(db, booking))
    b = reload(db, booking)
    assert b.scheduled_date == at(date(2026, 12, 5))   # day 1 is still the current day


def test_moving_the_current_day_past_the_next_re_points_the_mirror_and_the_code(db):
    patient, cg, booking = build(db)
    first, second = day_of(db, booking, 1), day_of(db, booking, 2)
    old_code = reload(db, booking).visit_code_enc
    go(db, patient, booking, first, at(date(2026, 12, 12)))
    b = reload(db, booking)
    current = visit_days.current_day(all_days(db, booking))
    assert current.id == second.id and current.day_index == 1
    assert (b.scheduled_date, b.scheduled_end_date) == (second.starts_at, second.ends_at)
    assert b.visit_code_enc == current.visit_code_enc and b.visit_code_enc is not None
    assert b.visit_code_enc != old_code   # each day has its own code
    assert (b.status, b.on_my_way_at, b.arrived_at) == (BookingStatus.ACCEPTED, None, None)


def test_moving_the_current_day_without_passing_the_next_just_moves_the_mirror(db):
    patient, cg, booking = build(db)
    first = day_of(db, booking, 1)
    new = at(date(2026, 12, 6), 15)
    go(db, patient, booking, first, new)
    b = reload(db, booking)
    assert (b.scheduled_date, b.scheduled_end_date) == (new, new + timedelta(hours=4))
    assert [d.day_index for d in all_days(db, booking)] == [1, 2, 3, 4, 5] and all_days(db, booking)[0].id == first.id


def test_finished_days_keep_their_numbers(db):
    patient, cg, booking = build(db)
    first = day_of(db, booking, 1)
    first.status = "completed"
    db.commit()
    ids = [d.id for d in all_days(db, booking)]
    go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 12)))
    after = all_days(db, booking)
    assert [d.id for d in after] == [ids[0], ids[2], ids[3], ids[1], ids[4]]
    assert [d.day_index for d in after] == [1, 2, 3, 4, 5] and after[0].status == "completed"
    assert reload(db, booking).scheduled_date == after[1].starts_at   # the mirror follows the first OPEN day


# --- the free window: more than 12 hours -------------------------------------------------------------------------------
def _start_day_at(db, booking, index, start):
    d = day_of(db, booking, index)
    d.starts_at, d.ends_at, d.day_date = start, start + timedelta(hours=4), start.date()
    if index == 1:
        visit_days.sync_to_day(booking, d)
    db.commit()


@pytest.mark.parametrize("start_in_s, allowed", [
    (12 * 3600 + 1, True),   # one second over 12 h
    (12 * 3600, False),      # exactly 12 h: not offered
    (3 * 3600, False),
])
def test_the_free_window_is_strictly_more_than_12_hours(db, start_in_s, allowed):
    patient, cg, booking = build(db)
    _start_day_at(db, booking, 1, NOW + timedelta(seconds=start_in_s))
    new = at(date(2026, 12, 12))
    if allowed:
        assert go(db, patient, booking, day_of(db, booking, 1), new).day.starts_at == new
    else:
        assert code_of(lambda: go(db, patient, booking, day_of(db, booking, 1), new)) == "reschedule_window_closed"
        assert history(db, booking) == []


def test_the_window_comes_from_the_admin_setting(db):
    patient, cg, booking = build(db)
    set_policy(db, reschedule_free_hours=24 * 5)   # day 1 is 4 days away
    assert code_of(lambda: go(db, patient, booking, day_of(db, booking, 1), at(date(2026, 12, 12)))) == "reschedule_window_closed"
    set_policy(db, reschedule_free_hours=6)
    assert go(db, patient, booking, day_of(db, booking, 1), at(date(2026, 12, 12))).day.day_date == date(2026, 12, 12)


# --- each day has its own free reschedules -----------------------------------------------------------------------------------
def test_a_day_has_two_free_reschedules_and_each_day_has_its_own(db):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    go(db, patient, booking, d2, at(date(2026, 12, 8)), now=NOW)
    go(db, patient, booking, d2, at(date(2026, 12, 10)), now=NOW + timedelta(minutes=1))
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 12)), now=NOW + timedelta(minutes=2))) == "reschedule_limit_reached"
    # another day of the same booking is untouched by that
    d3 = next(d for d in all_days(db, booking) if d.day_date == date(2026, 12, 9))
    result = go(db, patient, booking, d3, at(date(2026, 12, 6)), now=NOW + timedelta(minutes=3))
    assert result.as_dict()["reschedules_used"] == 1


def test_moving_back_to_the_original_time_still_counts(db):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    go(db, patient, booking, d2, at(date(2026, 12, 8)), now=NOW)
    back = go(db, patient, booking, d2, at(date(2026, 12, 7)), now=NOW + timedelta(minutes=1))
    assert back.as_dict()["reschedules_used"] == 2 and back.as_dict()["reschedules_left"] == 0
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 10)), now=NOW + timedelta(minutes=2))) == "reschedule_limit_reached"


def test_two_days_that_swap_times_do_not_inherit_each_others_history(db):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    d3 = day_of(db, booking, 3)
    go(db, patient, booking, d2, at(date(2026, 12, 8)), now=NOW)                          # d2: 7 -> 8, frees the 7th
    go(db, patient, booking, d3, at(date(2026, 12, 7)), now=NOW + timedelta(minutes=1))   # d3: 9 -> 7, takes it
    rows = sr._history_rows(db, booking)
    assert [len(sr.day_chain(rows, d)) for d in (d2, d3)] == [1, 1]


def test_the_limit_comes_from_the_admin_setting(db):
    patient, cg, booking = build(db)
    set_policy(db, reschedule_max_free=1)
    d2 = day_of(db, booking, 2)
    go(db, patient, booking, d2, at(date(2026, 12, 8)))
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 10)), now=NOW + timedelta(minutes=1))) == "reschedule_limit_reached"


# --- the new time: the series' rules -----------------------------------------------------------------------------------------
@pytest.mark.parametrize("new, status, code", [
    (at(date(2026, 12, 7)), 422, "same_time"),
    (NOW + timedelta(hours=12), 422, "new_time_too_soon"),
    (NOW + timedelta(days=28, seconds=1), 422, "new_time_too_far"),
    (at(date(2026, 12, 4)), 422, "new_time_outside_series"),     # the day before the first date
    (at(date(2026, 12, 14)), 422, "new_time_outside_series"),    # the day after the last date
    (at(date(2026, 12, 9), 15), 422, "another_visit_that_day"),   # another visit is on that date
    (at(date(2026, 12, 8), 8), None, None),                       # free
])
def test_the_new_time_must_fit_the_series(db, new, status, code):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    if code is None:
        assert go(db, patient, booking, d2, new).day.starts_at == new
        return
    with pytest.raises(PatientCancelError) as err:
        go(db, patient, booking, d2, new)
    assert (err.value.status_code, err.value.code) == (status, code)
    assert history(db, booking) == [] and day_of(db, booking, 2).starts_at == at(date(2026, 12, 7))


def test_a_visit_may_start_on_the_last_date_and_end_after_it(db):
    patient, cg, booking = build(db, [date(2026, 12, 5), date(2026, 12, 9)])   # the term ends on the 9th
    last = day_of(db, booking, 2)
    new = at(date(2026, 12, 9), 22)   # 22:00 to 02:00 next day: starts on the last date, like the recipe's own days could
    assert go(db, patient, booking, last, new).day.ends_at == new + timedelta(hours=4)


def test_the_picker_range_is_narrowed_to_the_booking_dates(db):
    patient, cg, booking = build(db)
    view = sr.days_view(db, patient.user, booking.id, now=NOW)
    assert view["earliest_new_time"] == at(date(2026, 12, 5), 0)                      # local midnight of the first date
    assert view["latest_new_time"] == at(date(2026, 12, 14), 0) - timedelta(seconds=1)  # the end of the last date
    far = build(db, [date(2026, 12, 5), date(2027, 3, 1)], patient=patient)[2]
    view = sr.days_view(db, patient.user, far.id, now=NOW)
    assert view["latest_new_time"] == NOW + timedelta(days=28)   # the 28-day limit binds when it is tighter


def test_moving_a_later_day_does_not_clear_a_visit_code_lockout(db):
    patient, cg, booking = build(db)
    booking.visit_code_failed_attempts, booking.visit_code_locked_until = 5, NOW + timedelta(hours=1)
    db.commit()
    go(db, patient, booking, day_of(db, booking, 3), at(date(2026, 12, 12)))
    b = reload(db, booking)
    assert (b.visit_code_failed_attempts, b.visit_code_locked_until) == (5, NOW + timedelta(hours=1))


def test_the_last_moment_before_the_28_day_limit_is_allowed(db):
    patient, cg, booking = build(db, [date(2026, 12, 5), date(2026, 12, 7), date(2026, 12, 31)])
    new = NOW + timedelta(days=28)   # 29 Dec 12:00 UTC, inside the term
    assert go(db, patient, booking, day_of(db, booking, 1), new).day.starts_at == new


def test_a_move_cannot_overlap_a_neighbouring_visit_across_midnight(db):
    patient, cg, booking = build(db, [date(2026, 12, 5), date(2026, 12, 8), date(2026, 12, 10)])
    # the 5th ends 13:00 local; a visit on the 5th at 12:00 would overlap it, and is also on the same date
    d2 = day_of(db, booking, 2)
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 5), 12))) == "another_visit_that_day"


def test_a_cancelled_day_does_not_block_its_date(db):
    patient, cg, booking = build(db)
    day_of(db, booking, 3).status = "cancelled"   # the 9th
    db.commit()
    new = at(date(2026, 12, 9), 15)
    assert go(db, patient, booking, day_of(db, booking, 2), new).day.starts_at == new


# --- the assigned caregiver's own visits -------------------------------------------------------------------------------------
def test_a_clash_with_the_caregivers_other_single_visit_is_refused_without_naming_it(db):
    patient, cg, booking = build(db)
    make_booking(db, make_patient(db), cg, status=BookingStatus.ACCEPTED, visit_code="1111",
                 scheduled_date=at(date(2026, 12, 8), 9), scheduled_end_date=at(date(2026, 12, 8), 13))
    d2 = day_of(db, booking, 2)
    with pytest.raises(PatientCancelError) as err:
        go(db, patient, booking, d2, at(date(2026, 12, 8), 12))   # overlaps the last hour
    assert (err.value.status_code, err.value.code) == (409, "caregiver_unavailable")
    assert "Lekki" not in err.value.message and "nurse" not in err.value.message.lower()
    # touching ends are fine: the other visit ends at 13:00 and this one starts at 13:00
    assert go(db, patient, booking, d2, at(date(2026, 12, 8), 13)).day.starts_at == at(date(2026, 12, 8), 13)


def test_the_terms_preview_never_checks_the_caregivers_calendar(db):
    """A free read-only check would let anyone scan the caregiver's calendar slot by slot: only the confirm answers."""
    patient, cg, booking = build(db)
    make_booking(db, make_patient(db), cg, status=BookingStatus.ACCEPTED, visit_code="1111",
                 scheduled_date=at(date(2026, 12, 8), 9), scheduled_end_date=at(date(2026, 12, 8), 13))
    d2 = day_of(db, booking, 2)
    clash = at(date(2026, 12, 8), 10)
    terms = sr.terms_view(db, patient.user, booking.id, d2.id, clash, now=NOW)
    assert terms["new_time_ok"] is True and terms["new_time_reason"] is None
    assert code_of(lambda: go(db, patient, booking, d2, clash)) == "caregiver_unavailable"


def test_a_clash_with_a_day_of_the_caregivers_other_series_is_refused(db):
    patient, cg, booking = build(db)
    other_patient = make_patient(db)
    _, _, other = build(db, [date(2026, 12, 8), date(2026, 12, 12)], patient=other_patient, caregiver=False)
    assign(db, other, cg)
    d2 = day_of(db, booking, 2)
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 12), 10))) == "caregiver_unavailable"
    # a day of theirs that was cancelled, or a booking that is not accepted, is not a clash
    other_day = next(d for d in all_days(db, other) if d.day_date == date(2026, 12, 12))
    other_day.status = "cancelled"
    db.commit()
    assert go(db, patient, booking, d2, at(date(2026, 12, 12), 10)).day.day_date == date(2026, 12, 12)


def test_another_caregivers_visits_are_not_a_clash(db):
    patient, cg, booking = build(db)
    make_booking(db, make_patient(db), make_caregiver(db), status=BookingStatus.ACCEPTED, visit_code="1111",
                 scheduled_date=at(date(2026, 12, 8), 9), scheduled_end_date=at(date(2026, 12, 8), 13))
    assert go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8), 10)).day.day_date == date(2026, 12, 8)


# --- which booking and which day ---------------------------------------------------------------------------------------------
@pytest.mark.parametrize("change, code", [
    (lambda b: setattr(b, "status", BookingStatus.CANCELLED), "booking_already_cancelled"),
    (lambda b: setattr(b, "status", BookingStatus.COMPLETED), "booking_not_reschedulable"),
    (lambda b: setattr(b, "payment_status", PaymentStatus.PENDING), "booking_unpaid"),
    (lambda b: setattr(b, "payment_status", PaymentStatus.PARTIALLY_REFUNDED), "booking_not_reschedulable"),
    (lambda b: setattr(b, "caregiver_id", None), "series_not_staffed"),
])
def test_only_a_paid_staffed_live_series_can_have_a_day_moved(db, change, code):
    patient, cg, booking = build(db)
    change(booking)
    db.commit()
    assert code_of(lambda: go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)))) == code
    assert history(db, booking) == []


@pytest.mark.parametrize("status", ["in_progress", "completed", "missed", "cancelled"])
def test_only_a_scheduled_day_can_move(db, status):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    d2.status = status
    db.commit()
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 8)))) == "visit_day_not_reschedulable"


def test_a_series_that_is_not_staffed_yet_is_refused_clearly(db):
    patient, _, booking = build(db, caregiver=False)
    with pytest.raises(PatientCancelError) as err:
        go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)))
    assert err.value.code == "series_not_staffed" and "once someone is on it" in err.value.message


def test_only_the_booker_and_only_a_series_and_only_its_own_days(db):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    stranger = make_patient(db)
    assert code_of(lambda: sr.reschedule(db, stranger.user, booking.id, d2.id, at(date(2026, 12, 8)), now=NOW)) == "not_your_booking"
    single = make_booking(db, patient, make_caregiver(db), status=BookingStatus.ACCEPTED, visit_code="1")
    assert code_of(lambda: sr.reschedule(db, patient.user, single.id, d2.id, at(date(2026, 12, 8)), now=NOW)) == "not_a_series"
    _, _, other = build(db, patient=patient)
    assert code_of(lambda: sr.reschedule(db, patient.user, other.id, d2.id, at(date(2026, 12, 8)), now=NOW)) == "visit_day_not_found"
    assert code_of(lambda: sr.reschedule(db, patient.user, booking.id, d2.booking_id, at(date(2026, 12, 8)), now=NOW)) == "visit_day_not_found"


def test_a_visit_under_way_keeps_its_mirror_and_later_days_still_move(db):
    patient, cg, booking = build(db)
    d1 = day_of(db, booking, 1)
    _start_day_at(db, booking, 1, NOW - timedelta(hours=1))
    d1 = day_of(db, booking, 1)
    d1.status, d1.actual_start_time, d1.caregiver_id = "in_progress", NOW - timedelta(hours=1), cg.id
    booking.status, booking.actual_start_time = BookingStatus.IN_PROGRESS, NOW - timedelta(hours=1)
    db.commit()
    assert code_of(lambda: go(db, patient, booking, d1, at(date(2026, 12, 12)))) == "visit_day_not_reschedulable"
    go(db, patient, booking, day_of(db, booking, 3), at(date(2026, 12, 12)))   # the 9th jumps over the 11th
    b = reload(db, booking)
    assert b.status == BookingStatus.IN_PROGRESS and b.scheduled_date == NOW - timedelta(hours=1)
    assert [d.day_index for d in all_days(db, booking)] == [1, 2, 3, 4, 5]


def test_the_current_day_cannot_move_while_the_caregiver_is_on_the_way(db):
    patient, cg, booking = build(db)
    _start_day_at(db, booking, 1, NOW + timedelta(hours=30))
    booking.status = BookingStatus.EN_ROUTE   # abnormal this far ahead, but the guard must hold
    db.commit()
    d1 = day_of(db, booking, 1)
    assert code_of(lambda: go(db, patient, booking, d1, at(date(2026, 12, 12)))) == "visit_under_way"
    assert history(db, booking) == [] and day_of(db, booking, 1).starts_at == NOW + timedelta(hours=30)


# --- price: a series never changes ------------------------------------------------------------------------------------------
def test_the_price_is_the_series_total_and_never_changes(db):
    patient, cg, booking = build(db)
    terms = sr.terms_view(db, patient.user, booking.id, day_of(db, booking, 2).id, now=NOW)
    assert terms["price"]["paid_amount_kobo"] == terms["price"]["new_amount_kobo"] == TOTAL
    assert (terms["price"]["difference_kobo"], terms["price"]["handling"], terms["price"]["credit_kobo"]) == (0, "none", 0)
    assert code_of(lambda: go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)),
                              accepted_total_kobo=TOTAL - 1)) == "price_changed"
    assert go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 8)), accepted_total_kobo=TOTAL).already is False


# --- idempotency ------------------------------------------------------------------------------------------------------------
def test_the_same_request_id_replays_and_burns_nothing(db, expo):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    first = go(db, patient, booking, d2, at(date(2026, 12, 8)), request_id="tap-1")
    again = go(db, patient, booking, d2, at(date(2026, 12, 8)), request_id="tap-1", now=NOW + timedelta(minutes=1))
    assert (first.already, again.already) == (False, True)
    assert again.as_dict()["reschedules_used"] == 1 and len(history(db, booking)) == 1
    assert db.query(BookingNotification).filter_by(booking_id=booking.id, notification_type="booking_update").count() == 1
    pushes = len(expo.messages)
    go(db, patient, booking, d2, at(date(2026, 12, 8)), request_id="tap-1")
    assert len(expo.messages) == pushes   # a replay tells the caregiver nothing again


def test_the_same_target_time_without_an_id_is_a_replay_too(db):
    patient, cg, booking = build(db)
    d2 = day_of(db, booking, 2)
    go(db, patient, booking, d2, at(date(2026, 12, 8)))
    again = go(db, patient, booking, d2, at(date(2026, 12, 8)))
    assert again.already is True and len(history(db, booking)) == 1


def test_a_day_that_was_never_moved_is_still_refused_as_the_same_time(db):
    patient, cg, booking = build(db)
    assert code_of(lambda: go(db, patient, booking, day_of(db, booking, 2), at(date(2026, 12, 7)))) == "same_time"


def test_a_request_id_cannot_be_reused_for_another_move(db):
    patient, cg, booking = build(db)
    d2, d3 = day_of(db, booking, 2), day_of(db, booking, 3)
    go(db, patient, booking, d2, at(date(2026, 12, 8)), request_id="tap-1")
    assert code_of(lambda: go(db, patient, booking, d2, at(date(2026, 12, 10)), request_id="tap-1")) == "request_id_reused"
    assert code_of(lambda: go(db, patient, booking, d3, at(date(2026, 12, 8)), request_id="tap-1")) == "request_id_reused"
    assert code_of(lambda: go(db, patient, booking, d3, at(date(2026, 12, 6)), request_id="x" * 65)) == "request_id_too_long"


# --- the whole-series move stays refused, with a message that points at the day move ------------------------------------------
def test_moving_the_whole_series_stays_refused_and_points_to_one_day(db):
    patient, cg, booking = build(db)
    with pytest.raises(PatientCancelError) as err:
        booking_reschedule.reschedule(db, patient.user, booking.id, at(date(2026, 12, 20)), now=NOW)
    assert err.value.code == "series_not_reschedulable" and "one visit day at a time" in err.value.message
    assert booking_reschedule.list_info(booking, booking_reschedule.booking_policy.current(db), NOW)["can_reschedule"] is False


# --- HTTP ---------------------------------------------------------------------------------------------------------------------
def real_series(db, **kw):
    """Five visit days on every second day starting 3 days from the real clock, so the real-clock endpoints see them as future."""
    first = datetime.utcnow().date() + timedelta(days=3)
    return build(db, [first + timedelta(days=2 * i) for i in range(5)], **kw)


def test_the_days_list_says_which_day_can_move_and_why_not(db, client):
    patient, cg, booking = real_series(db)
    d1 = day_of(db, booking, 1)
    _start_day_at(db, booking, 1, datetime.utcnow() + timedelta(hours=3))   # inside the window
    day_of(db, booking, 5).status = "cancelled"
    db.commit()
    r = client.get(f"{API}/{booking.id}/visit-days", headers=auth_headers(patient.user))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["free_hours"] == 12 and body["reschedules_allowed_per_day"] == 2 and body["caregiver_assigned"] is True
    assert [(d["day_index"], d["can_reschedule"], d["reason"]) for d in body["visit_days"]] == [
        (1, False, "reschedule_window_closed"), (2, True, None), (3, True, None), (4, True, None),
        (5, False, "visit_day_not_reschedulable")]
    assert body["visit_days"][0]["id"] == str(d1.id) and body["visit_days"][1]["reschedules_left"] == 2
    assert "visit_code" not in r.text and "caregiver_id" not in r.text


def test_terms_and_reschedule_over_http(db, client, expo):
    patient, cg, booking = real_series(db)
    headers = auth_headers(patient.user)
    d2 = day_of(db, booking, 2)
    new = d2.starts_at + timedelta(days=1)   # the odd day between two visits: free
    terms = client.get(f"{API}/{booking.id}/visit-days/{d2.id}/reschedule-terms",
                       params={"new_scheduled_date": new.isoformat()}, headers=headers)
    assert terms.status_code == 200, terms.text
    t = terms.json()
    assert t["can_reschedule"] is True and t["new_time_ok"] is True and t["reschedules_left"] == 2
    assert t["price"]["handling"] == "none" and t["visit_day"]["id"] == str(d2.id)
    bad = client.get(f"{API}/{booking.id}/visit-days/{d2.id}/reschedule-terms",
                     params={"new_scheduled_date": (d2.starts_at + timedelta(days=-40)).isoformat()}, headers=headers)
    assert bad.json()["new_time_ok"] is False and bad.json()["new_time_reason"] == "new_time_too_soon"
    r = client.post(f"{API}/{booking.id}/visit-days/{d2.id}/reschedule", headers=headers,
                    json={"new_scheduled_date": new.isoformat(), "request_id": "tap-1", "accepted_total_kobo": TOTAL})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["already_rescheduled"] is False and body["caregiver_kept"] is True and body["visit_day"]["id"] == str(d2.id)
    assert body["visit_day"]["starts_at"].startswith(new.isoformat()[:19])
    again = client.post(f"{API}/{booking.id}/visit-days/{d2.id}/reschedule", headers=headers,
                        json={"new_scheduled_date": new.isoformat(), "request_id": "tap-1"})
    assert again.status_code == 200 and again.json()["already_rescheduled"] is True


def test_errors_over_http_have_a_code_and_a_message(db, client):
    patient, cg, booking = real_series(db)
    headers = auth_headers(patient.user)
    d2 = day_of(db, booking, 2)
    r = client.post(f"{API}/{booking.id}/visit-days/{d2.id}/reschedule", headers=headers,
                    json={"new_scheduled_date": d2.starts_at.isoformat()})
    assert r.status_code == 422 and r.json()["detail"]["code"] == "same_time" and r.json()["detail"]["message"]
    other = make_patient(db)
    r = client.post(f"{API}/{booking.id}/visit-days/{d2.id}/reschedule", headers=auth_headers(other.user),
                    json={"new_scheduled_date": (d2.starts_at + timedelta(days=1)).isoformat()})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_your_booking"
    r = client.get(f"{API}/{booking.id}/visit-days/{booking.id}/reschedule-terms", headers=headers)
    assert r.status_code == 404 and r.json()["detail"]["code"] == "visit_day_not_found"
    r = client.get(f"{API}/{booking.id}/visit-days", headers=auth_headers(cg.user))   # a caregiver is not the patient
    assert r.status_code in (401, 403)
    single = make_booking(db, patient, None)
    r = client.get(f"{API}/{single.id}/visit-days", headers=headers)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "not_a_series"
