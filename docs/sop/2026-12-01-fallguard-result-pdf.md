# SOP: FallGuard result summary PDF, audit log, and what PR 3 did NOT build (tier override, dropping the v1 tables)

| | |
|---|---|
| **What shipped** | `GET /fallguard/assessments/{id}/pdf`: the patient's own result as a PDF, made on demand and never stored, every successful download audited in a new append-only `fg_audit_log` (migration `0047_fallguard_audit_log`). The dead seed script `scripts/seed_fallguard_questions.py` is removed. Branch `feature/fallguard-result-pdf`, on `develop` after backend #108 merged (single head `0045`, this adds `0047`). FE guide: [fe-integration-guide-fallguard-pdf.md](../fe-integration-guide-fallguard-pdf.md) (live captures). |
| **Not built, on purpose** | ~~The tier override~~ **(built later the same day: [fallguard-tier-override](2026-12-01-fallguard-tier-override.md); the seven questions below were answered by the owner, and the PDF now prints both tiers)** and **dropping the v1 tables** (the handover forbids a destructive migration during the pilot). Neither is half-done. The patient app's "Download PDF" and "Share" buttons are also not built (they need a simulator pass of their own). |
| **Why** | Handover PDF section 8 (`GET /assessments/{id}/pdf`), section 17 ("Generated on demand, not stored"), section 14 ("audit every ... export"), screen S11 (Download PDF, Share). |
| **Verification** | `test_fallguard_pdf.py` (15) and `test_fallguard_audit_migration.py` (3); the printed text is read back with `pdftotext` locally (skipped where poppler is missing, as on CI); live captures: `docs/fe-captures/fallguard-pdf/` (9 files). The one Opus review is in "Review". |

## What the PDF holds

Exactly the handover's list: name, assessment date (the Lagos date), tier, reasons, **all** recommendations, a summary of the answers, the three versions, the disclaimer. Never the date of birth, free text (C7), demographics (C8), e-mail or phone. Every sentence is the server's wording (tier meaning, provisional and prompt-attention sentences, disclaimer from `content_v2_0.json`; the gate sentences and `explain` strings the result screen shows; the recommendations as stored with the result; answer labels from the questionnaire JSON). An Urgent result starts with the Urgent message; an under-60 result prints the referral sentence and no tier. The tier is the stored `final_tier`: this file never works one out. A test runs every generated sentence through the PDF's banned-pattern list (SR-6).

## Decisions

| Decision | Why / alternative rejected |
|---|---|
| **New dependency: `reportlab` (and its `pillow`)**, the only two packages added to `poetry.lock`. | The backend had no PDF library. Rejected: a hand-written PDF (no embedded fonts, so no ẹ ọ ṣ), generating on the phone (a new native module and a rebuild, and the PDF names the server as the PDF service). |
| **DejaVu Sans is embedded** (`fallguard_data/fonts/`, licence file beside it, copied from another Oakly project's assets). | The built-in PDF fonts cannot draw ẹ, ọ or ṣ and a Yoruba name must print correctly. Text is normalised to NFC first. |
| Generated per request, never stored; `Cache-Control: no-store`; the file name holds only a date. | PDF section 17; the file is health data. |
| Own results only; another patient's id and an unknown id give the identical 404. No consent needed (a person may always have their own result). | Same rule as `GET .../result`. |
| **`fg_audit_log` is the PDF's own table** (id, actor, role, action, object, subject, time), append-only by trigger and ORM guard. One row per successful download; failures write none. | PDF sections 9 and 14. Rejected: the admin audit log (its actor is an admin, here it is the patient) and a log line (not an audit trail). Later exports, overrides and access grants should use the same table. |
| Migration `0047` sits on `0045` and skips `0046`. | The lead may give `0046` to the care-package admin PR; re-point `down_revision` if the order changes (tests assert a parent and one head only). |
| Answer summary lists every coded answer in Parts A to C in questionnaire order, "I don't know" for a skipped Part B item. | The PDF says "answer summary" and gives no format. |

## What's involved

- `app/services/fallguard_pdf.py` (new: `build_document` pure, `render`, `file_name`), `fallguard_audit.py` (new), `app/db/models/fallguard.py` (`FallGuardAuditLog`), `app/alembic/versions/0047_fallguard_audit_log.py`, `app/api/v1/endpoints/fallguard.py` (the route), `app/services/fallguard_data/fonts/`.
- `pyproject.toml`, `poetry.lock` (reportlab 4.5.1, pillow 13.0.0). The Docker image gets them from the lock file; the image CVE scan in CI covers them.
- Tests and captures as above; `scripts/capture_fallguard_pdf.py`; `.github/workflows/ci.yml` (guide check). Removed: `scripts/seed_fallguard_questions.py`.

## ~~NOT BUILT 1: the tier override~~ ANSWERED AND BUILT (see [the override SOP](2026-12-01-fallguard-tier-override.md)); the questions are kept for the record

What exists: the handover's rule 14 and SR-9, and the reference library's `apply_override` (vendored, tested), with `OVERRIDE_REASONS` and the `fg_override` table in the PDF. What is missing is who and when:

1. **Who is a "credentialed clinician" in Oakly?** The PDF says a nurse, physiotherapist or supervisor holding a `fallguard_trained` credential set by an admin after training. That credential does not exist. Is it "an approved nurse, physiotherapist or doctor with a verified licence" (the roles we have), plus a new admin-set training flag, or only the former? Who sets the flag and does it need a training record?
2. **Which patients may a clinician override?** The PDF needs an access grant or consent; access grants are not built. Is it any clinician with a live visit for that patient, or any approved nurse, or only a supervisor? Does the patient have to share (SHARING) first?
3. **The reason codes.** The reference library lists seven (`RECENT_FALL_NOT_CAPTURED`, `COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS`, `INFORMANT_DISAGREES`, `SCORE_UNDERSTATED_RISK`, `SCORE_OVERSTATED_RISK`, `OBJECTIVE_TEST_FINDINGS`, `OTHER`); the PDF's section 8 lists none. Confirm them (v2 SOP, open question 9).
4. **Lowering below the gate floor.** The PDF only stores a flag `lowered_below_gate`. May a nurse lower a result below the tier the safety gate set (a HIGH from "two falls" to LOW)? Or must a supervisor approve that, or is it refused?
5. **The note.** It is free text about a person's health: shown to the patient? Stored sealed like answers (we would)? Length limit?
6. **What the patient sees.** The PDF has "Reviewed by your clinician" (`overridden.label`); should the PDF print both tiers? Is the patient told when a clinician overrides?
7. **Where the clinician does it.** A caregiver-app screen is a separate build.

Once 1 to 4 are answered it is one small backend slice (the table, the endpoint, the audit rows in `fg_audit_log`, `result.overridden`) and an app label.

## NOT BUILT 2: dropping the v1 tables and code (held by the handover's own rule)

Handover section 15: "Migrations. Backwards-compatible (expand, then contract). No destructive migration during the pilot." The v1 tables `fallguard_questions` and `fallguard_answers` are unused by the code but still hold the answers of any pre-2.0 assessment, which the history endpoint can still show as "Earlier check". Dropping them is the "contract" step and waits for the pilot to end. **Question for the owner: does the launch start the governed pilot (so the drop waits), and who decides when it ends?** What was done now is only what is safe: the dead seed script is gone. When the time comes: (1) a migration that **refuses to drop while either table has a row** (so nothing is lost silently) or first exports them, (2) delete `FallGuardQuestion`, `FallGuardAnswer`, the `answers` relationship and the v1 branch of `answers_view`, and the `fallguard_answers` line of `scripts/reencrypt_health_data.py`, (3) the app already treats a row with no tier as "Earlier check". (The name `FallguardAssessment1` to `24` in the brief matches nothing in either repo's code; the old 24-question screens were removed from the app on 2026-11-29.)

## Operate / roll back

Deploy `0047` (one table, one function, one trigger). Nothing to configure. The image is a little larger (reportlab, pillow, two fonts of about 750 KB each). Roll back: `alembic downgrade 0045_fallguard_alerts_drafts` drops the audit table (the trail is lost); revert the code and the PDF route disappears. Rendering is CPU work in the request thread (about a tenth of a second); there is no rate limit on downloads beyond the sign-in, only the audit row.

## Review

One read-only Opus review of the diff. One real defect, fixed with a test: an **under-60 submit is not shape-checked** (the scoring library returns before it checks Parts A and B), so a stored "answer" can be any text; the summary printed it (a promise broken: coded items only) and a very long one made the table row taller than a page, so that PDF failed with a 500 on every download. The summary now prints only values that are one of the item's own codes (or "UNKNOWN" in Part B) and leaves anything else out. No IDOR, audit, header, tier, date or escaping problem was found.

## Follow-ups

- **Under-60 submits store unchecked answers** (a gap in the submit adapter from the v2 slice, found by this review): validate the shape of Part A and B answers whatever the age. Until then nothing prints them except as the questionnaire's own labels.
- The app buttons: "Download PDF" and "Share" on the result screen (download as bytes to a temporary file, the share sheet, delete the file), then a simulator pass.
- The override slice above, once decided. The v1 contract migration, once the pilot ends.
- A rate limit on downloads if abuse appears.
