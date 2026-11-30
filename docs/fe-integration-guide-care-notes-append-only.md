# FE integration guide: append-only care notes and offline sync

| | |
|---|---|
| **Backend work package** | branch `feature/care-notes-append-only`, migration `0039_care_notes_append_only`; [SOP](sop/2026-11-30-care-notes-append-only-offline.md) |
| **Audience** | `apps/caregiver` (My documentation, care plan notes, vitals entry, the offline queue) |
| **Base URL** | local test harness; every path starts with `/api/v1` |
| **Source of truth** | Every body below is **rendered from a capture** in [`docs/fe-captures/care-notes-append-only/`](fe-captures/care-notes-append-only/) written by `app/tests/test_capture_care_notes_append_only.py` against the real app and a real Postgres. Names and ids are placeholders. |
| **Read this first** | section 6 (what the user will feel) and section 7 (what is verified live and what is not) |

The owner's care-services document, General Notes 2 and 3: a care provider cannot change documentation once saved but may keep adding notes, every saved entry is time-stamped and dated, drafts autosave, and notes can be written offline and sync by themselves. Nothing here removes a field an app already reads; every new request field is optional and every new response field is additive.

## 1. The rules

1. **A saved care entry is final.** There is no edit and no delete for the caregiver: `PUT`, `PATCH` and `DELETE` on a saved entry answer `409 entry_is_final` (section 4). To add to an entry, post a **follow-up** that points at it (`addendum_to_id`).
2. **The server's `created_at` is the authoritative time.** The phone sends its own clock as `client_created_at`; the server stores it beside `created_at` for audit and never uses it for display ordering. Show `created_at`.
3. **Every write that can come from the offline queue is idempotent.** The phone mints `client_entry_id` (a UUID) once, when the caregiver taps Save, and sends the same id with every retry. A retry of an entry the server already has answers **200 with the stored entry** instead of **201**. The header `Idempotency-Key` is accepted as a synonym (the body field wins if both are sent).
4. **The note windows still apply** (in progress, plus 2 hours after the visit for typed notes; the nurse's 2-hour grace for care-plan notes), with one addition: **an entry the phone wrote inside the window is still accepted when it syncs after the window closed.** The window is judged by `client_created_at`, not by when the request arrives. Limits: the entry may be no older than **72 hours** (`NOTES_OFFLINE_MAX_AGE_HOURS`), and `client_created_at` may be at most **10 minutes ahead** of the server clock; a suspended caregiver is refused; a cancelled visit is refused; a time before the visit started is refused, and so is a late entry for a visit the server has no recorded start for. Owner decision recorded in the SOP.
5. **The phone's clock is never trusted (security fix, 2026-11-30).** When a request arrives while the window is **open**, nothing is refused over a clock: the entry is saved and `created_at` is its time. If the `client_created_at` it carried is implausible (more than 10 minutes ahead, before the visit started, or older than 72 hours) the response returns **`client_created_at: null`** instead of echoing it (capture 013). Never treat a null `client_created_at` as an error and never retry because of it. In the closed-window (late sync) case an implausible time is a refusal, as before.
6. **A reading's `recorded_at` is bounded too (2026-11-30).** `recorded_at` orders "latest" and decides how fresh a reading is for care alerts, so the server no longer takes it as sent: a time more than 10 minutes ahead, or older than 72 hours, is replaced by the server's time, and a plausible one is capped at the server's now. Send the time the reading was taken as before; do not rely on a future or very old `recorded_at` being kept. A reading is also superseded **at most once**: a second correction of the same reading is exactly `422` with `detail.code` `correction_target_invalid` (not 409), even if two requests race; see capture 036 (section 5.1). Care alerts judge a reading's freshness by when it **arrived**, so a backdated `recorded_at` never suppresses an alert. `GET /vitals/{patient_id}/download` (CSV) has a final `superseded` column (`true`/`false`), and the AI insights (`GET /vitals/{patient_id}/insights`) are computed without superseded readings.

| Endpoint | Idempotent on `client_entry_id` | Follow-up (`addendum_to_id`) | Late sync by `client_created_at` | Edit / delete |
|---|---|---|---|---|
| `POST /caregiver/bookings/{id}/documentation` (own documentation) | yes | yes (your own entry, same visit) | yes | `409 entry_is_final` |
| `POST /caregiver/care-plans/{id}/observations` (care plan visit notes) | yes | yes (any note on the same plan) | yes | `409 entry_is_final` |
| `POST /booking/notes/{booking_id}/create` (typed visit notes, title and content) | yes | yes (your own note on the same visit) | yes | `409 entry_is_final` |
| `POST /vitals/` (a reading) | yes | not applicable | not applicable (no window) | `409 entry_is_final` |
| Voice notes (`/caregiver/visits/{id}/voice-notes`) | n/a, already idempotent on `client_request_id` | no | no | saved: `409 entry_is_final` |

**Voice notes cannot be saved offline.** The recording must reach the server to be turned into text, so the app does not queue them. What changed for voice notes: a **saved** voice note can no longer be deleted (`DELETE` answers `409 entry_is_final`); an unsaved one can still be discarded.

## 2. Own documentation: `POST /caregiver/bookings/{booking_id}/documentation`

Request fields: `body` (required, 1 to 4000 characters), `client_entry_id`, `client_created_at`, `addendum_to_id` (all optional).

First send, **201**:

<!-- capture: 001-documentation-create.json request.body -->
```json
{
  "body": "Placeholder: client ate a full breakfast.",
  "client_entry_id": "aaaaaaaa-0000-4000-8000-00000000000a",
  "client_created_at": "2026-11-30T13:04:08Z"
}
```

<!-- capture: 001-documentation-create.json response.body -->
```json
{
  "id": "aa53e401-d0ea-49af-80e2-eedcd737f18e",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "plan_id": null,
  "body": "Placeholder: client ate a full breakfast.",
  "created_at": "2026-11-30T13:08:08.633910",
  "client_created_at": "2026-11-30T13:04:08",
  "addendum_to_id": null
}
```

The same request again (a retry), **200**, the same `id`, nothing new written:

<!-- capture: 002-documentation-replay.json response.body -->
```json
{
  "id": "aa53e401-d0ea-49af-80e2-eedcd737f18e",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "plan_id": null,
  "body": "Placeholder: client ate a full breakfast.",
  "created_at": "2026-11-30T13:08:08.633910",
  "client_created_at": "2026-11-30T13:04:08",
  "addendum_to_id": null
}
```

The same `client_entry_id` with different text, **409**:

<!-- capture: 003-documentation-id-reused.json response.body -->
```json
{
  "detail": {
    "code": "client_entry_id_reused",
    "message": "This entry id was already used for a different note. Start a new note."
  }
}
```

A follow-up, **201**; `addendum_to_id` is the entry it continues:

<!-- capture: 004-documentation-follow-up.json response.body -->
```json
{
  "id": "d7dc707e-be12-47cc-9fd3-fd18f7acf8e9",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "plan_id": null,
  "body": "Placeholder: and later drank a glass of water.",
  "created_at": "2026-11-30T13:08:08.693001",
  "client_created_at": null,
  "addendum_to_id": "aa53e401-d0ea-49af-80e2-eedcd737f18e"
}
```

A follow-up to something that is not your entry on this visit, **422**:

<!-- capture: 005-documentation-follow-up-invalid.json response.body -->
```json
{
  "detail": {
    "code": "addendum_target_invalid",
    "message": "The note you are adding to was not found on this visit."
  }
}
```

The list (`GET /caregiver/bookings/{booking_id}/documentation`) is newest first and every item carries the new fields:

<!-- capture: 008-documentation-list.json response.body -->
```json
{
  "items": [
    {
      "id": "d7dc707e-be12-47cc-9fd3-fd18f7acf8e9",
      "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
      "plan_id": null,
      "body": "Placeholder: and later drank a glass of water.",
      "created_at": "2026-11-30T13:08:08.693001",
      "client_created_at": null,
      "addendum_to_id": "aa53e401-d0ea-49af-80e2-eedcd737f18e"
    },
    {
      "id": "da7074b9-5b36-4bae-ac08-54a031078479",
      "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
      "plan_id": null,
      "body": "Placeholder: the phone clock is two days ahead.",
      "created_at": "2026-11-30T13:08:08.672032",
      "client_created_at": null,
      "addendum_to_id": null
    },
    {
      "id": "aa53e401-d0ea-49af-80e2-eedcd737f18e",
      "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
      "plan_id": null,
      "body": "Placeholder: client ate a full breakfast.",
      "created_at": "2026-11-30T13:08:08.633910",
      "client_created_at": "2026-11-30T13:04:08",
      "addendum_to_id": null
    }
  ],
  "can_add": true,
  "closes_at": null,
  "readable_until": null
}
```

### 2.1 When the window has closed

The visit ended 6 hours ago. An entry with no device time is refused, **409**:

<!-- capture: 010-documentation-closed-no-device-time.json response.body -->
```json
{
  "detail": {
    "code": "visit_not_active",
    "message": "Notes can be added during a visit and for a short time after it ends."
  }
}
```

An entry the phone wrote 20 minutes before the visit ended is accepted, **201**:

<!-- capture: 011-documentation-late-accepted.json response.body -->
```json
{
  "id": "0ba2969b-0eda-4b14-9a11-ab6120a061fd",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "plan_id": null,
  "body": "Placeholder: written on the phone during the visit, offline.",
  "created_at": "2026-11-30T13:08:08.746720",
  "client_created_at": "2026-11-30T06:48:08",
  "addendum_to_id": null
}
```

An entry the phone says it wrote after the window is refused, **409**, the same body as above:

<!-- capture: 012-documentation-late-refused-after-window.json response.body -->
```json
{
  "detail": {
    "code": "visit_not_active",
    "message": "Notes can be added during a visit and for a short time after it ends."
  }
}
```

## 3. Visit notes (care plan observations): `POST /caregiver/care-plans/{plan_id}/observations`

Same three optional fields next to `body` and `category`.

<!-- capture: 020-note-create.json response.body -->
```json
{
  "id": "178fb3bb-5cff-4111-9ed5-93a30e5203a0",
  "category": "observation",
  "body": "Placeholder: slept through the night.",
  "author": {
    "name": "Test Caregiver",
    "kind": "caregiver"
  },
  "created_at": "2026-11-30T13:08:09.346298",
  "client_created_at": "2026-11-30T13:06:09",
  "addendum_to_id": null
}
```

A retry, **200**, the same note:

<!-- capture: 021-note-replay.json response.body -->
```json
{
  "id": "178fb3bb-5cff-4111-9ed5-93a30e5203a0",
  "category": "observation",
  "body": "Placeholder: slept through the night.",
  "author": {
    "name": "Test Caregiver",
    "kind": "caregiver"
  },
  "created_at": "2026-11-30T13:08:09.346298",
  "client_created_at": "2026-11-30T13:06:09",
  "addendum_to_id": null
}
```

A follow-up, **201**:

<!-- capture: 022-note-follow-up.json response.body -->
```json
{
  "id": "b4dd7698-78a3-489f-8a94-b77a30b07654",
  "category": "observation",
  "body": "Placeholder: woke once, settled quickly.",
  "author": {
    "name": "Test Caregiver",
    "kind": "caregiver"
  },
  "created_at": "2026-11-30T13:08:09.372977",
  "client_created_at": null,
  "addendum_to_id": "178fb3bb-5cff-4111-9ed5-93a30e5203a0"
}
```

A note the phone wrote during a visit that ended 6 hours ago is accepted, **201**:

<!-- capture: 024-note-late-accepted.json response.body -->
```json
{
  "id": "c759a7f4-626e-4f53-8ae0-27260adfa5d8",
  "category": "observation",
  "body": "Placeholder: written offline during the visit, synced later.",
  "author": {
    "name": "Test Caregiver",
    "kind": "caregiver"
  },
  "created_at": "2026-11-30T13:08:09.412975",
  "client_created_at": "2026-11-30T06:53:09",
  "addendum_to_id": null
}
```

With no device time, after the grace, the answer is the **same 404 as any lost access** (not the `409 visit_not_active` of the documentation route):

<!-- capture: 025-note-closed-no-device-time.json response.body -->
```json
{
  "detail": "Care plan not found"
}
```

**Field-nesting trap:** on this route the error is a plain string (`"Care plan not found"`), on the documentation route it is an object `{code, message}`. A failure that can never succeed is `404` here and `409 visit_not_active` there; the app's queue treats both as permanent.

## 3a. Typed visit notes: `POST /booking/notes/{booking_id}/create`

The note with a title and a text (the Note Taker screen). Same three optional fields next to `title`, `content`. **This route answers 200 for a create and for a replay** (it never returned 201): tell them apart by the id, not the status. A refusal because the window closed is `409 visit_not_active`, like the own-documentation route. `GET /booking/notes/{booking_id}` also returns the new fields (the patient can read this list too; `client_created_at` and `addendum_to_id` are additive).

<!-- capture: 040-booking-note-create.json response.body -->
```json
{
  "id": "129e67f9-552a-4e39-b1fe-9525bda6a8aa",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "caregiver_id": "85d81d73-ddeb-4b29-b3c6-0580e066049f",
  "title": "Placeholder title",
  "content": "Placeholder: took lunch well.",
  "audio_transcript": null,
  "ai_summary": null,
  "ai_keywords": null,
  "ai_recommendations": null,
  "created_at": "2026-11-30T13:08:10.179763",
  "client_created_at": "2026-11-30T13:03:10",
  "addendum_to_id": null
}
```

<!-- capture: 041-booking-note-replay.json response.body -->
```json
{
  "id": "129e67f9-552a-4e39-b1fe-9525bda6a8aa",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "caregiver_id": "85d81d73-ddeb-4b29-b3c6-0580e066049f",
  "title": "Placeholder title",
  "content": "Placeholder: took lunch well.",
  "audio_transcript": null,
  "ai_summary": null,
  "ai_keywords": null,
  "ai_recommendations": null,
  "created_at": "2026-11-30T13:08:10.179763",
  "client_created_at": "2026-11-30T13:03:10",
  "addendum_to_id": null
}
```

<!-- capture: 042-booking-note-follow-up.json response.body -->
```json
{
  "id": "064e440e-9fd2-4fae-825e-efb472ca0394",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "caregiver_id": "85d81d73-ddeb-4b29-b3c6-0580e066049f",
  "title": "Placeholder follow-up",
  "content": "Placeholder: and took a short walk.",
  "audio_transcript": null,
  "ai_summary": null,
  "ai_keywords": null,
  "ai_recommendations": null,
  "created_at": "2026-11-30T13:08:10.201219",
  "client_created_at": null,
  "addendum_to_id": "129e67f9-552a-4e39-b1fe-9525bda6a8aa"
}
```

<!-- capture: 044-booking-note-list.json response.body -->
```json
[
  {
    "id": "064e440e-9fd2-4fae-825e-efb472ca0394",
    "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
    "caregiver_id": "85d81d73-ddeb-4b29-b3c6-0580e066049f",
    "title": "Placeholder follow-up",
    "content": "Placeholder: and took a short walk.",
    "audio_transcript": null,
    "ai_summary": null,
    "ai_keywords": null,
    "ai_recommendations": null,
    "created_at": "2026-11-30T13:08:10.201219",
    "client_created_at": null,
    "addendum_to_id": "129e67f9-552a-4e39-b1fe-9525bda6a8aa"
  },
  {
    "id": "129e67f9-552a-4e39-b1fe-9525bda6a8aa",
    "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
    "caregiver_id": "85d81d73-ddeb-4b29-b3c6-0580e066049f",
    "title": "Placeholder title",
    "content": "Placeholder: took lunch well.",
    "audio_transcript": null,
    "ai_summary": null,
    "ai_keywords": null,
    "ai_recommendations": null,
    "created_at": "2026-11-30T13:08:10.179763",
    "client_created_at": "2026-11-30T13:03:10",
    "addendum_to_id": null
  }
]
```

## 4. Edit and delete are refused

<!-- capture: 006-documentation-edit-refused.json response.body -->
```json
{
  "detail": {
    "code": "entry_is_final",
    "message": "Saved care notes cannot be changed or deleted. Add a follow-up note instead."
  }
}
```

`PATCH` and `DELETE` on the documentation entry, on a care plan visit note (`/care-plans/{plan_id}/observations/{note_id}`), `PUT`/`PATCH`/`DELETE` on a typed note (`/booking/notes/{booking_id}/{note_id}`, capture `043`) and `PUT`/`DELETE` on a vital all answer this exact body with status 409 (the vital routes are `PUT /vitals/{id}` and `DELETE /vitals/{id}`; a **patient** still gets the earlier `403 Vitals are recorded by your caregiver during a visit.` first). The app has no edit or delete control for a saved entry, so a caregiver never sees this body.

## 5. Vitals: `POST /vitals/`

**Authorization comes before "final" on every edit/delete route:** a caregiver who may not see an entry gets the route's own refusal (404 on the note, documentation and care plan routes, `403 Access denied` on the vitals routes, 404 for an unknown reading), never `409 entry_is_final`. Only someone who may see the entry learns it is final.

New optional request fields: `client_entry_id`, `client_created_at`. New response fields: `created_at` (the server's clock) and `client_created_at`. **A create and a replay both answer 200** (this route never returned 201): tell them apart by the id, not the status. When `client_entry_id` is sent, `recorded_by_user_id` must be the caller's own user id (else 403 `Access denied`).

<!-- capture: 030-vital-create.json response.body -->
```json
{
  "vital_type": "heart_rate",
  "value": "72",
  "unit": "bpm",
  "source": "manual",
  "recorded_at": "2026-11-30T13:08:09.740959",
  "notes": null,
  "id": "7529acdd-ac16-4180-bd4e-cb1210555adc",
  "patient_id": "c3085b90-a876-4254-bd0e-e66dcbc4537b",
  "recorded_by_user_id": "e15c9826-41e9-451c-bc23-ea7d3e7c9555",
  "created_at": "2026-11-30T13:08:09.740963",
  "client_created_at": "2026-11-30T13:05:09",
  "corrects_vital_id": null,
  "correction_not_applied": false,
  "superseded": false,
  "flag": {
    "status": "normal",
    "label": "Normal",
    "reason": null,
    "emergency": false,
    "message": null
  },
  "glucose_context": null
}
```

<!-- capture: 032-vital-id-reused.json response.body -->
```json
{
  "detail": {
    "code": "client_entry_id_reused",
    "message": "This entry id was already used for a different note. Start a new note."
  }
}
```

(The message text of `client_entry_id_reused` says "note" for a vital too: it is one shared string.)

### 5.1 Correcting a reading

A reading is never edited. To correct one, post a **new** reading with `corrects_vital_id` set to the earlier one. The new reading is rated on its own (it can raise its own care alert); the earlier reading stays on the record, unchanged, with `superseded: true`, and no longer counts as the latest reading in the client profile. Correct the *latest* reading only: a reading that was already corrected, one that does not exist, or one of another patient is `422 correction_target_invalid`.

**Only the person who recorded a reading can correct it (security fix, 2026-11-30).** Being allowed to see a patient's readings is not enough. If anyone else (a colleague on the same client) sends `corrects_vital_id` for that reading, the server does **not** refuse and does **not** supersede: it saves their reading as a NEW, independent one and answers `200` with `corrects_vital_id: null` and **`correction_not_applied: true`** (capture 038). The earlier reading is untouched and still counts as the latest. `recorded_by_user_id` must always be the caller's own user id, with or without `client_entry_id` (else `403 Access denied`, capture 039). `correction_not_applied` is a create-response field only: it is `false` on a normal save and is not in the list. **UX instruction:** when it is `true`, tell the caregiver "Saved as a new reading. Only the person who recorded the earlier reading can correct it." and show both readings.

<!-- capture: 035-vital-correction.json response.body -->
```json
{
  "vital_type": "heart_rate",
  "value": "130",
  "unit": "bpm",
  "source": "manual",
  "recorded_at": "2026-11-30T13:08:09.824560",
  "notes": null,
  "id": "47d56467-b620-42ca-9e59-5e34071474f2",
  "patient_id": "c3085b90-a876-4254-bd0e-e66dcbc4537b",
  "recorded_by_user_id": "e15c9826-41e9-451c-bc23-ea7d3e7c9555",
  "created_at": "2026-11-30T13:08:09.824562",
  "client_created_at": "2026-11-30T13:05:09",
  "corrects_vital_id": "7529acdd-ac16-4180-bd4e-cb1210555adc",
  "correction_not_applied": false,
  "superseded": false,
  "flag": {
    "status": "high",
    "label": "High",
    "reason": "Heart rate above 100 bpm. Tell the family or the patient's doctor for a medical review.",
    "emergency": false,
    "message": null
  },
  "glucose_context": null
}
```

<!-- capture: 036-vital-correction-again-refused.json response.body -->
```json
{
  "detail": {
    "code": "correction_target_invalid",
    "message": "The reading you are correcting was not found, or it has already been corrected."
  }
}
```

The list marks the corrected reading (`GET /vitals/{patient_id}`, two rows trimmed to the relevant fields in the capture file):

<!-- capture: 037-vital-list-with-superseded.json response.body first=2 -->
```json
[
  {
    "vital_type": "heart_rate",
    "value": "130",
    "unit": "bpm",
    "source": "manual",
    "recorded_at": "2026-11-30T13:08:09.824560",
    "notes": null,
    "id": "47d56467-b620-42ca-9e59-5e34071474f2",
    "patient_id": "c3085b90-a876-4254-bd0e-e66dcbc4537b",
    "recorded_by_user_id": "e15c9826-41e9-451c-bc23-ea7d3e7c9555",
    "created_at": "2026-11-30T13:08:09.824562",
    "client_created_at": "2026-11-30T13:05:09",
    "corrects_vital_id": "7529acdd-ac16-4180-bd4e-cb1210555adc",
    "correction_not_applied": false,
    "superseded": false,
    "flag": {
      "status": "high",
      "label": "High",
      "reason": "Heart rate above 100 bpm. Tell the family or the patient's doctor for a medical review.",
      "emergency": false,
      "message": null
    },
    "glucose_context": null
  },
  {
    "vital_type": "heart_rate",
    "value": "72",
    "unit": "bpm",
    "source": "manual",
    "recorded_at": "2026-11-30T13:08:09.740959",
    "notes": null,
    "id": "7529acdd-ac16-4180-bd4e-cb1210555adc",
    "patient_id": "c3085b90-a876-4254-bd0e-e66dcbc4537b",
    "recorded_by_user_id": "e15c9826-41e9-451c-bc23-ea7d3e7c9555",
    "created_at": "2026-11-30T13:08:09.740963",
    "client_created_at": "2026-11-30T13:05:09",
    "corrects_vital_id": null,
    "correction_not_applied": false,
    "superseded": true,
    "flag": {
      "status": "normal",
      "label": "Normal",
      "reason": null,
      "emergency": false,
      "message": null
    },
    "glucose_context": null
  }
]
```

**New response fields on every vital:** `corrects_vital_id` (null for a first reading) and `superseded` (false unless a later reading corrects this one). The create response also carries `correction_not_applied` (see above). **UX instruction:** show a superseded reading struck through with "Corrected", never hide it.

<!-- capture: 038-vital-correction-by-someone-else-not-applied.json response.body -->
```json
{
  "vital_type": "heart_rate",
  "value": "60",
  "unit": "bpm",
  "source": "manual",
  "recorded_at": "2026-11-30T13:08:10.143935",
  "notes": null,
  "id": "af81bab8-3dde-4663-9ecd-25ad6461ae9d",
  "patient_id": "c3085b90-a876-4254-bd0e-e66dcbc4537b",
  "recorded_by_user_id": "9df57039-ed7b-43bc-8da5-3fc2bafe1d9e",
  "created_at": "2026-11-30T13:08:10.143937",
  "client_created_at": null,
  "corrects_vital_id": null,
  "correction_not_applied": true,
  "superseded": false,
  "flag": {
    "status": "normal",
    "label": "Normal",
    "reason": null,
    "emergency": false,
    "message": null
  },
  "glucose_context": null
}
```

<!-- capture: 039-vital-recorded-in-another-name-refused.json response.body -->
```json
{
  "detail": "Access denied"
}
```

<!-- capture: 013-documentation-device-time-implausible.json response.body (an own-documentation entry whose phone clock was two days ahead) -->
```json
{
  "id": "da7074b9-5b36-4bae-ac08-54a031078479",
  "booking_id": "8bde5090-2845-4a69-b857-f2d9c945c00e",
  "plan_id": null,
  "body": "Placeholder: the phone clock is two days ahead.",
  "created_at": "2026-11-30T13:08:08.672032",
  "client_created_at": null,
  "addendum_to_id": null
}
```

<!-- capture: 033-vital-edit-refused.json response.body -->
```json
{
  "detail": {
    "code": "entry_is_final",
    "message": "Saved care notes cannot be changed or deleted. Add a follow-up note instead."
  }
}
```

## 6. What the user will feel (instructions, not trivia)

* **Never show an edit or delete control on a saved entry.** Show "Add a follow-up" instead. Show every saved entry with its **date and time** from `created_at`, and a follow-up under or next to the entry it continues (`addendum_to_id`).
* **A draft is not the record.** While the caregiver types, the app saves the draft on the phone and labels it "Draft, not saved to the record". The label goes away only when the caregiver taps Save.
* **Offline Save is a real save, locally.** The app writes the entry to the phone's secure storage and says "Saved on this phone, will sync". It syncs by itself (app start, app foreground, a retry timer with backoff 5 s to 2 min); there is also a "Sync now" button.
* **An entry that can never succeed is never dropped.** `visit_not_active` (409), `not_found` (404), `plan_not_editable` (409), `addendum_target_invalid` (422), and any other 4xx except 408/429/401 stay on the phone with a plain explanation, the text, and a way to copy it. The caregiver removes it, not the app.
* **The entry's time on the record is the time it reached the server.** An entry written offline at 14:05 and synced at 16:40 shows 16:40 as `created_at` and 14:05 as `client_created_at`. The app shows the device time on its own "waiting" card and the server time once it is on the record.
* **After the app was killed while offline**, the app cannot open a visit screen (the visit list needs the network). Drafts and queued entries are on the phone and reappear when the screen opens again with a connection (see the SOP, limitation 1).

## 7. Verification

| Behaviour | Verified |
|---|---|
| Idempotent create and replay for documentation, care plan notes, typed notes, vitals (201/200, 200/200 for typed notes and vitals), id reused (409) | **Live** (captures 001-003, 020-021, 030-032, 040-041) |
| Follow-up link and invalid target (422) | **Live** (004, 005, 022, 042); typed-note invalid target: tests only |
| Edit and delete refused with `409 entry_is_final` (documentation, care plan note, typed note, vital) | **Live** (006, 007, 023, 033, 034, 043) |
| Late sync inside the window accepted; after the window, over 72 hours, in the future, before the visit start refused | **Live** for accepted and after-window (011, 012, 024, 025); typed notes late sync: tests only; the 72 h, future-clock, before-start, suspended and cancelled cases are **tests only** (`test_care_notes_append_only.py`) |
| A colleague's correction is saved as an independent reading (`correction_not_applied: true`), recorder forged in the body refused (403), implausible phone time returned as null | **Live** (038, 039, 013); the other skewed-clock, replay and addendum cases are **tests only** (`test_care_notes_security.py`) |
| Second correction is `422 correction_target_invalid` (not 409) | **Live** (capture 036) |
| `recorded_at` clamped (future, past beyond 72 h, `+01:00` offset at the skew edge); a racing correction refused, backdated critical reading still alerts, CSV `superseded` column, insights without superseded readings | **Tests only** (`test_care_notes_security.py`, `test_vital_superseded_once_migration.py`); the request/response shapes did not change, so no new capture |
| Saved voice note delete refused | **Test only** (`test_voice_notes_api.py`); no capture |
| `Idempotency-Key` header as a synonym | **Test only** |
| Real phone offline behaviour (airplane mode), background sync, keychain persistence across a kill | **Not exercised**: needs a phone. See the monorepo SOP for the steps |
