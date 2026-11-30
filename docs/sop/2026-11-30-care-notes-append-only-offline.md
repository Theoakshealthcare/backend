# SOP: append-only care notes and offline sync (backend)

| | |
|---|---|
| **What shipped** | Every care entry a caregiver writes is final once saved (edit and delete answer `409 entry_is_final`); a follow-up note can link to the entry it continues; every entry carries the server's `created_at` plus the phone's `client_created_at`; the three write routes a phone can queue (own documentation, visit notes, vitals) accept `client_entry_id` / `Idempotency-Key` so a retry returns the stored entry; an entry written on the phone inside the note window is accepted when it syncs after the window closed. |
| **Branch / PR** | backend `feature/care-notes-append-only` (PR to `develop`). Monorepo side: `feature/care-notes-append-only-offline`. Not merged: waits for the owner's "merge #N" and green CI. |
| **Migration** | `0039_care_notes_append_only` (`down_revision` = `0038_care_package_catalogue`, the single head of `develop` after #97). **The lead re-points the chain at merge time** if another migration merges first (0040 and 0041 are queued behind this one). No test names this revision as the head. |
| **FE guide** | [`docs/fe-integration-guide-care-notes-append-only.md`](../fe-integration-guide-care-notes-append-only.md), rendered from `docs/fe-captures/care-notes-append-only/` (checked in CI). |

## Why
The owner's care-services document, General Notes 2 and 3: care providers cannot modify documentation of care once saved but may keep adding notes; every saved note is time-stamped and dated; auto-save; and documentation must work offline with automatic sync. The caregiver app needs three things from the server for that: a way to say "this is the same entry as the one you already have" (a retry must never duplicate), a way to say "I wrote this at 14:05 on my phone" (the visit window must be judged by when it was written, not when it arrived), and a refusal that is the same everywhere for an edit or delete.

## Inventory: every care documentation write, and what the caregiver could do before

| Kind | Endpoint (caregiver) | Editable / deletable before | Now |
|---|---|---|---|
| Own documentation (typed, private) | `POST /caregiver/bookings/{id}/documentation` | append-only already (no edit/delete route); no idempotency | idempotent, follow-ups, late sync; `PUT`/`PATCH`/`DELETE` on an entry id answer `409 entry_is_final` |
| Typed visit notes (title and content; the Note Taker screen) | `POST /booking/notes/{booking_id}/create`, `GET /booking/notes/{booking_id}` | append-only already (no edit/delete route); no idempotency | idempotent, follow-ups, late sync; `PUT`/`PATCH`/`DELETE /booking/notes/{booking_id}/{note_id}` answer `409 entry_is_final` |
| Care plan visit notes / observations (typed) | `POST /caregiver/care-plans/{id}/observations` | append-only already; no idempotency | same as above |
| Voice notes (recorded, then transcribed) | `POST /caregiver/visits/{id}/voice-notes`, `PUT .../audio`, `PUT /voice-notes/{id}` (save), `DELETE /voice-notes/{id}` | **a saved note could be deleted** inside the 24 h edit window; save was already once-only (`409 already_saved` for different text) | `DELETE` of a saved note: `409 entry_is_final`; discarding an unsaved one is unchanged. Not queued offline: the recording must reach the server |
| Vitals (a reading) | `POST /vitals/`, `PUT /vitals/{id}`, `DELETE /vitals/{id}` | **a caregiver could edit and delete a reading** (patients already could not) | `PUT`/`DELETE` `409 entry_is_final`; create is idempotent; `created_at` is now stored; a correction is a new reading (`corrects_vital_id`), see How |
| Task ticks (`PUT /care-plan-tasks/{id}/completion`) | untick allowed during the visit, audited (`task.untick`) | unchanged: **owner decision needed** (see below) |
| Care-plan edits (goals, tasks, header), medications (add, edit, stop; PR #93 adds change notes) | plan edits with `expected_version` and an event log | unchanged: the plan is a living record with its own history, not an entry of care given. Medication change notes in PR #93 must follow this rule when #93 merges |

## How
| Decision | Why / alternative rejected |
|---|---|
| **One refusal, `409 {"detail": {"code": "entry_is_final", "message": "..."}}`** for edit and delete, on every kind. The routes exist only to give this answer (hidden from the OpenAPI document); they look nothing up, so they reveal nothing about other people's entries. | A bare 405 says nothing to a client developer or an auditor; a looked-up 404/403 leaks existence. The apps have no edit or delete control, so a caregiver never sees it. |
| **Idempotency key: `client_entry_id` in the body, `Idempotency-Key` header as a synonym (body wins).** Stored per author in a partial unique index (`WHERE client_entry_id IS NOT NULL`). A replay returns the stored entry, **200** instead of 201, before any window check. The same id with different content is `409 client_entry_id_reused`. A race between two identical requests is resolved by catching the unique violation and returning the winner. | Replay-before-window means a retry after the window closed still gets its answer. Keys are per author, so one caregiver's key never returns another's entry. Rejected: a global key table (more moving parts, same guarantee). |
| **The server's `created_at` stays authoritative; `client_created_at` is audit.** | The phone's clock can be wrong. Display and ordering use the server time. |
| **Late-sync rule: accept if the phone's `client_created_at` falls inside the note window, judged against the visit's real start and end.** **Tightened 2026-11-30 (see the security-fixes SOP): a closed visit with no recorded start is refused; an implausible device time on an open-window entry is stored as null.** Bounds: no older than `NOTES_OFFLINE_MAX_AGE_HOURS` (72), no more than `NOTES_CLIENT_CLOCK_SKEW_MINUTES` (10) ahead of the server clock, not before `actual_start_time`, visit `in_progress` or `completed` only, caregiver `approved`. The post-visit grace (2 h) still belongs to a nurse for visit notes (any caregiver for own documentation). **Flagged for the owner:** the 72-hour bound is a default I chose; the ask was "a few days". | A bad phone clock must not be able to write into a visit that is long over, and a caregiver with no signal for a weekend should still be able to sync Friday's note. Rejected: judging by arrival time (it would reject exactly the notes offline mode exists for) and accepting any age (a clock set back would open every visit). |
| **Visit notes: access can lapse before the sync.** `_plan_access` is keyed by plan and needs a live visit or the nurse's grace. When it fails and the request carries `client_created_at`, `resolve_late_access_for_plan` looks for the caller's own completed visit for that client that contains the device time. A replay is answered before any access check. | Without this a note written at 15:00 and synced at 20:00 would 404 for lack of a live visit. |
| **Follow-ups: `addendum_to_id`, a self-reference.** Documentation: your own entry on the same visit. Visit notes: any note on the same plan. Anything else is `422 addendum_target_invalid`. Voice notes and vitals have no follow-up link (a new voice note or a new reading is the continuation). | A note is never rewritten; the thread is the history. |
| **Vitals: `created_at` added (backfilled from `recorded_at`) and `recorded_by_user_id` must be the caller when `client_entry_id` is sent.** | `recorded_at` is the client's clinical time and can be backdated; the record needs the server's time. Without the identity check, a caregiver could name another user as recorder and use that user's key space. |

## Review round 2 (lead, CI on 09a6827): what changed and why
| Finding | Change |
|---|---|
| **Authorization must win over "final".** The 409 ran before the access check on the vitals routes (`test_revoking_ends_the_caregivers_access...` got 409, not 403). | Every guarded route now authorizes first, with the route's own refusal, and only then answers `409 entry_is_final`: vitals (patient 403, unknown reading 404, no access 403), own documentation (404 unless the caller owns the visit and may still read it), care plan notes (the plan access check, 404), typed notes (assigned caregiver within the read window, else 404), voice notes (the access check already ran first). Tests: `test_care_notes_append_only.py` "authorization always wins" and `test_voice_notes_api.py::test_08_authorization_wins...`. |
| **Vitals: editing is gone, correcting is not.** `test_update_re_rates_the_edited_reading` expected an in-place edit. | A reading is corrected by a **new reading** with `corrects_vital_id`. It is rated on its own (re-rating behaviour kept: the correction can be High and can raise its own care alert); the earlier reading stays unchanged with `superseded: true` in the list and no longer counts as the latest in the caregiver's client profile. Only the latest reading can be corrected, **and only by the person who recorded it** (see `2026-11-30-care-notes-security-fixes.md`: anyone else's attempt is saved as an independent reading, `correction_not_applied: true`): an unknown reading, another patient's, or one already corrected is `422 correction_target_invalid`; a retry of a correction (same `client_entry_id`) is still answered 200. Migration 0039 gains `patient_vitals.corrects_vital_id`. Test rewritten as `test_a_correction_is_a_new_reading...`. |
| **Voice notes: the caregiver cannot delete a saved note; privacy deletes are unaffected.** `test_33_the_kill_switch...` deleted a saved note. | `DELETE /voice-notes/{id}` by the caregiver is refused only for a **saved** note. Discarding an unsaved note works as before, kill switch on or off. Patient/admin erasure and the retention purge never used this route (they delete rows in the erasure and retention jobs), so they still delete. The test now asserts: reads and discards work under the kill switch, a saved note stays (409). |
| `.env.example` missing the two new settings. | `NOTES_OFFLINE_MAX_AGE_HOURS=72` and `NOTES_CLIENT_CLOCK_SKEW_MINUTES=10` added to `.env.example` and `deploy/env.example`. |
| Medication notes (#93). | Not guarded by this slice: medication add/edit/stop are plan edits that #93 already keeps as before/after revisions (`care_plan_medication_revisions`), so history is append-only there. They are not entries of care given; unchanged. |

## What's involved
| Path | Change |
|---|---|
| `app/alembic/versions/0039_care_notes_append_only.py` | `client_entry_id`, `client_created_at`, `addendum_to_id` on `visit_documentation`, `care_plan_observations` and `booking_notes`; `client_entry_id`, `client_created_at`, `created_at` on `patient_vitals`; three partial unique indexes |
| `app/services/offline_entries.py` (new) | the shared rules: `entry_is_final`, id resolution, `late_entry_allowed` |
| `app/services/visit_documentation.py`, `app/api/v1/endpoints/visit_documentation.py`, `app/schemas/visit_documentation.py` | idempotent create with follow-up and late sync; the 409 stub route |
| `app/api/v1/endpoints/booking.py` (`create_booking_note`, the 409 stub), `app/services/booking.py`, `app/schemas/booking.py`, `app/db/models/booking.py` | same for typed visit notes |
| `app/services/care_plan_observations.py`, `app/services/care_plan_access.py` (`resolve_late_access_for_plan`), `app/api/v1/endpoints/caregiver_care_plans.py`, `app/schemas/care_plan.py` | same for visit notes |
| `app/api/v1/endpoints/vitals.py`, `app/schemas/patient_vital.py`, `app/services/vital_flags.py`, `app/db/models/patient_vital.py` | idempotent create; `PUT`/`DELETE` refused; response gains `created_at`, `client_created_at` |
| `app/services/voice_notes/service.py`, `constants.py`, `app/api/v1/endpoints/caregiver_voice_notes.py` | delete of a saved note refused |
| `app/core/config.py` | `NOTES_OFFLINE_MAX_AGE_HOURS` (72), `NOTES_CLIENT_CLOCK_SKEW_MINUTES` (10) |
| `.github/workflows/ci.yml` | the new FE guide is checked against its captures |

## Verification
* `app/tests/test_care_notes_append_only.py` (41 tests): per endpoint, edit/delete refused, follow-up allowed and validated, replay returns the same entry, same id with other content refused, per-caregiver key scope, replay after the window closed, late accepted inside the window, refused after it, over 72 h, a future clock, before the visit started, suspended, cancelled. `app/tests/test_care_notes_migration.py`: upgrade and downgrade round trip on a scratch database.
* Existing tests changed because the behaviour they pinned is gone: caregiver vitals edit/delete (`test_vitals_patient_read_only.py`, `test_vitals_validation.py`), voice-note delete of a saved note (`test_voice_notes_api.py`), response key sets (`test_care_plan_observations.py`, `test_care_templates_docs_space.py`).
* Live captures against the running app and Postgres: `docs/fe-captures/care-notes-append-only/` (27 files).

## Operate / roll back
* New settings are optional (`NOTES_OFFLINE_MAX_AGE_HOURS`, `NOTES_CLIENT_CLOCK_SKEW_MINUTES`).
* Roll back: downgrade `0039` (drops the new columns and indexes; notes stay, idempotency keys and follow-up links are lost). Redeploying the old code without downgrading is safe: the columns are nullable and unused.
* **Merge note for the lead:** `develop`'s tests `test_care_alerts_vitals.py::test_editing_a_reading_into_range...`, `test_capture_vitals_flags.py` (capture 014) and similar edit a vital; with append-only they cannot. The session fixing develop's red care-alert tests should drop or rewrite those edit cases rather than make them pass by writing as a caregiver.

## Follow-ups
* **Owner decision: task ticks.** A caregiver can still untick a care-plan task during the visit (audited as `task.untick`). A tick is "care given"; unticking changes it. Default kept (the checklist is a live control and the audit trail records both); say if unticking should be refused too.
* **Owner decision: the 72-hour offline bound** and the idea of flagging a late-synced entry for the admin console ("written 14:05, synced 20:00"); `client_created_at` is stored, the console does not show it yet.
* Medication change notes (PR #93) and the care-plan goal/task edits need the same treatment when that PR merges.
* Voice notes offline (queue the recording, transcribe on sync) is not built.
* Admin console: show `client_created_at` next to `created_at` in Clinical > Caregiver documentation.
