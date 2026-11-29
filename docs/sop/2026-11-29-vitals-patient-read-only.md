# SOP: vitals are read-only for the patient; only a caregiver records them

| | |
|---|---|
| **What shipped** | `POST /vitals/`, `PUT /vitals/{id}` and `DELETE /vitals/{id}` answer **403** `Vitals are recorded by your caregiver during a visit.` for a patient. Reads (list, CSV, AI notes) stay open to the patient for their own record. Branch `feature/patient-vitals-readonly`, **no migration**. Monorepo side: patient app Vitals tab made read-only (same day). |
| **Why** | Real patient-app users (phone test, Android) said patients should not type vital signs: the readings come from the caregiver's assessment and the patient only sees them. Hiding the "+" in the app is not enough: any old build, or any API client, could still save a patient-typed reading beside the clinical ones. |
| **Verification** | `test_vitals_patient_read_only.py` (new, 11 cases incl. parametrised), plus the existing vitals suites updated and green: `test_vitals_access`, `test_vitals_grants`, `test_vitals_flags_api`, `test_vitals_validation` (96 tests in the five files, foreground, local Docker Postgres). Live capture: `app/tests/test_capture_vitals_readonly.py` wrote `docs/fe-captures/patient-vitals-readonly/` (6 calls). Ruff `E9,F63,F7,F82` clean. Full suite left to CI. |

## How

- `app/api/v1/endpoints/vitals.py`: a small `refuse_patient_write(current_user)` runs first in `create_vital`, `update_vital` and `delete_vital`. It keys on `user_type == "patient"`, before any lookup, so a patient learns nothing about other people's readings (a patient editing a reading that does not exist also gets 403, not 404).
- `can_access_vitals` is **unchanged**: it still serves the read routes (patient for their own id, caregiver via `caregiver_can_access_vitals`).
- **Who can still write:** a caregiver with a visit **in progress** with that patient, or one the patient granted access to (`/vitals/access/grant`). Admins were never allowed and still are not.

## How the caregiver app records (checked first, so it is not broken)

`apps/caregiver/src/services/vitals.service.ts` calls `POST /api/v1/vitals/` signed in as the **caregiver user** (`recorded_by_user_id` = the caregiver's user id), which `caregiver_can_access_vitals` allows during an in-progress visit or with a grant. That path is untouched and is pinned by `test_caregiver_reads_and_writes_vitals_during_an_in_progress_visit` and the new `test_a_caregiver_on_a_visit_still_creates_edits_and_deletes`. No other code in the backend creates vitals (no FallGuard, onboarding or profile path writes `PatientVital`).

## Alternatives rejected

- Hide the button only: leaves the server open (see Why).
- A new 405/404: 403 matches the existing access answer and the apps already handle it; the distinct sentence lets an app tell "patients cannot write" from "not your patient".
- Remove the patient's "Who can see my vitals" grant: the grant is how a patient lets a caregiver outside a visit see and record; unrelated to patient typing.

## Files

| Path | Change |
|---|---|
| `app/api/v1/endpoints/vitals.py` | `PATIENT_CANNOT_WRITE`, `refuse_patient_write`, called by the three write routes |
| `app/tests/vitals_helpers.py` (new) | `visiting_caregiver(patient)` / `caregiver_headers(patient)`: tests that need a reading now write it as a caregiver on a visit |
| `app/tests/test_vitals_patient_read_only.py` (new) | the rule |
| `app/tests/test_vitals_flags_api.py`, `test_vitals_validation.py` | wrote readings as the patient; now as the visiting caregiver |
| `app/tests/test_capture_vitals_readonly.py` (new), `docs/fe-captures/patient-vitals-readonly/` | live captures |
| `docs/fe-integration-guide-patient-vitals-readonly.md` (new) | FE guide; a "superseded in part" note added to `...patient-profile-vitals.md` and `...vitals-flags.md` |

## Operate / roll back

No migration, no config. Roll back by reverting the PR: patients can write again. Existing patient-typed readings stay in the database and still list (they are indistinguishable from caregiver ones except `recorded_by_user_id` = the patient's user id).

## Follow-ups

- `test_capture_vitals_flags.py` and `test_capture_profile_vitals.py` (skipped capture runs) still post readings **as the patient**; re-running them would now get 403. Re-point them at a caregiver before the next capture run.
- Patient-typed rows already in production: decide whether to keep them (kept for now) or mark them.
- The family/alerts work (care alerts, out-of-range vitals) reads caregiver-recorded readings; nothing to change.
