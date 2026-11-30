"""Care notes are append-only and survive a flaky phone (General Notes 2 and 3 of the care-services document).

Per write endpoint: an edit or delete is refused with ``409 entry_is_final``; a follow-up (addendum) is allowed; a retry with the
same ``client_entry_id`` returns the stored entry; a closed window still accepts an entry the phone wrote inside it
(``client_created_at``), within the age bound.
"""

from datetime import datetime, timedelta

import pytest

from app.db.models.booking import BookingStatus
from app.db.models.care_plan import CarePlanObservation, VisitDocumentation
from app.db.models.patient_vital import PatientVital
from app.tests.care_plan_helpers import BASE, h, self_visit, started_plan
from app.tests.factories import auth_headers, make_caregiver, make_patient

ENTRY = "11111111-1111-4111-8111-111111111111"
ENTRY_TWO = "22222222-2222-4222-8222-222222222222"
TEXT = "Placeholder care note one"


def iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat() + "Z"


def doc_url(booking):
    return f"{BASE}/bookings/{booking.id}/documentation"


def completed(db, booking, *, ended_ago: timedelta, lasted: timedelta = timedelta(hours=2)):
    """Make the visit a completed one that ended ``ended_ago`` ago, after ``lasted``."""
    end = datetime.utcnow() - ended_ago
    booking.status = BookingStatus.COMPLETED
    booking.actual_end_time = end
    booking.actual_start_time = end - lasted
    db.commit()
    return end - lasted, end


# --- the caregiver's own documentation ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_a_saved_documentation_entry_cannot_be_edited_or_deleted(db, client, method):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    saved = client.post(doc_url(booking), json={"body": TEXT}, headers=h(cg)).json()
    kwargs = {} if method == "delete" else {"json": {"body": "changed"}}
    r = getattr(client, method)(f"{doc_url(booking)}/{saved['id']}", headers=h(cg), **kwargs)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "entry_is_final"
    assert db.get(VisitDocumentation, saved["id"]) is not None
    again = client.get(doc_url(booking), headers=h(cg)).json()["items"]
    assert [i["body"] for i in again] == [TEXT]


def test_a_follow_up_links_to_the_earlier_entry_and_lists_in_order(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    first = client.post(doc_url(booking), json={"body": TEXT}, headers=h(cg)).json()
    second = client.post(doc_url(booking), json={"body": "Follow-up", "addendum_to_id": first["id"]}, headers=h(cg))
    assert second.status_code == 201 and second.json()["addendum_to_id"] == first["id"]
    assert first["addendum_to_id"] is None
    items = client.get(doc_url(booking), headers=h(cg)).json()["items"]
    assert [i["body"] for i in items] == ["Follow-up", TEXT]  # newest first, as the list always was


def test_a_follow_up_must_point_at_your_own_entry_on_this_visit(db, client):
    cg, other = make_caregiver(db), make_caregiver(db)
    patient, booking = self_visit(db, cg)
    theirs = client.post(doc_url(self_visit(db, other)[1]), json={"body": TEXT}, headers=h(other)).json()
    for target in (theirs["id"], "00000000-0000-4000-8000-000000000999"):
        r = client.post(doc_url(booking), json={"body": "x", "addendum_to_id": target}, headers=h(cg))
        assert r.status_code == 422 and r.json()["detail"]["code"] == "addendum_target_invalid"
    assert db.query(VisitDocumentation).filter_by(booking_id=booking.id).count() == 0


def test_a_replay_returns_the_same_entry_and_writes_nothing(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    body = {"body": TEXT, "client_entry_id": ENTRY, "client_created_at": iso(datetime.utcnow() - timedelta(minutes=5))}
    first = client.post(doc_url(booking), json=body, headers=h(cg))
    replay = client.post(doc_url(booking), json=body, headers=h(cg))
    assert first.status_code == 201 and replay.status_code == 200
    assert replay.json() == first.json()
    assert db.query(VisitDocumentation).filter_by(booking_id=booking.id).count() == 1


def test_the_idempotency_key_header_works_like_the_body_field(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    headers = {**h(cg), "Idempotency-Key": ENTRY}
    a = client.post(doc_url(booking), json={"body": TEXT}, headers=headers)
    b = client.post(doc_url(booking), json={"body": TEXT}, headers=headers)
    assert (a.status_code, b.status_code) == (201, 200) and a.json()["id"] == b.json()["id"]
    assert db.query(VisitDocumentation).filter_by(booking_id=booking.id).count() == 1


def test_the_same_id_with_different_text_is_refused(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    client.post(doc_url(booking), json={"body": TEXT, "client_entry_id": ENTRY}, headers=h(cg))
    r = client.post(doc_url(booking), json={"body": "Different", "client_entry_id": ENTRY}, headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "client_entry_id_reused"


def test_one_callers_key_never_returns_another_callers_entry(db, client):
    a, b = make_caregiver(db), make_caregiver(db)
    _, booking_a = self_visit(db, a)
    _, booking_b = self_visit(db, b)
    client.post(doc_url(booking_a), json={"body": TEXT, "client_entry_id": ENTRY}, headers=h(a))
    r = client.post(doc_url(booking_b), json={"body": TEXT, "client_entry_id": ENTRY}, headers=h(b))
    assert r.status_code == 201  # keys are per caregiver: b's is a new entry, not a's


def test_a_replay_still_answers_after_the_window_has_closed(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    first = client.post(doc_url(booking), json={"body": TEXT, "client_entry_id": ENTRY}, headers=h(cg))
    completed(db, booking, ended_ago=timedelta(hours=6))
    replay = client.post(doc_url(booking), json={"body": TEXT, "client_entry_id": ENTRY}, headers=h(cg))
    assert replay.status_code == 200 and replay.json()["id"] == first.json()["id"]


def test_an_entry_written_inside_the_window_is_accepted_late(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    start, end = completed(db, booking, ended_ago=timedelta(hours=6))  # the 2 h grace is over
    written = end - timedelta(minutes=20)
    before = datetime.utcnow()
    r = client.post(doc_url(booking), json={"body": TEXT, "client_entry_id": ENTRY, "client_created_at": iso(written)},
                    headers=h(cg))
    assert r.status_code == 201, r.text
    assert r.json()["client_created_at"].startswith(written.replace(microsecond=0).isoformat())
    server = datetime.fromisoformat(r.json()["created_at"])
    assert server >= before - timedelta(seconds=1)  # created_at is the server's clock, not the phone's


def test_the_same_entry_without_a_device_time_is_refused_once_closed(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    completed(db, booking, ended_ago=timedelta(hours=6))
    r = client.post(doc_url(booking), json={"body": TEXT}, headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_not_active"


def test_an_entry_the_phone_wrote_after_the_window_is_refused(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(end + timedelta(hours=3))}, headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_not_active"
    assert db.query(VisitDocumentation).filter_by(booking_id=booking.id).count() == 0


def test_the_phone_cannot_claim_a_time_before_the_visit_started(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    start, _ = completed(db, booking, ended_ago=timedelta(hours=6))
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(start - timedelta(minutes=30))}, headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_not_active"


def test_an_entry_older_than_the_offline_bound_is_refused_even_inside_the_old_window(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    _, end = completed(db, booking, ended_ago=timedelta(hours=80))
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(end - timedelta(minutes=10))}, headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "visit_not_active"


def test_a_phone_clock_far_in_the_future_cannot_open_a_closed_visit(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    completed(db, booking, ended_ago=timedelta(hours=6))
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(datetime.utcnow() + timedelta(days=1))},
                    headers=h(cg))
    assert r.status_code == 409


def test_a_suspended_caregiver_cannot_sync_into_a_finished_visit(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    cg.profile_status = "suspended"
    db.commit()
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(end - timedelta(minutes=5))}, headers=h(cg))
    assert r.status_code == 404


def test_a_cancelled_visit_takes_no_late_entry(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    booking.status = BookingStatus.CANCELLED
    db.commit()
    r = client.post(doc_url(booking), json={"body": TEXT, "client_created_at": iso(datetime.utcnow() - timedelta(minutes=5))},
                    headers=h(cg))
    assert r.status_code == 409


# --- care-plan visit notes (observations) --------------------------------------------------------------------------------------

def obs_url(plan_id):
    return f"{BASE}/care-plans/{plan_id}/observations"


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_a_saved_visit_note_cannot_be_edited_or_deleted(db, client, method):
    nurse, _, _, plan = started_plan(client, db)
    note = client.post(obs_url(plan["id"]), json={"body": TEXT}, headers=h(nurse)).json()
    kwargs = {} if method == "delete" else {"json": {"body": "changed"}}
    r = getattr(client, method)(f"{obs_url(plan['id'])}/{note['id']}", headers=h(nurse), **kwargs)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "entry_is_final"
    assert db.get(CarePlanObservation, note["id"]) is not None


def test_a_visit_note_follow_up_links_to_the_note_it_continues(db, client):
    nurse, _, _, plan = started_plan(client, db)
    first = client.post(obs_url(plan["id"]), json={"body": TEXT}, headers=h(nurse)).json()
    second = client.post(obs_url(plan["id"]), json={"body": "Follow-up", "addendum_to_id": first["id"]}, headers=h(nurse))
    assert second.status_code == 201 and second.json()["addendum_to_id"] == first["id"]
    bad = client.post(obs_url(plan["id"]), json={"body": "x", "addendum_to_id": "00000000-0000-4000-8000-000000000999"},
                      headers=h(nurse))
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "addendum_target_invalid"


def test_a_visit_note_replay_returns_the_stored_note(db, client):
    nurse, _, _, plan = started_plan(client, db)
    body = {"body": TEXT, "client_entry_id": ENTRY, "client_created_at": iso(datetime.utcnow() - timedelta(minutes=2))}
    first = client.post(obs_url(plan["id"]), json=body, headers=h(nurse))
    replay = client.post(obs_url(plan["id"]), json=body, headers=h(nurse))
    assert (first.status_code, replay.status_code) == (201, 200) and replay.json() == first.json()
    assert db.query(CarePlanObservation).filter_by(plan_id=plan["id"]).count() == 1
    other = client.post(obs_url(plan["id"]), json={**body, "body": "Different"}, headers=h(nurse))
    assert other.status_code == 409 and other.json()["detail"]["code"] == "client_entry_id_reused"


def test_a_visit_note_written_during_the_visit_syncs_after_the_visit_and_the_grace(db, client):
    nurse, _, booking, plan = started_plan(client, db)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    written = end - timedelta(minutes=15)
    r = client.post(obs_url(plan["id"]), json={"body": TEXT, "client_entry_id": ENTRY, "client_created_at": iso(written)},
                    headers=h(nurse))
    assert r.status_code == 201, r.text
    row = db.get(CarePlanObservation, r.json()["id"])
    assert row.booking_id == booking.id and row.client_created_at == written.replace(microsecond=0)
    assert row.created_at > written + timedelta(hours=1)  # the server's time is when it arrived
    replay = client.post(obs_url(plan["id"]), json={"body": TEXT, "client_entry_id": ENTRY, "client_created_at": iso(written)},
                         headers=h(nurse))
    assert replay.status_code == 200 and replay.json()["id"] == r.json()["id"]


def test_a_visit_note_without_a_device_time_is_still_refused_after_the_visit(db, client):
    nurse, _, booking, plan = started_plan(client, db)
    completed(db, booking, ended_ago=timedelta(hours=6))
    assert client.post(obs_url(plan["id"]), json={"body": TEXT}, headers=h(nurse)).status_code == 404


def test_a_visit_note_the_phone_wrote_after_the_visit_ended_is_refused(db, client):
    nurse, _, booking, plan = started_plan(client, db)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    r = client.post(obs_url(plan["id"]), json={"body": TEXT, "client_created_at": iso(end + timedelta(hours=4))},
                    headers=h(nurse))
    assert r.status_code == 404


def test_a_visit_note_older_than_the_offline_bound_is_refused(db, client):
    nurse, _, booking, plan = started_plan(client, db)
    _, end = completed(db, booking, ended_ago=timedelta(hours=100))
    r = client.post(obs_url(plan["id"]), json={"body": TEXT, "client_created_at": iso(end - timedelta(minutes=5))},
                    headers=h(nurse))
    assert r.status_code == 404


# --- vitals ----------------------------------------------------------------------------------------------------------------------

VITALS = "/api/v1/vitals/"


def vital_body(patient, recorder, **extra):
    return {"patient_id": str(patient.id), "recorded_by_user_id": str(recorder.id), "vital_type": "heart_rate", "value": "72",
            "unit": "bpm", **extra}


def test_a_vital_replay_returns_the_stored_reading(db, client):
    cg = make_caregiver(db)
    patient, _ = self_visit(db, cg)
    body = vital_body(patient, cg.user, client_entry_id=ENTRY, client_created_at=iso(datetime.utcnow() - timedelta(minutes=3)))
    first = client.post(VITALS, json=body, headers=h(cg))
    replay = client.post(VITALS, json=body, headers=h(cg))
    assert (first.status_code, replay.status_code) == (200, 200)
    assert replay.json()["id"] == first.json()["id"]
    assert db.query(PatientVital).filter_by(patient_id=patient.id).count() == 1
    assert first.json()["created_at"] and first.json()["client_created_at"]


def test_a_vital_with_the_same_id_and_a_different_value_is_refused(db, client):
    cg = make_caregiver(db)
    patient, _ = self_visit(db, cg)
    client.post(VITALS, json=vital_body(patient, cg.user, client_entry_id=ENTRY), headers=h(cg))
    r = client.post(VITALS, json=vital_body(patient, cg.user, client_entry_id=ENTRY, value="90"), headers=h(cg))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "client_entry_id_reused"


def test_a_vital_with_an_id_must_name_the_caller_as_recorder(db, client):
    cg, other = make_caregiver(db), make_caregiver(db)
    patient, _ = self_visit(db, cg)
    r = client.post(VITALS, json=vital_body(patient, other.user, client_entry_id=ENTRY), headers=h(cg))
    assert r.status_code == 403


def test_a_vital_idempotency_key_header_works(db, client):
    cg = make_caregiver(db)
    patient, _ = self_visit(db, cg)
    headers = {**h(cg), "Idempotency-Key": ENTRY_TWO}
    a = client.post(VITALS, json=vital_body(patient, cg.user), headers=headers)
    b = client.post(VITALS, json=vital_body(patient, cg.user), headers=headers)
    assert a.json()["id"] == b.json()["id"] and db.query(PatientVital).filter_by(patient_id=patient.id).count() == 1


@pytest.mark.parametrize("method", ["put", "delete"])
def test_a_saved_reading_cannot_be_edited_or_deleted_even_by_its_caregiver(db, client, method):
    cg = make_caregiver(db)
    patient, _ = self_visit(db, cg)
    saved = client.post(VITALS, json=vital_body(patient, cg.user), headers=h(cg)).json()
    kwargs = {} if method == "delete" else {"json": {"value": "90"}}
    r = getattr(client, method)(f"{VITALS}{saved['id']}", headers=h(cg), **kwargs)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "entry_is_final"
    assert db.get(PatientVital, saved["id"]).value == "72"


def test_a_patient_still_gets_the_403_on_edit_and_delete(db, client):
    patient = make_patient(db)
    ghost = "00000000-0000-4000-8000-000000000999"
    assert client.put(f"{VITALS}{ghost}", json={"value": "1"}, headers=auth_headers(patient.user)).status_code == 403
    assert client.delete(f"{VITALS}{ghost}", headers=auth_headers(patient.user)).status_code == 403


# --- typed booking notes (title and content) ---------------------------------------------------------------------------------------

def note_url(booking, suffix="create"):
    return f"/api/v1/booking/notes/{booking.id}/{suffix}"


def booking_note(text="Placeholder booking note", **extra):
    return {"title": "Placeholder title", "content": text, **extra}


@pytest.mark.parametrize("method", ["put", "patch", "delete"])
def test_a_saved_booking_note_cannot_be_edited_or_deleted(db, client, method):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    saved = client.post(note_url(booking), json=booking_note(), headers=h(cg)).json()
    kwargs = {} if method == "delete" else {"json": {"title": "x", "content": "changed"}}
    r = getattr(client, method)(note_url(booking, saved["id"]), headers=h(cg), **kwargs)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "entry_is_final"
    assert [n["content"] for n in client.get(f"/api/v1/booking/notes/{booking.id}", headers=h(cg)).json()] == ["Placeholder booking note"]


def test_a_booking_note_replay_follow_up_and_reuse(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    body = booking_note(client_entry_id=ENTRY, client_created_at=iso(datetime.utcnow() - timedelta(minutes=3)))
    first = client.post(note_url(booking), json=body, headers=h(cg))
    replay = client.post(note_url(booking), json=body, headers=h(cg))
    assert (first.status_code, replay.status_code) == (200, 200) or (first.status_code, replay.status_code) == (201, 200)
    assert replay.json()["id"] == first.json()["id"] and replay.json()["client_created_at"] is not None
    reused = client.post(note_url(booking), json={**body, "content": "Different"}, headers=h(cg))
    assert reused.status_code == 409 and reused.json()["detail"]["code"] == "client_entry_id_reused"
    follow = client.post(note_url(booking), json=booking_note("Follow-up", addendum_to_id=first.json()["id"]), headers=h(cg))
    assert follow.json()["addendum_to_id"] == first.json()["id"]
    bad = client.post(note_url(booking), json=booking_note("x", addendum_to_id="00000000-0000-4000-8000-000000000999"), headers=h(cg))
    assert bad.status_code == 422 and bad.json()["detail"]["code"] == "addendum_target_invalid"
    from app.db.models.booking import BookingNote
    assert db.query(BookingNote).filter_by(booking_id=booking.id).count() == 2


def test_a_booking_note_written_inside_the_window_syncs_late_and_not_outside_it(db, client):
    cg = make_caregiver(db)
    _, booking = self_visit(db, cg)
    _, end = completed(db, booking, ended_ago=timedelta(hours=6))
    refused = client.post(note_url(booking), json=booking_note(), headers=h(cg))
    assert refused.status_code == 409 and refused.json()["detail"]["code"] == "visit_not_active"
    late = booking_note(client_entry_id=ENTRY, client_created_at=iso(end - timedelta(minutes=10)))
    assert client.post(note_url(booking), json=late, headers=h(cg)).status_code in (200, 201)
    after = booking_note(client_created_at=iso(end + timedelta(hours=3)))
    assert client.post(note_url(booking), json=after, headers=h(cg)).status_code == 409
    replay = client.post(note_url(booking), json=late, headers=h(cg))
    assert replay.status_code == 200


# --- authorization always wins over "this entry is final" ------------------------------------------------------------------------
# A caregiver who may not see an entry must never learn whether it exists or is final: they get the route's own 404/403, not 409.

GHOST = "00000000-0000-4000-8000-000000000999"


def test_edit_or_delete_of_a_documentation_entry_by_someone_else_is_404_not_409(db, client):
    owner, stranger = make_caregiver(db), make_caregiver(db)
    _, booking = self_visit(db, owner)
    saved = client.post(doc_url(booking), json={"body": TEXT}, headers=h(owner)).json()
    for method in ("put", "patch", "delete"):
        r = getattr(client, method)(f"{doc_url(booking)}/{saved['id']}", headers=h(stranger))
        assert r.status_code == 404 and r.json()["detail"]["code"] == "not_found", method
    # the owner, who may read it, is told it is final
    assert client.delete(f"{doc_url(booking)}/{saved['id']}", headers=h(owner)).status_code == 409
    # and once their reading window is over, they get the same 404 as every other route
    completed(db, booking, ended_ago=timedelta(hours=30))
    assert client.delete(f"{doc_url(booking)}/{saved['id']}", headers=h(owner)).status_code == 404


def test_edit_or_delete_of_a_visit_note_by_a_caregiver_without_access_is_404_not_409(db, client):
    nurse, _, _, plan = started_plan(client, db)
    note = client.post(obs_url(plan["id"]), json={"body": TEXT}, headers=h(nurse)).json()
    stranger = make_caregiver(db)
    for method in ("put", "patch", "delete"):
        r = getattr(client, method)(f"{obs_url(plan['id'])}/{note['id']}", headers=h(stranger))
        assert r.status_code == 404, method
    assert client.patch(f"{obs_url(plan['id'])}/{note['id']}", headers=h(nurse)).status_code == 409


def test_edit_or_delete_of_a_typed_note_by_someone_else_is_404_not_409(db, client):
    owner, stranger = make_caregiver(db), make_caregiver(db)
    _, booking = self_visit(db, owner)
    saved = client.post(note_url(booking), json=booking_note(), headers=h(owner)).json()
    for method in ("put", "patch", "delete"):
        assert getattr(client, method)(note_url(booking, saved["id"]), headers=h(stranger)).status_code == 404, method
    assert client.delete(note_url(booking, saved["id"]), headers=h(owner)).status_code == 409


def test_edit_or_delete_of_a_vital_is_403_404_or_409_in_that_order(db, client):
    cg, stranger = make_caregiver(db), make_caregiver(db)
    patient, _ = self_visit(db, cg)
    saved = client.post(VITALS, json=vital_body(patient, cg.user), headers=h(cg)).json()
    for method in ("put", "delete"):
        kwargs = {} if method == "delete" else {"json": {"value": "90"}}
        no_access = getattr(client, method)(f"{VITALS}{saved['id']}", headers=h(stranger), **kwargs)
        assert no_access.status_code == 403 and no_access.json() == {"detail": "Access denied"}, method  # never "final"
        assert getattr(client, method)(f"{VITALS}{GHOST}", headers=h(cg), **kwargs).status_code == 404, method
        assert getattr(client, method)(f"{VITALS}{saved['id']}", headers=h(cg), **kwargs).status_code == 409, method


# --- corrections: a reading is corrected by a NEW reading ---------------------------------------------------------------------------

def test_a_correction_must_name_a_reading_of_the_same_patient_and_replays_cleanly(db, client):
    cg = make_caregiver(db)
    patient, _ = self_visit(db, cg)
    other_patient, _ = self_visit(db, cg)
    first = client.post(VITALS, json=vital_body(patient, cg.user), headers=h(cg)).json()
    foreign = client.post(VITALS, json=vital_body(other_patient, cg.user), headers=h(cg)).json()

    wrong = client.post(VITALS, json=vital_body(patient, cg.user, value="90", corrects_vital_id=foreign["id"]), headers=h(cg))
    assert wrong.status_code == 422 and wrong.json()["detail"]["code"] == "correction_target_invalid"
    ghost = client.post(VITALS, json=vital_body(patient, cg.user, value="90", corrects_vital_id=GHOST), headers=h(cg))
    assert ghost.status_code == 422

    fix = vital_body(patient, cg.user, value="90", corrects_vital_id=first["id"], client_entry_id=ENTRY)
    made = client.post(VITALS, json=fix, headers=h(cg))
    assert made.status_code == 200 and made.json()["corrects_vital_id"] == first["id"]
    replay = client.post(VITALS, json=fix, headers=h(cg))  # a retry of the correction: its target is superseded by it, still fine
    assert replay.status_code == 200 and replay.json()["id"] == made.json()["id"]
    assert db.query(PatientVital).filter_by(patient_id=patient.id).count() == 2
    listed = {v["id"]: v for v in client.get(f"{VITALS}{patient.id}", headers=h(cg)).json()}
    assert listed[first["id"]]["superseded"] is True and listed[made.json()["id"]]["superseded"] is False
