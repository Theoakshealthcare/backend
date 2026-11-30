# Care notes security fixes: who may supersede a reading, and the phone's clock

| | |
|---|---|
| **What shipped** | Two defects from the automated security review of #99, fixed: (1) any caregiver with access to a patient could supersede (hide) another person's vital reading; (2) a wrong or malicious phone clock could be stored as a claim and, with a closed visit, used to write into it. Branch `fix/care-notes-security`, PR against `develop` (number in the PR list). Migration `0042_vital_superseded_once` (a unique partial index; one head, after 0041). |
| **Opus review round 1 (2026-11-30)** | Added: `recorded_at` is clamped like the device time (`offline_entries.clamp_recorded_at`: kept only if not ahead beyond the skew and not older than 72 h, then capped at the server's now; else the server's now), "latest" orders by `LEAST(recorded_at, created_at)` (also protects a row stored earlier with a future date), and a reading is superseded at most once, enforced by the unique partial index `uq_patient_vitals_corrects` (migration `0042`); the loser of a race gets the same `422 correction_target_invalid` as the check. (The residual stated in round 1, that a backdated reading skips the alert, is closed in round 2.) |
| **Opus review round 2 (2026-11-30)** | (1) Care-alert freshness is judged on the reading's **arrival** (`created_at`), never the phone's `recorded_at`: a critical reading with `recorded_at` 7 h in the past now raises its alert (`test_a_backdated_critical_reading_still_raises_its_alert`); a stored reading that arrived more than `CARE_ALERT_VITAL_MAX_AGE_MINUTES` ago is still too old to alert late (`test_a_reading_that_arrived_long_ago_is_too_old_to_alert_now`). A legitimately synced offline entry is judged on arrival too: the family has not been told yet. The old test that expected a 7 h backfill to raise nothing was inverted on purpose. (2) Migration `0042` first deduplicates: per reading, the earliest correction keeps `corrects_vital_id`, later ones are set to NULL (they become independent readings; no row is deleted), then the unique index; tested with a pre-existing duplicate, up and down. (3) A repeated or racing second correction is exactly `422` with `code: correction_target_invalid` (not 409); real capture `036-vital-correction-again-refused.json`. (4) The CSV export has a `superseded` column (`true`/`false`) and the AI insights input leaves superseded readings out (`test_the_csv_marks_superseded_readings`, `test_the_insights_input_leaves_out_superseded_readings`). |
| **Date** | 2026-11-30 |
| **Builds on** | `2026-11-30-care-notes-append-only-offline.md` (#99). That SOP's vitals and late-sync rows now point here. |

## Why

**Defect 1 (real, confirmed).** `create_vital` accepted `corrects_vital_id` whenever the caller could see the patient and the target belonged to that patient. It never asked who recorded the target. A superseded reading leaves "latest" and the flags, so a colleague could bury a nurse's critical reading by "correcting" it with a normal one. A second gap in the same function: `recorded_by_user_id` was only checked against the caller when `client_entry_id` was sent, so a reading could be attributed to someone else.

**Defect 2.** The late-sync rule already had the future, age and before-start bounds, but (a) a closed visit with no recorded `actual_start_time` skipped the before-start check, and (b) an entry sent while the window was open stored whatever `client_created_at` the phone sent, even one in the year 2031, as if it were a fact.

## The rules now

| Rule | Behaviour |
|---|---|
| **Only the recorder supersedes** | `corrects_vital_id` is honoured only when the target's `recorded_by_user_id` is the caller. Anyone else (colleague, nurse, supervisor) gets `200` with the reading saved as an independent one: `corrects_vital_id: null`, `correction_not_applied: true`. The target is untouched, stays "latest" and keeps its flag. The new reading is rated and can alert on its own. Nothing is refused, so a real reading is never lost. |
| **Same error, nothing revealed** | Unknown target, another patient's target and an already-corrected target (for the recorder) are all `422 correction_target_invalid`. A caller without access to the patient gets `403 Access denied` before the target is looked up; a patient gets `403` before anything. |
| **Idempotent replays** | A replay of a downgraded correction returns the same stored reading, still with `correction_not_applied: true`, never `client_entry_id_reused`. A replay of a legitimate correction still answers `200` after its target became superseded (by it). |
| **Audit** | The superseding row is the audit record: `recorded_by_user_id` (who), `created_at` (when, the server clock), `corrects_vital_id` (whom). The superseded reading stays unchanged and listed with `superseded: true`. A refused attempt writes a `warning` log with the two ids (no values). |
| **Recorder is the caller** | `recorded_by_user_id` must equal the caller's user id on every create (403 otherwise). |
| **Admin path** | **Not built.** No admin console route writes vitals today; an admin correcting a reading would be a separate, permissioned, audited route (`admin_audit_log`). Until then only the recorder can supersede. |
| **Addenda never hide** | Own documentation and typed visit notes accept an addendum only to the **caller's own** entry on the same visit (`422 addendum_target_invalid` otherwise, one answer for ghost and foreign). Visit notes (care plan observations) accept a link to a colleague's note on the same plan, which is allowed because an addendum is only a pointer: no list or query filters on `addendum_to_id`, the original stays listed, unchanged, with its own author. |
| **The phone's time** | One function, `offline_entries.plausible_client_time`, believes a `client_created_at` only if it is at most `NOTES_CLIENT_CLOCK_SKEW_MINUTES` (10) ahead of the server, no older than `NOTES_OFFLINE_MAX_AGE_HOURS` (72) and not before the visit's `actual_start_time`. **Late sync** (closed window): implausible is a refusal (`visit_not_active`), and a visit with no recorded start is refused (the claim cannot be checked). **Open window**: never refused over a clock; the entry is saved, `created_at` (server) is its time and an implausible device time is stored and returned as `null`. Vitals use the future and age bounds (no visit window). **Recurring bookings (#100):** the booking's own `actual_start_time` describes only the current day. While that day is in progress it is the lower bound; for a late sync between days it is skipped and `visit_days.written_during_a_day` judges the entry against the day rows (it refuses a time before that day's start). The future and age bounds always apply. |

**Alternatives rejected.** Refusing a non-recorder's correction with an error: a nurse's genuine new reading would be lost, which is worse than an unlinked one. Refusing an open-window entry for a bad clock: a clinical note must not be lost over a clock. Adding a `client_sent_at` offset correction: it only fixes honest skew and a malicious phone lies in both fields; left as a follow-up. A migration for a non-superseding "see also" link: not needed for the fix.

**Not changed, flagged for review.** Medication edits (`PATCH /care-plan-medications/{id}`) let any caregiver with a live visit edit the live row in place. That is the clinician pack's decision (section 2) and every change is kept as a before/after revision with actor and time, so nothing is lost, but it is not append-only. It is outside this fix.

## What's involved

| File | Change |
|---|---|
| `app/api/v1/endpoints/vitals.py` | `_correction_target` (ownership rule), recorder check on every create, `_created` (adds `correction_not_applied`), `plausible_client_time` on create |
| `app/schemas/patient_vital.py` | `PatientVitalResponse.correction_not_applied` (default false, additive) |
| `app/services/offline_entries.py` | `plausible_client_time`; `late_entry_allowed` uses it with `require_start=True` |
| `app/services/visit_documentation.py`, `app/services/care_plan_observations.py`, `app/api/v1/endpoints/booking.py` | store `plausible_client_time(...)` instead of the raw device time |
| `app/tests/test_care_notes_security.py` | 20 tests |
| `app/tests/test_capture_care_notes_append_only.py`, `docs/fe-captures/care-notes-append-only/` | captures 013, 038, 039; the whole set regenerated (every vital response gained `correction_not_applied`) |
| `docs/fe-integration-guide-care-notes-append-only.md` | rule 5, section 5.1, verification table |

## Verification

* `app/tests/test_care_notes_security.py`: colleague cannot supersede (also a correction and an already-superseded original), downgrade replays cleanly, recorder still corrects and the row records who and when, bad target is one 422 for everyone who may write, no-access caller learns nothing (403 for real and ghost), patient cannot write or correct, forged recorder 403, addenda hide and replace nothing (visit notes, own documentation, typed notes), cross-plan and ghost addendum targets are one 422, skewed clocks (+3 min kept, +2 h and +30 d dropped, behind the visit start dropped, 5 days behind dropped), closed visit with no start refused, entry just inside every bound accepted, age cap follows the setting.
* Existing files re-run: `test_care_notes_append_only`, `test_vitals_patient_read_only`, `test_vitals_validation`, `test_vitals_flags_api`, `test_care_alerts_vitals`, `test_caregiver_client_profile`, `test_vitals_access`, `test_vitals_grants`: all pass. The full suite is left to CI.
* Captures from the running app (test harness, real Postgres): 013, 038, 039.

## Operate / roll back

Migration `0042` (drop the index to roll back; downgrade does it). No new setting (`NOTES_OFFLINE_MAX_AGE_HOURS`, `NOTES_CLIENT_CLOCK_SKEW_MINUTES` unchanged). Revert the PR to roll back. Clients that ignore `correction_not_applied` keep working (it is additive); they just do not tell the caregiver their reading did not replace the other.

## Follow-ups

* App: show the "saved as a new reading" message when `correction_not_applied` is true (the caregiver app does not read it yet).
* Admin console: an audited admin-only supersede route, and show `client_created_at` next to `created_at`.
* Optional: send `client_sent_at` and correct honest clock skew by the observed offset.
* Review the medication in-place edit rule with the owner.

* Ledger note (2026-11-30): backend #101 and app #87 merged with develop/main after recurring visits (#100) landed; the clock rule is day-aware for recurring bookings (test `test_a_recurring_booking_note_is_judged_by_its_day_row_not_the_current_days_start`); no migration (head stays 0041).
* **Not built, by decision (review round 1):** (4) an audited admin path to supersede a vital: `can_access_vitals` returns False for admins, so an admin cannot supersede today (it fails closed). (5) Colleagues can still add follow-ups to another person's care-plan observation; that stays allowed. The app must show the **author** on every follow-up so it never reads as an amendment by the original author (app follow-up, see the app SOP).
