# SOP: console role scope (`pricing.read`) and server text fixes (2026-12-03)

| | |
|---|---|
| **What shipped** | Owner decisions of 2026-12-03 from the simulator passes 2: ADM2-03 (who reads the package catalogue and pay weights), plus three backend text fixes: L-2 (payslip PDF), L-5 ("Visit day moved" notice), ADM2-08 (refund notes in naira). ADM2-04: no change, by decision. Backend branch `fix/console-role-scope-and-server-text` (base `develop` `3cbe7c2`). Migration `0054_pricing_read_permission` (data only). Console half: monorepo branch of the same name (`apps/admin`). |
| **Source rows** | monorepo `docs/sop/2026-12-03-sim-pass-2-patient-admin.md` (ADM2-03, ADM2-04, ADM2-08); `docs/sop/2026-12-03-sim-pass-2-caregiver.md` (L-2, L-5) |
| **FE guide** | [`docs/fe-integration-guide-role-scope-server-text.md`](../fe-integration-guide-role-scope-server-text.md) (live, `scripts/capture_role_scope_server_text.py`); the access table in `fe-integration-guide-admin-care-package-catalogue.md` corrected |

## What changed and why

| ID | Problem (root cause) | Change | Files |
|---|---|---|---|
| **ADM2-03** | Support, Clinical Reviewer and Read-only Analyst could read the package catalogue and the carer pay weights: both reads were gated on `bookings.read`, which every one of them holds. | New permission **`pricing.read`**, held by Super Admin, Operations and Finance (the `bookings.read` holders that keep these pages). `GET /admin/packages/catalogue` and `POST /admin/packages/pay-weights/preview` need it. Prices (`/admin/service-catalog`, `/booking-settings/`) stays on `bookings.read`, so Support keeps it. Supersedes ADM-11's catalogue read for the Analyst. | `app/core/admin_permissions.py`, `app/api/v1/endpoints/admin_package_catalogue.py`, migration `0054` |
| **ADM2-04** | Finance holds `pricing.request` with no console path. | **None** (owner: leave it). | n/a |
| **L-2** | The payslip PDF printed each visit code twice: an earning's `reference` IS its booking code, already in the row title. | The detail column is empty when the reference equals the code. | `app/services/payslip_pdf.py` |
| **L-5** | The "Visit day moved" notice named no client, so with two series the carer could not tell which one moved. | In-app notice: "{client}'s visit day of {old} was moved to {new} (booking {code}). …". Push: "A visit day of booking {code} was moved to {new}." **The name is NOT in the push**: the module's rule is that a push carries no patient detail (lock screen). | `app/services/series_reschedule.py` (`_client_name`) |
| **ADM2-08** | Care package refund notes printed raw kobo ("suggested 17000000 kobo"). | All three notes in naira through one formatter, `app.core.money.naira_text` (moved from the catalogue module, which keeps `naira` as its alias). Amount fields stay in kobo. | `app/core/money.py`, `care_package_cancel.py` (2 notes), `care_package_unfilled.py` (1 note), `care_package_catalogue_admin.py` |

## Decisions and alternatives

- A new permission rather than moving the reads to `pricing.write`: Operations and Finance must keep reading without being able to
  edit. A per-role check in the endpoint was rejected: the permission catalogue is the one place roles are defined, and
  `test_catalogue_in_code_matches_the_seeded_database` keeps code and database in step.
- L-5's push stays nameless, a deliberate narrowing of the lead's "push/notification names the client": the push gets the new date and
  the code, the in-app notice gets the name. Owner can overrule.
- ADM2-08: also fixed the two other package refund notes (same kobo text), not only the one the pass quoted.

## Verification

- Tests first, and they failed before the fix: a literal per-role test (`test_catalogue_and_pay_weights_are_hidden_from_support_clinical_and_analyst`), the route matrix rows, an L-5 notice/push test, the payslip row assertion, and naira assertions on all three refund notes. `test_a_reader_can_read_and_preview_but_not_edit` was updated (its analyst read was the old ADM-11 rule); the migration seed test discounts `0054`'s rows.
- Run locally (touched files plus the catalogue tests): `test_admin_rbac`, `test_admin_migration`, `test_series_reschedule`, `test_caregiver_earnings`, `test_care_package_cancel`, `test_care_package_unfilled`, `test_care_package_catalogue`, `test_care_package_catalogue_admin`: **495 passed**.
- Also: ruff (CI rules), `ci_smoke` (one head `0054`), every guide `--check`, and Semgrep (0 blocking, 0 in touched files).
- Migration round trip on a scratch database: upgrade, then `pricing.read` rows for exactly finance, operations, super_admin; downgrade, then none; upgrade again.
- Live: 16 captures from my own uvicorn and scratch DB, with fake Paystack and fake Expo (nothing left the machine).

## Operate / roll back

Deploy runs `alembic upgrade head` (data only, instant). Roll back: revert the PR and `alembic downgrade 0053_sim_pass_data_fixes`
(removes only the `pricing.read` rows). After deploy, an admin of a changed role must re-load the console (permissions come from
`/admin/me`).

## Follow-ups

- Console half: hide Package catalogue and Provider pay weights from roles without `pricing.read` (monorepo PR, same branch name);
  regenerate `packages/api-client` if the console types the 403.
- ADM-11 rest (`payments.read` / `caregivers.read` for the analyst) unchanged and still waiting on PII masking.
