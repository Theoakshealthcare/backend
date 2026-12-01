# SOP: FallGuard tier override (a trained clinician reviews a result's tier)

| | |
|---|---|
| **What shipped** | A nurse, physiotherapist or doctor with a verified licence and the admin-set FallGuard training flag can review the tier of a client's result: `GET /fallguard/clinician/me`, `GET /fallguard/clinician/patients/{id}/latest`, `POST /fallguard/assessments/{id}/override`; `result.overridden` on every patient result and history payload; the result PDF prints both tiers; the patient gets a push and a feed row; an admin sets or clears the training flag (`PUT /admin/caregivers/{id}/fallguard-training`) and reads every review with its note (`GET /fallguard/admin/assessments/{id}/overrides`). Migration `0049_fallguard_override` (the append-only `fg_override` table, `caregivers.fallguard_trained`). Branch `feature/fallguard-override`, PR: see the branch. FE guide: [fe-integration-guide-fallguard-override.md](../fe-integration-guide-fallguard-override.md) (live captures). The patient label and the carer screen are separate PRs in the monorepo. |
| **Why** | Handover PDF rule 14 and SR-9: a credentialed clinician may set a different final tier; the override is a separate record with a reason code and a note; the original is kept; the patient sees "Reviewed by your clinician". The earlier SOP ([result PDF](2026-12-01-fallguard-result-pdf.md), "NOT BUILT 1") stopped on seven questions; the owner answered all seven on 2026-12-01 and they are the rules below. |
| **Verification** | `test_fallguard_override.py` (64), `test_fallguard_override_migration.py` (6), `test_fallguard_training_flag.py` (6), the admin permission matrix (`test_admin_rbac.py`), plus the existing FallGuard, caregiver-approval and secrets tests. Live captures against a running API on a scratch database: `docs/fe-captures/fallguard-override/` (61 files). One Opus review: see "Review". |

## The rules (the owner's decisions of 2026-12-01)

| # | Decision | Where |
|---|---|---|
| 1 | **Reason codes**: `RECENT_FALL_NOT_CAPTURED`, `COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS`, `INFORMANT_DISAGREES`, `SCORE_UNDERSTATED_RISK`, `SCORE_OVERSTATED_RISK`, `OBJECTIVE_TEST_FINDINGS`, `OTHER`. The plain wording shown to the clinician is ours (`REASON_LABELS`): the handover names the codes, not the words. | `fallguard_override.REASON_LABELS`, a CHECK on `fg_override.reason_code` |
| 2 | **Who**: an approved caregiver with a granted `nurse`, `doctor` or `physiotherapist` skill, a verified licence document for that role that has not expired (a document with no role counts for every role, as everywhere else), an active account, **and** `fallguard_trained`. The first missing thing is reported (`not_approved`, `not_a_clinician`, `licence_not_verified`, `not_trained`). The flag is set and cleared by an admin with `caregivers.approve` (as for granting skills), audited. | `fallguard_override.state_for`, `CaregiverApprovalService.set_fallguard_trained` |
| 3 | **Which patient**: the clinician has a current booking with the patient (en route, in progress, or accepted with its window covering now) or an accepted one starting within `FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS` (48 h, the same function family as "Alert my carer"; the patient's own visits only, not a visit booked for a relative) **and** the patient has an active SHARING consent (`FallGuardConsentService.require`, SR-10). | `fallguard_carer_alert.caregiver_has_visit`, `fallguard_override._patient_for` |
| 4 | **Direction**: raise freely; lower only down to `gate_tier`, the floor the safety gate set. Below it: 422 `fallguard_override_below_gate`. So `lowered_below_gate` is always false; a CHECK constraint on the table agrees. | `apply_override`, `ck_fg_override_never_below_gate` |
| 5 | **The note**: required, at most 500 characters, sealed with Fernet like the answers (`note_encrypted`), shown to clinicians and admins, never to the patient; in `scripts/reencrypt_health_data.py` (key rotation) and wiped to NULL by account erasure (the review itself stays with the retained result). | `FallGuardOverride`, `account_erasure._wipe_patient` |
| 6 | **The patient**: `result.overridden = {label, tier, original_tier, reviewed_at}` (label is the handover's `overridden.label`), a push and a feed row, and the PDF prints both tiers. `result.final_tier` stays the stored original. | `fallguard.assessment_view`, `fallguard_pdf.build_document` |
| 7 | **Where**: a carer-app screen (PR 3 of this work, monorepo). | |

## Decisions we made (not asked of the owner)

| Decision | Why / alternative rejected |
|---|---|
| **Recommendations follow the shown tier.** For a reviewed result the catalogue is run again with the same answers and scoring and the reviewed tier. The stored recommendations are not touched. | Found in the live capture: the PDF and the result screen printed "Intermediate risk" above advice written for "Low risk". The catalogue is pure and versioned, so recomputing is exact. Rejected: leaving the original advice (contradicts the tier). |
| **The stored result is never edited** (SR-8). `final_tier` in `result` is the original; `overridden` is derived at read time from the latest `fg_override` row. | The result is immutable by trigger; a second table is also what the PDF specifies. |
| **Ordering by a `seq` identity column**, not `created_at`. | Two reviews in the same microsecond (or a clock step) still have an order; "the latest" is unambiguous. |
| **Supersede = newer row**; an optional `Idempotency-Key` makes a retry return the first review whatever came after it, and an identical repeat of the review already shown is a 200 replay too. Nothing is written or pushed twice. | Added after the review: without a key a late retry could reverse another clinician's review. |
| **Not-visible and not-yours are the same 404** (`fallguard_patient_not_available`), for an unknown client, an unknown assessment and a client with no visit. | A clinician must not learn who uses FallGuard. The consent error comes only after the visit check, so it reveals nothing the clinician did not already know. |
| **The trigger allows UPDATE of `note_encrypted` only.** | Key rotation (`reencrypt_health_data`) and erasure must touch exactly that column; the trigger compares every other column and refuses a change to any of them. Rejected: leaving the note out of rotation and erasure (the owner asked for both). |
| **Every clinician read and every admin read of a result writes `fg_audit_log`** (`RESULT_VIEWED_BY_CLINICIAN`, `OVERRIDES_READ_BY_ADMIN`), and every review (`TIER_OVERRIDDEN`). Ids and an action word only; no tier. | The handover's audit rule: every access to health data by a non-subject, every override. |
| **Rate limit**: 20 reviews per clinician per hour and 5 per result per hour (settings `FALLGUARD_OVERRIDE_MAX_PER_CLINICIAN_PER_HOUR`, `..._PER_ASSESSMENT_PER_HOUR`), 429 with `Retry-After`. | Numbers are ours; a visiting clinician reviews a handful a day. Stops a tier being flipped back and forth. |
| **The push is generic** ("A clinician has reviewed your result. Tap to see it.", title `Oakly`): no tier, no FallGuard, no health word. It is sent after the commit on its own database session, best effort; the feed row is the durable notice. | Lock screens (handover: no health data in push payloads). A push failure never undoes a review. |
| **A reviewed result may be re-confirmed back to the original tier** (a new row whose tier equals the original). Only "the tier already shown" is refused. | Lets a clinician undo a mistake without deleting anything. |

## What's involved

- Migration `app/alembic/versions/0049_fallguard_override.py`: `fg_override` (id, `seq` identity, assessment, patient, clinician user, role, original/previous/gate/new tier, reason code, `note_encrypted`, `lowered_below_gate`, created_at; CHECKs; a trigger refusing DELETE and any UPDATE except to the note) and three columns on `caregivers` (`fallguard_trained`, `_at`, `_by`). **Chain: on `0048_care_package_visits`.** Tests assert a parent and one head only.
- `app/services/fallguard_override.py` (new: eligibility, guards, the review, the views, the admin read, the push), `fallguard_carer_alert.py` (`caregiver_has_visit`), `fallguard_audit.py` (three actions), `fallguard.py` (`assessment_view`, history eager load), `fallguard_pdf.py` (both tiers), `caregiver_approval.py` (flag, detail block), `account_erasure.py`.
- Models `app/db/models/fallguard.py` (`FallGuardOverride`, the `overrides` relationship), `caregiver.py`; schemas `fallguard.py`, `admin_caregiver.py`; routes `endpoints/fallguard.py`, `endpoints/admin_caregivers.py`.
- Settings `app/core/config.py`, `.env.example`, `deploy/env.example`; `scripts/reencrypt_health_data.py` (the note column); `scripts/capture_fallguard_override.py`; `.github/workflows/ci.yml` (guide check); `docs/fe-captures/fallguard-override/`, the FE guide.

## Operate / roll back

- Deploy: run `0049` (one table, one function and trigger, three nullable or defaulted columns). Nothing is seeded. **No clinician can review until an admin switches the flag on for them** (console caregiver detail page), so deploying changes nothing for anyone.
- Key rotation: `fg_override.note_encrypted` is in `reencrypt_health_data` now; run it as usual after a key change.
- Tune: the two rate-limit settings.
- Roll back: `alembic downgrade 0048_care_package_visits` drops `fg_override` (every review and note is lost) and the three columns; the patient payloads then simply have no `overridden` source (revert the code first, or `result.overridden` stays null). The apps that do not read `result.overridden` are unaffected.

## Review

One read-only Opus review of the diff (reviewed against the merge-base). No IDOR, no leak of the note, reason or clinician to the patient, no unsealed storage or push, and the trigger, supersede lock, identity column, erasure and key rotation held up. Four findings were real and are fixed, each with a test:

1. **A retry could undo another clinician's review** (nurse posts HIGH, answer lost, physio posts INTERMEDIATE, nurse's app retries HIGH and silently reverses the physio). Fixed with an optional `Idempotency-Key` stored on the row (`idempotency_key`, unique per assessment and clinician): a retry returns the first review whatever came after, the same key with a different body is 409.
2. **The per-clinician rate limit could be exceeded by parallel posts to different results** (the lock was per assessment). A per-clinician advisory lock now serialises the count.
3. **AI text written for the original tier showed beside a reviewed tier** (`ai_summary`, `ai_recommendations`). They are `null` on a reviewed result (the AI advice is off today).
4. **An older result could be reviewed without ever being shown or audited** (the screen only reads the newest). Only the client's newest 2.0 result can be reviewed now (409 `fallguard_not_latest`).

5. (From the automated security review of the commit.) **A visit left "in progress" or "en route" for ever opened the client's result for ever** (the "current booking" test had no time bound). For clinician access it now counts only until 6 hours after its scheduled end (`VISIT_GRACE_HOURS`); "Alert my carer" is unchanged.

A second Opus pass on the fixes found two small things, fixed with tests: a replayed review that had since been replaced was reported as the current one (the reply now says what the patient sees now), and a retry after the patient's note was erased was refused as a different review (it is judged on tier and reason then).

Not changed: the recommendations of a reviewed result are recomputed with the **current** catalogue, not the one of the result's `content_version`, so after a catalogue change an old reviewed result would print the newer wording (see Follow-ups). The fixes were checked by their own tests and the full set of touched test files; a second Opus pass reviewed them (next paragraph).

## Follow-ups

- **The clinical lead should approve the seven reason labels** (the codes are the handover's; the plain words are ours).
- **Supervisor role** (handover section 8 lists SUPERVISOR for overrides): Oakly has no such role; the owner's rule uses the three clinical roles. Add it only if a supervisor concept appears.
- **A care plan or follow-up task from a reviewed tier** (the handover links High-tier to a nurse-visit queue): not built; a review only changes the tier shown and the advice printed.
- **The patient is not told the reason**, by the owner's rule. If a clinician's free note should ever reach the patient, that is a new decision.
- **Recomputed recommendations use the current catalogue**, not the result's `content_version`: when the catalogue changes, re-work them from the versioned catalogue of that version (there is only one version today).
- The carer-app push tap for `check_in_request` is still unhandled (an earlier follow-up, unrelated).
- Hourly rate limit and the licence-expiry edge are test-only, not live-captured.
