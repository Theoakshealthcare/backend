# SOP: simulator-pass decisions, backend half (2026-12-02)

| | |
|---|---|
| **What shipped** | The backend fixes the owner approved on 2026-12-02 ("agreed to all your recs") from the patient, caregiver and admin verification passes. Branch `fix/sim-pass-decisions-backend` (base `develop` `682c6d3`), one PR. Migration `0053_sim_pass_data_fixes` (data only). The apps half is monorepo `fix/sim-pass-decisions-apps`. |
| **Why** | The three passes (`docs/sop/2026-12-02-sim-pass-*.md` and `…-verification-pass-admin.md` in the monorepo) listed defects that needed a backend field or rule before the screens could be right. |
| **FE guide** | [`docs/fe-integration-guide-sim-pass-decisions.md`](../fe-integration-guide-sim-pass-decisions.md), every body copied from `docs/fe-captures/sim-pass-decisions/` (live run). |

## What changed, item by item

| ID | Change | Files |
|---|---|---|
| **ADM-12** | New read-only `pending_offer` (`caregiver_id`, `caregiver_name`, `offered_at`, `offered_by`, or `null`) on `GET /admin/packages/staffing-queue` items, `GET /admin/packages/orders/{id}` slots and `GET /admin/bookings/unmatched` items. Nothing new is stored: the latest `booking.assign` audit row says who offered it to whom and when; the caregiver's `new_booking` notification says whether they answered; the booking must still be pending and unassigned. Name shortened without `people.pii`. | `app/services/admin_manual_offers.py` (new), `admin_package_staffing.py`, `care_package_staffing.py` (`admin_slots`), `admin_bookings.py` (`unmatched_queue`), `app/schemas/admin_booking.py` (`PendingOfferOut`), `app/schemas/care_package.py` |
| **ADM-11** | Read-only Analyst gets `bookings.read` and `people.read` (was `dashboard.read` only). **Held back, against the letter of the owner's note:** `payments.read` and `caregivers.read`, because the payout, earnings, bank-review and caregiver endpoints return full names, bank-holder names and contacts with no `people.pii` masking (an automated security review flagged it, and the code confirmed it). Owner to decide: add masking there, then grant. | `app/core/admin_permissions.py`, migration `0053`, `app/tests/test_admin_rbac.py` and the tests that used the analyst as "no access" |
| **SP-09** | Verified, no code change needed: a paid booking whose search ended (`dispatch_state = unmatched`, nobody assigned) cancels with **fee tier `none` and the whole payment** suggested for refund (Refunds v2: Oakly-side failure = full refund). New test pins it. The refund still waits for Finance approval (`pending_approval`), like every booker cancel. | `app/tests/test_patient_booking_cancel.py` |
| **CG-X** | `GET /caregiver/wallet/payslip?format=pdf`: a reportlab PDF made on demand, never stored: every earning of the month by status (Available, Pending, Under review, Cancelled) and "Money out" (payouts, take-backs), each with a total; booking codes only, no patient data. `format` defaults to `csv` (unchanged). | `app/services/payslip_pdf.py` (new; reuses the FallGuard PDF's embedded DejaVu font), `app/api/v1/endpoints/caregiver.py` |
| **SP-07** | `GET /fallguard/clinician/patients/{id}/latest` carries `score` (the stored Part B score, null when none). The patient payload is unchanged; the patient app shows no score (the v2 rule; supersedes the 2026-11-23 "show scores" rule for FallGuard v2). No admin FallGuard result page exists yet. | `app/services/fallguard_override.py` |
| **CG-AB** | `provider_available` (and so `can_start`) is false when any Dojah widget setting is missing, the same check `POST /sessions` makes (`widget_configured()`). | `app/services/kyc_caregiver.py` |
| **CG-N** | `open_offers` on `GET /caregiver/home` drops a package slot whose sibling (same order, same month) the caregiver already holds. Read-only check (no order lock). | `app/services/caregiver_home.py` |
| **SP-18** | Condition label `urtis`: "Upper respiratory tract infections" (was "URTIs"). | migration `0053` |
| **SP-08** | Docs only: the deletion SOP now has the exact list of what a deletion removes and keeps, and says no purge job exists yet for the kept records. | `docs/sop/2026-10-07-account-deletion.md` |
| OpenAPI | The care package cancel body is renamed `PackageCancelIn` (slice 8 added a second `CancelIn`, which made the generator rename admin's to `app__schemas__admin_booking__CancelIn` and broke the console's types). | `app/schemas/care_package.py`, `app/api/v1/endpoints/packages.py` |

**SP-17 closed as not a bug:** the owner's PDF prices 9 months and 12 months with the same ₦15,000 saving. SP-13 (clinical
content) and SP-19 (support e-mail) stay open; they are not backend items.

## Decisions and alternatives

- ADM-12 reads existing rows instead of adding an `offered_at` column: no migration, and the audit row is already the record of
  who did what. A re-offer reuses the caregiver's old notification row, so its `created_at` is not the offer time; the audit
  row's is.
- ADM-11 permissions are seeded rows, so a data migration was unavoidable. The URTIs label rides in the same one to use one number.
- CG-X keeps the CSV as the default so nothing that reads it changes; the app asks for `format=pdf`.

## Verification

| Check | Result |
|---|---|
| Touched test files (local) | `test_kyc_caregiver_api`, `test_care_package_staffing`, `test_caregiver_home`, `test_patient_booking_cancel`, `test_care_package_staffing_admin`, `test_admin_bookings`, `test_care_package_orders`, `test_care_package_cancel`, `test_response_shapes`, `test_caregiver_earnings`, `test_fallguard_override`, `test_admin_rbac`, `test_care_package_catalogue(_admin)`, and the analyst-touching set (`test_admin_auth`, `test_booking_settings_pricing`, `test_kyc_admin_api`, `test_admin_refunds_api`, `test_fallguard_training_flag`, `test_capture_kyc_admin`, `test_admin_care_plans_migration`): all green. CI runs the full suite. |
| Migration | One head (`0053`); upgrade, downgrade to `0051`, upgrade again on a scratch database in the central Postgres. |
| Live | `scripts/capture_sim_pass_decisions.py` against my own uvicorn (:8051) and scratch database, seeded by the caregiver sim-pass driver: 21 captures, all expected statuses. |
| Lint and scan | `ruff --select E9,F63,F7,F82`, `poetry check --lock`, `scripts.ci_smoke`, `security-scan.sh`. |

## Operate / roll back

`alembic upgrade head` (data only, idempotent). Revert the PR and `alembic downgrade 0051_care_package_cancel` (re-point if
`0052` merged first) to remove the analyst rows and restore the label. **Merge order:** `0053` is parented on `0051`; if
`0052_care_package_unfilled_slot` lands first, set `down_revision = '0052_care_package_unfilled_slot'` before merging.

## Follow-ups

- **Owner:** add `people.pii` masking to the payouts, earnings, bank-review and caregiver endpoints, then grant the analyst
  `payments.read` and `caregivers.read` (ADM-11 as asked).
- **Owner / legal:** the deletion wording (SP-08) promises the kept records are deleted after their period; no purge job exists.
  Build one with counsel's periods, or change the sentence.
- `open_offers` is capped at the home list limit before the sibling filter, so a caregiver with many offers may see fewer than the
  limit. Harmless today (the list is short); filter in SQL if it grows.
- The PDF payslip month is a UTC calendar month (like the CSV); an earning made between 00:00 and 01:00 Lagos time on the 1st
  lands in the previous month's payslip.
