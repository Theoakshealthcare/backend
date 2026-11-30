"""Writes the live captures behind docs/fe-integration-guide-care-notes-append-only.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_CARE_NOTES=1 poetry run pytest app/tests/test_capture_care_notes_append_only.py -q

Every body in the guide is one of these files, byte for byte. Names and ids are placeholders made up here; the tokens are replaced
by a placeholder.
"""

import json
import os
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from app.db.models.booking import BookingStatus
from app.tests.care_plan_helpers import BASE, colleague, h, self_visit, started_plan
from app.tests.factories import make_caregiver

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_CARE_NOTES"), reason="capture run only")
OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "care-notes-append-only"
ENTRY_A = "aaaaaaaa-0000-4000-8000-00000000000a"  # placeholder client entry ids
ENTRY_B = "bbbbbbbb-0000-4000-8000-00000000000b"
ENTRY_C = "cccccccc-0000-4000-8000-00000000000c"
ENTRY_D = "dddddddd-0000-4000-8000-00000000000d"


def iso(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat() + "Z"


def _save(name, r, method="GET", body=None, note=None, headers=None):
    payload = r.json() if r.content else None
    doc = {"request": {"method": method, "path": r.request.url.path + (f"?{r.request.url.query}" if r.request.url.query else ""),
                       "auth": "Bearer <ACCESS_TOKEN_JWT>", "body": body},
           "response": {"status_code": r.status_code, "body": payload}}
    if note:
        doc["note"] = note
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / name).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return r


def test_capture(db, client):
    cg = make_caregiver(db, full_name="Placeholder Caregiver Chidi")
    _, booking = self_visit(db, cg)
    doc = f"{BASE}/bookings/{booking.id}/documentation"
    wrote = datetime.utcnow() - timedelta(minutes=4)

    # --- the caregiver's own documentation ---------------------------------------------------------------------------
    first = {"body": "Placeholder: client ate a full breakfast.", "client_entry_id": ENTRY_A, "client_created_at": iso(wrote)}
    created = _save("001-documentation-create.json", client.post(doc, json=first, headers=h(cg)), "POST", first,
                    note="First send: 201. `created_at` is the server's clock; `client_created_at` is what the phone sent.")
    _save("002-documentation-replay.json", client.post(doc, json=first, headers=h(cg)), "POST", first,
          note="The same request again (a retry from the offline queue): 200 and the same entry. Nothing new is written.")
    skewed = {"body": "Placeholder: the phone clock is two days ahead.", "client_entry_id": "aaaaaaaa-0000-4000-8000-0000000000a2",
              "client_created_at": iso(datetime.utcnow() + timedelta(days=2))}
    _save("013-documentation-device-time-implausible.json", client.post(doc, json=skewed, headers=h(cg)), "POST", skewed,
          note="Visit in progress, phone clock far ahead: the entry is SAVED (a note is never lost over a clock), `client_created_at` "
               "comes back null because the server does not believe it, and `created_at` is the server's time.")
    other = {**first, "body": "Placeholder: a different text under the same id."}
    _save("003-documentation-id-reused.json", client.post(doc, json=other, headers=h(cg)), "POST", other)
    follow = {"body": "Placeholder: and later drank a glass of water.", "client_entry_id": ENTRY_B,
              "addendum_to_id": created.json()["id"]}
    _save("004-documentation-follow-up.json", client.post(doc, json=follow, headers=h(cg)), "POST", follow,
          note="A follow-up to the first entry: `addendum_to_id` points at it.")
    bad = {"body": "Placeholder: follow-up to nothing.", "addendum_to_id": "00000000-0000-4000-8000-000000000999"}
    _save("005-documentation-follow-up-invalid.json", client.post(doc, json=bad, headers=h(cg)), "POST", bad)
    edit = {"body": "Placeholder: changed."}
    _save("006-documentation-edit-refused.json", client.put(f"{doc}/{created.json()['id']}", json=edit, headers=h(cg)), "PUT", edit,
          note="PATCH and DELETE answer the same 409.")
    _save("007-documentation-delete-refused.json", client.delete(f"{doc}/{created.json()['id']}", headers=h(cg)), "DELETE")
    _save("008-documentation-list.json", client.get(doc, headers=h(cg)),
          note="Newest first. Every entry carries `created_at`, `client_created_at` and `addendum_to_id`.")

    # --- the window closed, an offline entry syncs late --------------------------------------------------------------
    end = datetime.utcnow() - timedelta(hours=6)
    booking.status = BookingStatus.COMPLETED
    booking.actual_end_time = end
    booking.actual_start_time = end - timedelta(hours=2)
    db.commit()
    plain = {"body": "Placeholder: typed after the window, no device time."}
    _save("010-documentation-closed-no-device-time.json", client.post(doc, json=plain, headers=h(cg)), "POST", plain,
          note="The visit ended 6 hours ago (the 2-hour window is over). An online entry with no device time is refused.")
    late = {"body": "Placeholder: written on the phone during the visit, offline.", "client_entry_id": ENTRY_C,
            "client_created_at": iso(end - timedelta(minutes=20))}
    _save("011-documentation-late-accepted.json", client.post(doc, json=late, headers=h(cg)), "POST", late,
          note="The same window, but the phone wrote the entry 20 minutes before the visit ended: accepted, judged by `client_created_at`.")
    after = {"body": "Placeholder: written after the window.", "client_created_at": iso(end + timedelta(hours=3))}
    _save("012-documentation-late-refused-after-window.json", client.post(doc, json=after, headers=h(cg)), "POST", after,
          note="The phone says it wrote this 3 hours after the visit ended: refused, the same 409.")

    # --- care-plan visit notes ----------------------------------------------------------------------------------------
    nurse, _, nurse_booking, plan = started_plan(client, db)
    obs = f"{BASE}/care-plans/{plan['id']}/observations"
    note = {"body": "Placeholder: slept through the night.", "category": "observation", "client_entry_id": ENTRY_D,
            "client_created_at": iso(datetime.utcnow() - timedelta(minutes=2))}
    saved = _save("020-note-create.json", client.post(obs, json=note, headers=h(nurse)), "POST", note)
    _save("021-note-replay.json", client.post(obs, json=note, headers=h(nurse)), "POST", note, note="A retry: 200 and the same note.")
    follow = {"body": "Placeholder: woke once, settled quickly.", "addendum_to_id": saved.json()["id"]}
    _save("022-note-follow-up.json", client.post(obs, json=follow, headers=h(nurse)), "POST", follow)
    _save("023-note-edit-refused.json", client.patch(f"{obs}/{saved.json()['id']}", json={"body": "x"}, headers=h(nurse)), "PATCH",
          {"body": "x"})
    n_end = datetime.utcnow() - timedelta(hours=6)
    nurse_booking.status = BookingStatus.COMPLETED
    nurse_booking.actual_end_time = n_end
    nurse_booking.actual_start_time = n_end - timedelta(hours=2)
    db.commit()
    late_note = {"body": "Placeholder: written offline during the visit, synced later.", "client_entry_id": "eeeeeeee-0000-4000-8000-00000000000e",
                 "client_created_at": iso(n_end - timedelta(minutes=15))}
    _save("024-note-late-accepted.json", client.post(obs, json=late_note, headers=h(nurse)), "POST", late_note,
          note="The visit ended 6 hours ago; the note was written on the phone 15 minutes before it ended: accepted.")
    closed = {"body": "Placeholder: no device time, after the visit."}
    _save("025-note-closed-no-device-time.json", client.post(obs, json=closed, headers=h(nurse)), "POST", closed,
          note="No device time and the grace is over: the same 404 as any lost access.")

    # --- vitals -------------------------------------------------------------------------------------------------------
    patient, v_booking = self_visit(db, cg, status=BookingStatus.IN_PROGRESS)
    vital = {"patient_id": str(patient.id), "recorded_by_user_id": "<CAREGIVER_USER_ID>", "vital_type": "heart_rate", "value": "72",
             "unit": "bpm", "client_entry_id": "ffffffff-0000-4000-8000-00000000000f", "client_created_at": iso(datetime.utcnow() - timedelta(minutes=3))}
    real = {**vital, "recorded_by_user_id": str(cg.user_id)}
    made = client.post("/api/v1/vitals/", json=real, headers=h(cg))
    _save("030-vital-create.json", made, "POST", vital, note="`created_at` is the server's clock. Status is 200 for a create AND for a replay.")
    _save("031-vital-replay.json", client.post("/api/v1/vitals/", json=real, headers=h(cg)), "POST", vital,
          note="A retry with the same `client_entry_id`: 200 and the same id.")
    changed = {**real, "value": "90"}
    _save("032-vital-id-reused.json", client.post("/api/v1/vitals/", json=changed, headers=h(cg)), "POST", {**vital, "value": "90"})
    _save("033-vital-edit-refused.json", client.put(f"/api/v1/vitals/{made.json()['id']}", json={"value": "90"}, headers=h(cg)), "PUT",
          {"value": "90"})
    _save("034-vital-delete-refused.json", client.delete(f"/api/v1/vitals/{made.json()['id']}", headers=h(cg)), "DELETE")
    fix = {**real, "value": "130", "client_entry_id": "ffffffff-0000-4000-8000-0000000000ff", "corrects_vital_id": made.json()["id"]}
    _save("035-vital-correction.json", client.post("/api/v1/vitals/", json=fix, headers=h(cg)), "POST",
          {**fix, "recorded_by_user_id": "<CAREGIVER_USER_ID>", "corrects_vital_id": "<ID OF THE READING BEING CORRECTED>"},
          note="A correction is a NEW reading: rated on its own (`flag` is High for 130 bpm), `corrects_vital_id` names the earlier one.")
    _save("036-vital-correction-again-refused.json", client.post("/api/v1/vitals/", json={**real, "value": "131", "client_entry_id": "ffffffff-0000-4000-8000-0000000000f0",
                                                                                 "corrects_vital_id": made.json()["id"]}, headers=h(cg)),
          "POST", {**real, "value": "131", "recorded_by_user_id": "<CAREGIVER_USER_ID>", "corrects_vital_id": "<ID ALREADY CORRECTED>"},
          note="The reading was already corrected once.")
    _save("037-vital-list-with-superseded.json", client.get(f"/api/v1/vitals/{patient.id}", headers=h(cg)),
          note="The corrected reading stays on the record with `superseded: true`; the correction has `superseded: false`.")
    # a colleague with access to the same patient cannot supersede this caregiver's reading: it is saved as an independent one
    helper = colleague(db, patient)
    by_helper = {"patient_id": str(patient.id), "recorded_by_user_id": str(helper.user_id), "vital_type": "heart_rate", "value": "60",
                 "unit": "bpm", "client_entry_id": "ffffffff-0000-4000-8000-0000000000a1", "corrects_vital_id": fix["corrects_vital_id"]}
    _save("038-vital-correction-by-someone-else-not-applied.json", client.post("/api/v1/vitals/", json=by_helper, headers=h(helper)), "POST",
          {**by_helper, "recorded_by_user_id": "<COLLEAGUE_USER_ID>", "corrects_vital_id": "<ID OF A READING SOMEONE ELSE RECORDED>"},
          note="Only the person who recorded a reading may correct it. Anyone else gets 200 with `corrects_vital_id: null` and "
               "`correction_not_applied: true`: a NEW, independent reading. The earlier one is unchanged and still counts.")
    forged = {**by_helper, "recorded_by_user_id": str(cg.user_id), "client_entry_id": None}
    _save("039-vital-recorded-in-another-name-refused.json", client.post("/api/v1/vitals/", json=forged, headers=h(helper)), "POST",
          {**forged, "recorded_by_user_id": "<SOMEONE ELSE'S USER ID>"}, note="`recorded_by_user_id` must be the caller's own id.")
    assert v_booking is not None

    # --- typed booking notes (title and content) -----------------------------------------------------------------------
    bn_url = f"/api/v1/booking/notes/{booking.id}/create"
    booking.status = BookingStatus.IN_PROGRESS
    booking.actual_end_time = None
    db.commit()
    bn = {"title": "Placeholder title", "content": "Placeholder: took lunch well.", "client_entry_id": "99999999-0000-4000-8000-000000000009",
          "client_created_at": iso(datetime.utcnow() - timedelta(minutes=5))}
    made_note = _save("040-booking-note-create.json", client.post(bn_url, json=bn, headers=h(cg)), "POST", bn,
                      note="Status is 200 for a create AND for a replay (this route never returned 201).")
    _save("041-booking-note-replay.json", client.post(bn_url, json=bn, headers=h(cg)), "POST", bn, note="A retry: the same note.")
    follow = {"title": "Placeholder follow-up", "content": "Placeholder: and took a short walk.", "addendum_to_id": made_note.json()["id"]}
    _save("042-booking-note-follow-up.json", client.post(bn_url, json=follow, headers=h(cg)), "POST", follow)
    _save("043-booking-note-edit-refused.json", client.put(f"/api/v1/booking/notes/{booking.id}/{made_note.json()['id']}",
                                                         json={"title": "x", "content": "y"}, headers=h(cg)), "PUT",
          {"title": "x", "content": "y"})
    _save("044-booking-note-list.json", client.get(f"/api/v1/booking/notes/{booking.id}", headers=h(cg)),
          note="Every note carries `created_at` (the server's), `client_created_at` and `addendum_to_id`.")

