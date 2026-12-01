# SOP: FallGuard consent (S4, SR-10) and gate-reason sentences

| | |
|---|---|
| **What shipped** | (A) One DRAFT sentence per gate-reason code, served by `GET /fallguard/config`. (B) Consent for FallGuard: three types (`SERVICE`, `SHARING`, `RESEARCH_TRAINING`), `GET` and `POST /fallguard/consents`, the append-only `fg_consent` table (migration `0037`), and enforcement at the API layer: `POST /fallguard/submit` is refused without an active SERVICE consent. Branch `feature/fallguard-consent`, PR: see the branch. The patient-app side is the monorepo branch `feature/fallguard-consent-app`, stacked on PR #80. |
| **Why** | The owner signed FallGuard v2.0 off on 2026-11-29 and asked for a reasonable DRAFT of the two things the PDF leaves to legal and clinical: the consent step (S4) and the gate-reason sentences. FallGuard collects health answers, so SR-10 (consent enforced at the API layer, not only in the interface) must hold before real patients use it. |
| **DRAFT status** | **Legal approves the final consent text (E4); the clinical lead approves the gate sentences.** Both live as versioned data and are flagged: `gate_reasons.status = PENDING_CLINICIAN_REVIEW` in `content_v2_0.json`, `status = DRAFT_PENDING_LEGAL_APPROVAL` and `text_version = consent-v0.1-draft` in `consent_text.json`. Replacing either is a data change, not a code change (a new `text_version` asks everyone again). The wording is the owner's brief used verbatim; nothing legal was invented beyond it. |
| **Verification** | `app/tests/test_fallguard_consent.py` (33 tests with the migration test file: refusal and success of submit, withdrawal, new text version, proxy line, decline, append-only in ORM and database, log content, gate sentences cover every code the scoring library can return) and `test_fallguard_consent_migration.py`; `test_fallguard_submit.py` still passes with consent granted in its fixture. Live captures (real HTTP, throwaway Postgres): `docs/fe-captures/patient-fallguard/`, guide section 2.5. Not live: see the FE guide's verification table. |

## Decisions

| Decision | Why / alternative rejected |
|---|---|
| **`fg_consent` did not exist** (0033 holds the result columns only), so migration `0037_fallguard_consent` creates it on `0036_medication_history` (chain 0035 care alerts -> 0036 medications -> 0037; re-pointed on 2026-11-30 after both merged). If another migration merges first, re-point `down_revision` at the then-latest head. The migration test asserts `down_revision` and `len(get_heads()) == 1`, never "is the head". | The task's rule. |
| The table follows the PDF (`consent_type`, `granted`, `text_version`, `given_by_role`, `recorded_at`) with `patient_id` for `subject_id` (every FallGuard table keys on `patients.id`) plus `proxy_attested`, `recorded_by_user_id` and `retention_years`. | `retention_years` records exactly what the person agreed to even if the setting changes later. |
| **Append-only**: a withdrawal is a new row; the ORM and a trigger refuse UPDATE and DELETE. The table is the audit trail of consent changes. | PDF section 14 (audit every consent change); same pattern as `consents`. Rejected: `admin_audit_log` (its `admin_user_id` is NOT NULL, the actor here is the patient). |
| The current answer is the latest row, and counts only at the **current `text_version`**. States: `GRANTED`, `OUTDATED`, `WITHDRAWN`, `DECLINED`, `NOT_ANSWERED`. | "Changing the text version re-asks." |
| **Enforcement is inside `FallGuardService.submit_assessment`**, before validation, rate limit or scoring: 403 `fallguard_consent_required` with `fields.consent_type`, `fields.reason` (`missing`, `withdrawn`, `outdated`) and `fields.text_version`. `/config`, `/questions` and `GET /history` stay open (no personal data; a person may always read their own data). | SR-10 and the task. Putting it in the service means no route can skip it. |
| **SHARING**: `FallGuardConsentService.require(patient_id, "SHARING")` is the guard every share or alert to a carer, nurse or family member must call. **No such route exists yet** ('Alert my carer' and the red-flag event queue are queued follow-ups), so nothing calls it today; it is unit tested. | Building 'Alert my carer' here would also need a notification path (care alerts, PR #88). |
| **RESEARCH_TRAINING** is a flag only: `research_training_eligible()` is for the future export job. Nothing else reads it; declining changes nothing (tested: identical result with and without). | PDF section 14, the task. |
| `POST /consents` takes `decisions` (one or several, recorded together or not at all), `text_version`, `given_by_role` (`CLIENT`, `FAMILY`, `CARER`, `NURSE`) and `proxy_attested` (required unless `CLIENT`). A grant must name the current version (409 `fallguard_consent_text_outdated`); a withdrawal needs no version and is never refused. Repeating the standing answer adds no row; declining something never answered is recorded (`DECLINED`). | Atomic S4 save; withdrawal at any time. |
| **Roles**: only the signed-in patient (their own consents). `given_by_role` records who was answering on the patient's device. A nurse, carer or family account recording on behalf of a patient from their own app is **not built** (no such account types or submit route exist in the v1 apps). | PDF lists CLIENT, FAMILY (proxy), NURSE; today every FallGuard route is patient-only. |
| **Retention years** come from the new setting `FALLGUARD_ASSESSMENT_RETENTION_YEARS` (the PDF's `retention.assessment_years`), default **7, a PLACEHOLDER** pending legal. **The setting did not exist** (only the PDF names it), so it was added with the other settings and both env examples; the text file holds `{retention_years}`, never a number (tested). Changing the number changes what the text says, so change it together with a new `text_version`. | Brief: "never hard-coded". |
| Gate sentences are in `content_v2_0.json` under `gate_reasons` and in `GET /config` as `gate_reasons` (code to sentence), `gate_reasons_status`. A test checks the map covers every `GATE_*` code the scoring library can emit. The app keeps its own copy as a fallback only. | PDF: copy comes from the content service; a code with no sentence shows nothing, never the raw code. |
| Logs: one INFO line per recorded decision with the type and the boolean only (no ids, no names, no answers); tested. | SR-11. |

## What's involved

- `app/db/models/fallguard.py` (`FallGuardConsent`), `app/alembic/versions/0037_fallguard_consent.py`.
- `app/services/fallguard_consent.py` (new), `app/services/fallguard.py` (the check at the top of `submit_assessment`), `app/services/fallguard_questionnaire.py` (loads the consent text, adds the gate sentences to the config).
- `app/services/fallguard_data/consent_text.json` (new, DRAFT), `fallguard_data/content_v2_0.json` (`gate_reasons`).
- `app/api/v1/endpoints/fallguard.py` (`GET` and `POST /consents`), `app/schemas/fallguard.py`, `app/core/config.py`, `.env.example`, `deploy/env.example`.
- Tests: `test_fallguard_consent.py`, `test_fallguard_consent_migration.py` (new), `test_fallguard_submit.py` and `tests/factories.py` (`grant_fallguard_consent`).
- `scripts/capture_patient_fallguard.py`, `docs/fe-captures/patient-fallguard/` (regenerated, numbering shifted), `docs/fe-integration-guide-patient-fallguard.md`.

## Operate / roll back

- Deploy: run `0037` (creates one table, a function and a trigger; nothing is seeded). **Existing patients have no consent row, so after the deploy every patient is asked on their next FallGuard use and `submit` refuses until they agree** (the patient app from the stacked PR shows S4). An old app build without S4 cannot submit after this deploy: ship the app change with it.
- Replace the wording: edit `consent_text.json` (or the gate sentences in `content_v2_0.json`), bump `text_version` for the consent, release. Everyone is asked again.
- Roll back: `alembic downgrade 0036_medication_history` drops the table (the consent record is lost). With the code reverted, `submit` works without consent again.

## Follow-ups

- Legal approves the consent text and the retention period; the clinical lead approves the gate sentences; then set `status` and the version.
- *(Built 2026-12-01: 'Alert my carer' calls the SHARING guard first, see [the alerts SOP](2026-12-01-fallguard-alerts-drafts.md).)* Any OTHER carer or family sharing route (red-flag event queue, missed check-in notice): must call `require(patient_id, "SHARING")`. Withdrawing consent must also cancel scheduled reminder jobs (PDF section 12) when those exist.
- Nurse, carer and family accounts recording consent for a patient, and `GET /assessments/{id}/result` consent checks for granted viewers (access grants are not built).
- The pseudonymised export (P1) must call `research_training_eligible`.
