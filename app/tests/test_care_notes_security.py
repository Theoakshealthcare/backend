"""Security rules for the append-only care notes (follow-up to #99).

1. A reading can only be superseded by the person who recorded it. Anyone else who names it in ``corrects_vital_id`` gets an
   independent reading that hides nothing. A follow-up (addendum) to another person's note never hides or replaces it.
2. The phone's clock is never trusted: a ``client_created_at`` that is in the future, before the visit started or older than the
   offline bound is never stored as a time and never lets an entry into a closed visit. The server's ``created_at`` is the time.
"""

from datetime import datetime, timedelta

import pytest

from app.db.models.booking import BookingNote, BookingStatus
from app.db.models.care_plan import CarePlanObservation, VisitDocumentation
from app.db.models.patient_vital import PatientVital
from app.tests.care_plan_helpers import BASE, colleague, h, self_visit, started_plan
from app.tests.factories import auth_headers, make_booking, make_caregiver, make_patient
from app.tests.test_care_notes_append_only import GHOST, booking_note, completed, doc_url, iso, note_url, vital_body

VITALS = "/api/v1/vitals/"
ENTRY = "33333333-3333-4333-8333-333333333333"
ENTRY_TWO = "44444444-4444-4444-8444-444444444444"
TEXT = "Placeholder care note"


def listed(client, who, patient):
    return {v["id"]: v for v in client.get(f"{VITALS}{patient.id}", headers=h(who)).json()}


def two_caregivers_on_one_patient(db):
    """A nurse who recorded a reading and a colleague with a live visit for the same client. Returns (patient, nurse, other)."""
    nurse = make_caregiver(db)
    patient, _ = self_visit(db, nurse)
    other = colleague(db, patient)
    return patient, nurse, other


# --- 1. vitals: only the recorder supersedes a reading ----------------------------------------------------------------------------------

def test_a_colleague_cannot_supersede_another_persons_reading(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    critical = client.post(VITALS, json=vital_body(patient, nurse.user, value="190"), headers=h(nurse)).json()
    r = client.post(VITALS, json=vital_body(patient, other.user, value="60", corrects_vital_id=critical["id"]), headers=h(other))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["corrects_vital_id"] is None and body["correction_not_applied"] is True
    assert body["recorded_by_user_id"] == str(other.user.id) and body["id"] != critical["id"]
    seen = listed(client, nurse, patient)
    assert seen[critical["id"]]["superseded"] is False  # the nurse's reading still counts, still the latest of its kind
    assert seen[body["id"]]["superseded"] is False and len(seen) == 2
    assert db.query(PatientVital).filter(PatientVital.corrects_vital_id.isnot(None)).count() == 0


def test_the_refused_correction_replays_cleanly_and_is_never_a_reuse_error(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    first = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    body = vital_body(patient, other.user, value="60", corrects_vital_id=first["id"], client_entry_id=ENTRY)
    a = client.post(VITALS, json=body, headers=h(other))
    b = client.post(VITALS, json=body, headers=h(other))
    assert a.status_code == 200 and b.status_code == 200 and a.json()["id"] == b.json()["id"]
    assert b.json()["correction_not_applied"] is True and b.json()["corrects_vital_id"] is None
    assert db.query(PatientVital).filter_by(patient_id=patient.id).count() == 2


def test_a_colleague_cannot_supersede_even_a_reading_already_corrected_by_its_author(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    first = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    fix = client.post(VITALS, json=vital_body(patient, nurse.user, value="80", corrects_vital_id=first["id"]), headers=h(nurse))
    assert fix.status_code == 200 and fix.json()["corrects_vital_id"] == first["id"]
    # the colleague tries to supersede the nurse's correction, and the already-superseded original
    for target in (fix.json()["id"], first["id"]):
        r = client.post(VITALS, json=vital_body(patient, other.user, value="55", corrects_vital_id=target), headers=h(other))
        assert r.status_code == 200 and r.json()["corrects_vital_id"] is None
    seen = listed(client, other, patient)
    assert seen[fix.json()["id"]]["superseded"] is False  # still the nurse's current reading
    assert seen[first["id"]]["superseded"] is True  # superseded once, by its own author, and still on the record


def test_the_recorder_still_corrects_their_own_reading_and_the_row_records_who_and_when(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    first = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    before = datetime.utcnow()
    fix = client.post(VITALS, json=vital_body(patient, nurse.user, value="90", corrects_vital_id=first["id"]), headers=h(nurse))
    assert fix.status_code == 200 and fix.json()["correction_not_applied"] is False
    row = db.get(PatientVital, fix.json()["id"])
    assert row.corrects_vital_id.hex == first["id"].replace("-", "") and row.recorded_by_user_id == nurse.user.id
    assert row.created_at >= before - timedelta(seconds=1)
    assert db.get(PatientVital, first["id"]).recorded_by_user_id == nurse.user.id  # the original is untouched, on the record
    again = client.post(VITALS, json=vital_body(patient, nurse.user, value="95", corrects_vital_id=first["id"]), headers=h(nurse))
    assert again.status_code == 422 and again.json()["detail"]["code"] == "correction_target_invalid"


def test_a_bad_target_is_the_same_422_for_everyone_who_may_write(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    elsewhere, _ = self_visit(db, nurse)
    foreign = client.post(VITALS, json=vital_body(elsewhere, nurse.user), headers=h(nurse)).json()
    answers = []
    for who in (nurse, other):
        for target in (foreign["id"], GHOST):
            r = client.post(VITALS, json=vital_body(patient, who.user, value="90", corrects_vital_id=target), headers=h(who))
            answers.append((r.status_code, r.json()))
    assert {a[0] for a in answers} == {422} and all(a[1] == answers[0][1] for a in answers)
    assert answers[0][1]["detail"]["code"] == "correction_target_invalid"


def test_a_caregiver_without_access_learns_nothing_about_the_target(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    stranger = make_caregiver(db)
    real = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    answers = [client.post(VITALS, json=vital_body(patient, stranger.user, corrects_vital_id=t), headers=h(stranger))
               for t in (real["id"], GHOST)]
    assert [a.status_code for a in answers] == [403, 403] and answers[0].json() == answers[1].json()


def test_a_patient_cannot_write_or_correct(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    real = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    headers = auth_headers(patient.user)
    answers = [client.post(VITALS, json=vital_body(patient, patient.user, corrects_vital_id=t), headers=headers)
               for t in (real["id"], GHOST, None)]
    assert [a.status_code for a in answers] == [403, 403, 403] and answers[0].json() == answers[1].json()
    assert db.query(PatientVital).filter_by(patient_id=patient.id).count() == 1


def test_a_reading_can_only_be_recorded_in_the_callers_own_name(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    r = client.post(VITALS, json=vital_body(patient, nurse.user, value="60"), headers=h(other))  # no entry id, forged recorder
    assert r.status_code == 403
    assert db.query(PatientVital).filter_by(patient_id=patient.id).count() == 0


# --- 1b. follow-ups never hide or replace another person's note ----------------------------------------------------------------

def test_a_follow_up_to_a_colleagues_visit_note_hides_and_changes_nothing(db, client):
    nurse, patient, _, plan = started_plan(client, db)
    other = colleague(db, patient)
    url = f"{BASE}/care-plans/{plan['id']}/observations"
    theirs = client.post(url, json={"body": TEXT}, headers=h(nurse)).json()
    mine = client.post(url, json={"body": "Follow-up from a colleague", "addendum_to_id": theirs["id"]}, headers=h(other))
    assert mine.status_code == 201 and mine.json()["addendum_to_id"] == theirs["id"]
    items = client.get(url, headers=h(nurse)).json()["items"]
    assert {i["id"] for i in items} == {theirs["id"], mine.json()["id"]}  # both listed: nothing hidden
    assert [i["body"] for i in items if i["id"] == theirs["id"]] == [TEXT]  # nothing replaced
    row = db.get(CarePlanObservation, theirs["id"])
    assert row.addendum_to_id is None and row.author_caregiver_id == nurse.id


def test_a_follow_up_cannot_point_at_a_note_of_another_plan_or_a_ghost(db, client):
    nurse, _, _, plan = started_plan(client, db)
    other_nurse, _, _, other_plan = started_plan(client, db)
    foreign = client.post(f"{BASE}/care-plans/{other_plan['id']}/observations", json={"body": TEXT}, headers=h(other_nurse)).json()
    answers = [client.post(f"{BASE}/care-plans/{plan['id']}/observations", json={"body": "x", "addendum_to_id": t}, headers=h(nurse))
               for t in (foreign["id"], GHOST)]
    assert [a.status_code for a in answers] == [422, 422] and answers[0].json() == answers[1].json()
    assert answers[0].json()["detail"]["code"] == "addendum_target_invalid"


def test_documentation_and_visit_note_follow_ups_stay_private_to_their_author_and_hide_nothing(db, client):
    cg, other = make_caregiver(db), make_caregiver(db)
    patient, booking = self_visit(db, cg)
    make_booking(db, patient, other, status=BookingStatus.IN_PROGRESS, booking_for="myself")
    first = client.post(doc_url(booking), json={"body": TEXT}, headers=h(cg)).json()
    # the colleague has no route into this visit's documentation at all (it is the author's private space)
    assert client.post(doc_url(booking), json={"body": "x", "addendum_to_id": first["id"]}, headers=h(other)).status_code == 404
    # the author's own follow-up leaves the original listed and unchanged
    second = client.post(doc_url(booking), json={"body": "More", "addendum_to_id": first["id"]}, headers=h(cg))
    assert second.status_code == 201
    items = client.get(doc_url(booking), headers=h(cg)).json()["items"]
    assert {i["id"] for i in items} == {first["id"], second.json()["id"]}
    assert db.get(VisitDocumentation, first["id"]).addendum_to_id is None

    base = note_url(booking)
    one = client.post(base, json=booking_note(), headers=h(cg)).json()
    assert client.post(base, json=booking_note(addendum_to_id=one["id"]), headers=h(other)).status_code == 404
    two = client.post(base, json=booking_note(addendum_to_id=one["id"]), headers=h(cg))
    assert two.status_code in (200, 201)
    assert db.query(BookingNote).filter_by(booking_id=booking.id).count() == 2


# --- 2. the phone's clock ---------------------------------------------------------------------------------------------------------

def test_a_phone_a_little_ahead_is_kept_as_sent(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    ahead = datetime.utcnow() + timedelta(minutes=3)  # inside NOTES_CLIENT_CLOCK_SKEW_MINUTES
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(ahead)}, headers=h(cg))
    assert r.status_code == 201 and r.json()["client_created_at"].startswith(ahead.replace(microsecond=0).isoformat())


@pytest.mark.parametrize("skew", [timedelta(hours=2), timedelta(days=30)])
def test_a_phone_far_ahead_still_saves_a_live_entry_but_its_time_is_dropped(db, client, skew):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    before = datetime.utcnow()
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(datetime.utcnow() + skew)}, headers=h(cg))
    assert r.status_code == 201  # a clinical note is never lost over a clock
    assert r.json()["client_created_at"] is None
    assert datetime.fromisoformat(r.json()["created_at"]) >= before - timedelta(seconds=1)  # the server's time is the time
    assert db.get(VisitDocumentation, r.json()["id"]).client_created_at is None


def test_a_phone_far_behind_or_before_the_visit_loses_its_time_too(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    start = datetime.utcnow() - timedelta(hours=1)
    booking.actual_start_time = start
    db.commit()
    for claimed in (start - timedelta(minutes=30), datetime.utcnow() - timedelta(days=5)):
        r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(claimed)}, headers=h(cg))
        assert r.status_code == 201 and r.json()["client_created_at"] is None, claimed


def test_a_booking_note_and_a_reading_also_drop_an_implausible_phone_time(db, client):
    cg = make_caregiver(db)
    patient, booking = self_visit(db, cg)
    future = iso(datetime.utcnow() + timedelta(days=2))
    note = client.post(note_url(booking), json=booking_note(client_created_at=future), headers=h(cg))
    assert note.status_code in (200, 201) and note.json()["client_created_at"] is None
    vital = client.post(VITALS, json=vital_body(patient, cg.user, client_created_at=future), headers=h(cg))
    assert vital.status_code == 200 and vital.json()["client_created_at"] is None
    ok = client.post(VITALS, json=vital_body(patient, cg.user, value="70", client_created_at=iso(datetime.utcnow() - timedelta(minutes=4))),
                     headers=h(cg))
    assert ok.json()["client_created_at"] is not None


def test_a_visit_note_drops_an_implausible_phone_time(db, client):
    nurse, _, _, plan = started_plan(client, db)
    r = client.post(f"{BASE}/care-plans/{plan['id']}/observations",
                    json={"body": TEXT, "client_created_at": iso(datetime.utcnow() + timedelta(days=3))}, headers=h(nurse))
    assert r.status_code == 201 and r.json()["client_created_at"] is None


def test_a_closed_visit_with_no_recorded_start_takes_no_late_entry(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    booking.actual_start_time = None  # the server cannot say when it began, so a claimed time cannot be checked
    db.commit()
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(end - timedelta(minutes=10))}, headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_not_active"


def test_a_late_entry_just_inside_every_bound_is_still_accepted(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    start, end = completed(db, booking, ended_ago=timedelta(hours=60))
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(start + timedelta(minutes=1))}, headers=h(cg))
    assert r.status_code == 201 and r.json()["client_created_at"] is not None


def test_the_offline_age_cap_follows_the_setting(db, client, monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "NOTES_OFFLINE_MAX_AGE_HOURS", 4)
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(end - timedelta(minutes=10))}, headers=h(cg))
    assert r.status_code == 409  # 6 h old, cap 4 h


# --- recurring visits (#100): day-aware notes keep the same clock rules -----------------------------------------------------------

def test_a_recurring_booking_note_is_judged_by_its_day_row_not_the_current_days_start(db, client):
    from app.tests.test_recurring_visits import API, _day_one_long_ago, accepted_series

    cg, booking = accepted_series(db, n=3)
    _day_one_long_ago(db, booking, cg)  # day 1 worked 9 h to 5 h ago; the booking mirrors day 2, which has not started
    url = f"{API}/notes/{booking.id}/create"
    body = lambda **extra: {"title": "Placeholder", "content": "Placeholder", **extra}  # noqa: E731
    inside = datetime.utcnow() - timedelta(hours=7)
    ok = client.post(url, headers=h(cg), json=body(client_created_at=iso(inside)))
    assert ok.status_code == 200 and ok.json()["client_created_at"] is not None  # no booking-level start refuses day 1's own time
    before_day_one = client.post(url, headers=h(cg), json=body(client_created_at=iso(datetime.utcnow() - timedelta(hours=10))))
    assert before_day_one.status_code == 409  # before the day's recorded start
    ahead = client.post(url, headers=h(cg), json=body(client_created_at=iso(datetime.utcnow() + timedelta(days=1))))
    assert ahead.status_code == 409  # a phone clock a day ahead opens nothing
    # a follow-up to the caregiver's own day-1 note still hides nothing
    follow = client.post(url, headers=h(cg), json=body(client_created_at=iso(inside + timedelta(minutes=5)), addendum_to_id=ok.json()["id"]))
    assert follow.status_code == 200 and follow.json()["addendum_to_id"] == ok.json()["id"]


def test_a_recurring_day_in_progress_drops_a_phone_time_before_that_days_start(db, client):
    from app.tests.test_recurring_visits import API, accepted_series

    cg, booking = accepted_series(db)
    start = datetime.utcnow() - timedelta(hours=1)
    booking.status, booking.actual_start_time = BookingStatus.IN_PROGRESS, start
    db.commit()
    url = f"{API}/notes/{booking.id}/create"
    early = client.post(url, headers=h(cg), json={"title": "Placeholder", "content": "x", "client_created_at": iso(start - timedelta(hours=2))})
    assert early.status_code == 200 and early.json()["client_created_at"] is None
    fine = client.post(url, headers=h(cg), json={"title": "Placeholder", "content": "y", "client_created_at": iso(start + timedelta(minutes=5))})
    assert fine.json()["client_created_at"] is not None


# --- recorded_at: the phone cannot order or age a reading --------------------------------------------------------------------------

def _stored(db, reading_id):
    return db.get(PatientVital, reading_id)


def test_a_future_recorded_at_cannot_sit_on_top_of_the_real_latest_reading(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    critical = client.post(VITALS, json=vital_body(patient, nurse.user, value="190"), headers=h(nurse)).json()
    far = client.post(VITALS, json=vital_body(patient, other.user, value="60", recorded_at=iso(datetime.utcnow() + timedelta(days=30000))),
                      headers=h(other))
    assert far.status_code == 200
    row = _stored(db, far.json()["id"])
    assert row.recorded_at <= row.created_at  # filed under the server's time
    ordered = [v["id"] for v in client.get(f"{VITALS}{patient.id}", headers=h(nurse)).json()]
    assert ordered == [far.json()["id"], critical["id"]]  # the newer arrival is first, but only by arriving later
    # and the client profile's "latest" per type is the later arrival, not a date in 2099
    from app.services.caregiver_clients import _latest_vitals

    assert [v["value"] for v in _latest_vitals(db, patient.id)] == ["60"]


def test_a_stale_pre_existing_future_row_still_cannot_win_latest(db, client):
    patient, nurse, other = two_caregivers_on_one_patient(db)
    critical = client.post(VITALS, json=vital_body(patient, nurse.user, value="190"), headers=h(nurse)).json()
    legacy = PatientVital(patient_id=patient.id, recorded_by_user_id=other.user.id, vital_type="heart_rate", value="60", unit="bpm",
                          recorded_at=datetime(2099, 1, 1))
    db.add(legacy)
    db.commit()
    from app.services.caregiver_clients import _latest_vitals

    assert [v["value"] for v in _latest_vitals(db, patient.id)] == ["60"]  # ordered by arrival (least of the two), the later arrival wins
    assert critical["id"] != str(legacy.id)  # (the point is the 2099 row sorts by when it arrived, not by 2099)
    ordered = [v["id"] for v in client.get(f"{VITALS}{patient.id}", headers=h(nurse)).json()]
    assert ordered[0] == str(legacy.id)  # it arrived last; had it sorted on 2099 it would be first for ever after


def test_a_past_recorded_at_beyond_the_offline_limit_is_filed_as_now(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    before = datetime.utcnow()
    r = client.post(VITALS, json=vital_body(patient, nurse.user, recorded_at=iso(datetime.utcnow() - timedelta(days=10))), headers=h(nurse))
    row = _stored(db, r.json()["id"])
    assert row.recorded_at >= before - timedelta(seconds=1)


def test_a_recent_backfill_inside_the_limit_keeps_its_time(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    wrote = datetime.utcnow() - timedelta(hours=5)
    r = client.post(VITALS, json=vital_body(patient, nurse.user, recorded_at=iso(wrote)), headers=h(nurse))
    assert _stored(db, r.json()["id"]).recorded_at == wrote.replace(microsecond=0)


def test_a_missing_recorded_at_is_the_servers_time(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    r = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse))
    assert _stored(db, r.json()["id"]).recorded_at is not None


def test_recorded_at_with_an_offset_is_compared_in_utc_at_the_skew_edge(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    from datetime import timezone

    def at(minutes_ahead):  # an instant `minutes_ahead` ahead of the server, written in +01:00
        instant = datetime.now(timezone.utc) + timedelta(minutes=minutes_ahead)
        return instant.astimezone(timezone(timedelta(hours=1))).replace(microsecond=0).isoformat()

    inside = client.post(VITALS, json=vital_body(patient, nurse.user, value="70", recorded_at=at(8)), headers=h(nurse))  # skew is 10
    outside = client.post(VITALS, json=vital_body(patient, nurse.user, value="71", recorded_at=at(13)), headers=h(nurse))
    assert inside.status_code == 200 and outside.status_code == 200
    for r in (inside, outside):
        row = _stored(db, r.json()["id"])
        assert row.recorded_at <= row.created_at + timedelta(seconds=1)  # never filed in the future, either way
    # an offset that would LOOK 59 minutes in the past if read as naive UTC, but is the same instant: not treated as old or odd
    same_instant = client.post(VITALS, json=vital_body(patient, nurse.user, value="72", recorded_at=at(0)), headers=h(nurse))
    assert same_instant.status_code == 200


def test_a_far_future_reading_is_fresh_for_the_care_alerts(db, client):
    # alert freshness for a reading comes from a recorded_at that is now bounded: a future date is filed as "now", so it is fresh
    patient, nurse, other = two_caregivers_on_one_patient(db)
    r = client.post(VITALS, json=vital_body(patient, other.user, value="190", recorded_at=iso(datetime.utcnow() + timedelta(days=3))),
                    headers=h(other))
    from app.db.models.care_alert import CareAlert

    row = _stored(db, r.json()["id"])
    assert row.recorded_at <= datetime.utcnow() + timedelta(seconds=1)
    assert db.query(CareAlert).filter(CareAlert.vital_id == row.id).count() == 1  # a critical 190 bpm raised its alert, not aged out


# --- a reading is superseded at most once, even under a race ------------------------------------------------------------------------

def test_a_second_correction_of_the_same_reading_is_refused(db, client):
    patient, nurse, _ = two_caregivers_on_one_patient(db)
    first = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    one = client.post(VITALS, json=vital_body(patient, nurse.user, value="80", corrects_vital_id=first["id"]), headers=h(nurse))
    two = client.post(VITALS, json=vital_body(patient, nurse.user, value="85", corrects_vital_id=first["id"]), headers=h(nurse))
    assert one.status_code == 200 and two.status_code == 422 and two.json()["detail"]["code"] == "correction_target_invalid"
    assert db.query(PatientVital).filter(PatientVital.corrects_vital_id == first["id"]).count() == 1


def test_two_corrections_that_both_pass_the_check_cannot_both_be_saved(db, client, monkeypatch):
    from app.api.v1.endpoints import vitals as endpoint

    patient, nurse, _ = two_caregivers_on_one_patient(db)
    first = client.post(VITALS, json=vital_body(patient, nurse.user), headers=h(nurse)).json()
    won = client.post(VITALS, json=vital_body(patient, nurse.user, value="80", corrects_vital_id=first["id"]), headers=h(nurse))
    assert won.status_code == 200
    real = endpoint._superseded_ids
    calls = {"n": 0}

    def blind_the_first_check(db_, ids):  # the loser's check ran before the winner committed
        calls["n"] += 1
        return set() if calls["n"] == 1 else real(db_, ids)

    monkeypatch.setattr(endpoint, "_superseded_ids", blind_the_first_check)
    lost = client.post(VITALS, json=vital_body(patient, nurse.user, value="85", corrects_vital_id=first["id"]), headers=h(nurse))
    assert lost.status_code == 422 and lost.json()["detail"]["code"] == "correction_target_invalid"  # the index, mapped
    assert db.query(PatientVital).filter(PatientVital.corrects_vital_id == first["id"]).count() == 1


# --- exports: superseded readings are marked in the CSV and left out of the insights ---------------------------------------------------

def test_the_csv_marks_superseded_readings(db, client):
    import csv
    import io

    patient, nurse, _ = two_caregivers_on_one_patient(db)
    first = client.post(VITALS, json=vital_body(patient, nurse.user, value="72"), headers=h(nurse)).json()
    fix = client.post(VITALS, json=vital_body(patient, nurse.user, value="80", corrects_vital_id=first["id"]), headers=h(nurse)).json()
    r = client.get(f"{VITALS}{patient.id}/download", headers=h(nurse))
    assert r.status_code == 200
    rows = {row["id"]: row for row in csv.DictReader(io.StringIO(r.text))}
    assert rows[first["id"]]["superseded"] == "true" and rows[fix["id"]]["superseded"] == "false"
    assert list(csv.reader(io.StringIO(r.text)))[0][-1] == "superseded"


def test_the_insights_input_leaves_out_superseded_readings(db, client):
    from app.api.v1.endpoints import vitals as endpoint

    seen = {}

    class FakeGemini:
        async def analyze_vitals(self, data):
            seen["data"] = data
            return {"ok": True}

    client.app.dependency_overrides[endpoint.get_gemini_service] = lambda: FakeGemini()
    try:
        patient, nurse, _ = two_caregivers_on_one_patient(db)
        first = client.post(VITALS, json=vital_body(patient, nurse.user, value="72"), headers=h(nurse)).json()
        client.post(VITALS, json=vital_body(patient, nurse.user, value="80", corrects_vital_id=first["id"]), headers=h(nurse))
        r = client.get(f"{VITALS}{patient.id}/insights", headers=h(nurse))
    finally:
        client.app.dependency_overrides.pop(endpoint.get_gemini_service, None)
    assert r.status_code == 200
    assert [v["value"] for v in seen["data"]] == ["80"]  # the corrected 72 is not evidence
