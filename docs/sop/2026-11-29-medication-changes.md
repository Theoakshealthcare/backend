# SOP: medication changes: caregivers add and edit, a before/after history, the admin record, an optional AI check

| | |
|---|---|
| **What shipped** | (1) Any caregiver with a live visit for a client may add and edit that client's medicines; a caregiver who is not a nurse must state they liaised with the Clinical/Nursing Supervisor (`supervisor_confirmed: true`); only a nurse may stop one. (2) Every medication write (caregiver or admin) is kept as a sealed before/after revision. (3) The notice gains the clinician's closing sentence. (4) `GET /admin/care-plans/{id}/medication-record`: the notice, the change history and the latest AI check, behind `careplans.read`. (5) A pluggable AI check for drug-drug interactions and dose inconsistencies, **off by default** (`MEDICATION_AI_CHECK_ENABLED`). Backend PR from `feature/medication-changes` into `develop`, migration `0036_medication_history`. Apps half: [monorepo SOP](https://github.com/Theoakshealthcare/caregiver) `docs/sop/2026-11-29-medication-changes-apps.md` (branch `feature/medication-changes-app`). FE guide: [fe-integration-guide-medication-changes.md](../fe-integration-guide-medication-changes.md). |
| **Why** | The clinical lead's answers to the Clinician Review Pack, section 2 (7 Nov pack): "let's allow the caregivers to be able to edit and add medications as well based on prescriber's instructions. The caregiver must liaise with the Clinical/Nursing Supervisor"; "Let the admin console reflect this as well"; the closing line approved "including as annotated" with "They can call their family doctor or their designated doctor"; and "let AI handle that. AI scans the medications in the background and flags any drug-drug adverse reactions" plus "AI can do background checks as well and flag any inconsistencies". |

## What was already there (no new model for the medicine itself)

`care_plan_medications` (migration `0018`), the nurse routes, the admin routes with an `admin_audit_log` row per write (`0019`), the notice constant `MEDICATION_NOTICE` and the `careplans.read/write/templates` permissions. Medicines are written only by a caregiver with a live booking for the client or by an admin; a patient has no route to write one. This work widened the caregiver gate and added what was missing: history, the admin read, the AI check.

## Decisions

| Decision | Why / rejected alternative |
|---|---|
| **Add and edit: any caregiver with live access** (`accepted`, `en_route` or `in_progress` booking for that client, the same rule as reading the plan). **Stop: nurse only.** | The pack says caregivers may "edit and add"; it says nothing about stopping. Stopping ends a prescription and is the riskier act, so it stays with the nurse (and the admin API). Widening later is one line. |
| **"Liaise with the Clinical/Nursing Supervisor" is a recorded statement**, not an approval: a non-nurse caregiver must send `supervisor_confirmed: true` or gets `422 supervisor_liaison_required`; it is stored on the revision and shown in the console. | No supervisor account or approval flow exists. A hold-for-approval step would block a caregiver in the middle of a visit and needs a supervisor to be reachable: that is a product decision. **Ambiguity (see below).** |
| **History = a new table of sealed snapshots** (`care_plan_medication_revisions`: actor, supervisor flag, changed field names, `before_encrypted`, `after_encrypted`). | The existing `care_plan_events` carries ids and field names only (the audit log is readable by Finance, so no health text may enter it): it cannot hold a before/after. Snapshots are Fernet-sealed like the medicine itself. Append-only. Rejected: plaintext diffs in the event (leaks health text to `audit.read`). |
| **No-op edits write no revision**; a stop writes one; existing medicines get no back-filled revision. | The history starts at this migration. |
| **AI check runs after the save commits, in a background task**, via a provider class chosen by `MEDICATION_AI_CHECK_PROVIDER` (`gemini` today). Findings are cleaned (kinds, length, count), stored sealed, and shown only in the admin console under the label "For clinician review". | A save can never wait on or fail because of an outside service. Model text is untrusted: it is only ever displayed, never parsed into an action. Rejected: showing findings to the caregiver or family in v1 (a lay reader may treat advisory text as an instruction, which the notice exists to prevent). |
| **What leaves the server when the AI check is on:** for each active medicine, name, strength, dose amount, dose unit, route and frequency. **Never** the client's name or date of birth, diagnosis, the reason, the prescriber, the note, or any id. | Data minimisation. Still health-related data going to an outside service: the owner's decision (below). |
| **A late answer is dropped:** after the AI call returns, the plan row is locked again and nothing is stored if the plan was archived or erased meanwhile, or its version moved on (the newer write queued its own check). Found by the automated security review; otherwise a check finishing after an erasure would store findings the erasure had just wiped. | A check is advisory, so dropping it is cheap; storing it would undo erasure. |
| **Off by default; when off nothing is queued, called or written.** `schedule()` returns before queuing a task; a test proves the provider is not called. | Matches `FALLGUARD_AI_ADVICE_ENABLED`. |
| **Permission: `careplans.read`** for the admin record (the Clinical Reviewer and Super Admin hold it). | "Closest one, add none." Opening the record is audited (`care_plan.medication_record_view`, field names only). |
| **Notice wording:** "...Follow the prescriber's instructions. For a question about a medicine, call the family doctor or the designated doctor." | The pack approves the closing line "as annotated" and says "They can call their family doctor or their designated doctor". The exact sentence is mine: **confirm it with the clinical lead.** |

## What's involved

| Area | Where |
|---|---|
| Model and migration | `app/db/models/care_plan.py` (`CarePlanMedicationRevision`, `CarePlanMedicationCheck`); `app/alembic/versions/0036_medication_history.py` (down_revision `0035_care_alerts`) |
| Writes, revision, liaison rule | `app/services/care_plan_medications.py` (`_liaison`, `_snapshot`, `_revise`, `SupervisorLiaisonRequired`) |
| Capabilities | `app/services/care_plans.py` (`can_edit_medications` no longer needs the nurse skill; new `can_stop_medications`, `medication_supervisor_required`); `app/schemas/care_plan.py` (`supervisor_confirmed` on create and patch, notice text) |
| Caregiver routes | `app/api/v1/endpoints/caregiver_care_plans.py` (add and edit no longer call `_nurse`; stop does) |
| Admin read | `app/api/v1/endpoints/admin_care_plans.py` (`GET .../medication-record`), `app/services/care_plan_admin.py` (`medication_record`), `app/schemas/admin_care_plan.py` |
| AI check | `app/services/medication_ai_check.py`, `GeminiService.check_medications` in `app/services/gemini.py` (raises on failure so "no findings" and "could not check" never look the same), settings in `app/core/config.py`, both `env.example` files |
| Key rotation | `scripts/reencrypt_health_data.py` lists the three new sealed columns (`care_plan_medication_revisions.before_encrypted` and `after_encrypted`, `care_plan_medication_checks.findings_encrypted`); `test_key_rotation_reaches_the_medication_history_and_check_columns` proves a rotation reaches them. |
| Erasure | `wipe_plans_for_subject` nulls the revision snapshots and the check findings; the rows stay |
| Tests | `test_medication_changes.py` (new, 18), `test_care_plan_medications.py` and `test_care_templates_docs_space.py` (updated to the new rules), `test_admin_rbac.py` (route matrix), `test_capture_medication_changes.py` (captures) |

## Verification

Ran locally, foreground, on a scratch Postgres (no full suite, no shard): `test_medication_changes`, `test_care_plan_medications`, `test_care_templates_docs_space`, `test_care_plans_b3_access`, `test_care_plans_b3_security`, `test_admin_rbac`, `test_admin_care_plans`, `test_admin_care_plans_audit`, `test_migrations`: all passed (one expected matrix failure in `test_admin_rbac` fixed by adding the new route). `ruff check --select E9,F63,F7,F82 .` clean. Live captures (real app, real Postgres, the test harness) in `docs/fe-captures/medication-changes/`. CI is the authority for the rest.

**Not verified:** a real Gemini call (the AI findings in capture 021 come from a stand-in provider, labelled); the background task firing under a real server (the tests run it through the TestClient); migration upgrade/downgrade on a populated database (the test harness upgrades to head from empty); the apps against the running backend.

## Operate / roll back

- Defaults need no action; the AI check stays off. To switch on (owner decision first): `MEDICATION_AI_CHECK_ENABLED=true` and a working `GEMINI_API_KEY`. Switching it off again stops all calls at once; stored findings stop being shown (the admin read hides them while it is off) but remain in the table.
- Migration `0036` adds two tables. Downgrade drops both and the history in them; the medicines are untouched. If a newer migration lands first, re-point `down_revision` (a test asserts one head, not a revision name).
- To restore nurse-only medicine writes: re-add `_nurse(db, caregiver)` in the add and edit routes and `is_care_plan_author` in `can_edit_medications`.

## Ambiguities in the PDF, not guessed

1. **"The caregiver must liaise with the Clinical/Nursing Supervisor"**: does it mean a recorded statement, a notification to the supervisor, or an approval before the change takes effect? Built as a recorded statement (above). Ask the clinical lead.
2. **Stopping**: "Nurses can add, edit and stop medicines. Other caregivers can only read them (let's allow the caregivers to be able to edit and add...)": the annotation names edit and add only. Stop stays nurse-only.
3. **The notice's first sentence says "Oakly does not check doses or interactions"**, and the same page asks for an AI check. If the AI check is switched on, that sentence is no longer strictly true. The pack says the notice stays; legal and clinical review should decide the wording before the setting is turned on.
4. **"AI can do background checks as well and flag any inconsistencies"**: flagged to whom? Built as advisory text for a clinician in the admin console only, never shown to the caregiver or family.
5. **The exact closing sentence** (who to call) is mine, from "They can call their family doctor or their designated doctor".
6. "Medication dosing space... integrates in the design": the pack points at the Figma design; the add form already has dose, route and times. No new dose fields were added.

## Follow-ups

- Owner decision: switch the AI check on? (privacy: medicine names, strengths, doses, routes and frequencies go to Google's Gemini API); plus legal wording of the notice if so.
- A real supervisor approval step, if "liaise" must be enforced.
- Stop-a-medicine for caregivers, if the clinical lead wants it.
- Admin console screens to add or edit a medicine (routes exist; the console only reads).
- Revisions are not back-filled for medicines recorded before this change.
