# SOP: care package catalogue and pay-weight editing, admin side (slice 2)

| | |
|---|---|
| **What shipped** | Audited admin API to edit the care package catalogue and the provider pay weights: `GET /admin/packages/catalogue`, `PUT /admin/packages/plans/{id}`, `/addons/{code}`, `/discounts` (the whole ladder), `/tasks/{code}`, `/conditions/{code}`, `/pay-weights` (all five at once) and the read-only `POST /admin/packages/pay-weights/preview`. No migration, no new permission. Branch `feature/care-package-catalogue-admin` (PR number in the checklist note). Design: [care packages](../plans/2026-11-30-care-packages.md) sections 3.1, 8, 9, 10 |
| **Why** | The catalogue (slice 1) and the pay weights (slice 3) were seeded by migrations, so changing a price, switching a plan off or giving nurses a heavier weight needed a deploy. The owner changes these; the console (slice B) needs an API that cannot be misused: money moves, so every edit is validated, versioned, reasoned and audited |
| **Status** | Backend tested on a scratch Postgres (files below). Captured against the running API with a **local fake Paystack** (only to create one unpaid order) ([FE guide](../fe-integration-guide-admin-care-package-catalogue.md)). Not run on staging; no console screens in this PR |

## How, and the decisions that matter
| Decision | Why / alternative rejected |
|---|---|
| **Reads need `bookings.read`, writes need `pricing.write`** (Super Admin only today); no new permission and so no RBAC migration | The same pair guards the Prices page, the pricing settings and the service catalogue. A new `catalogue.write` would have needed a migration (the permission catalogue is seeded) and its own RBAC matrix change for no new capability. The matrix test lists the eight new routes |
| **What is editable is DATA only**: price, name, description, on/off, order, add-on families, discount ladder, task and condition labels, `triggers_combo`, weights. A plan's composition (`provider_slots`, `monthly_visits`), codes, categories and `visit_kind` are not; extra fields are a 422 | The composition drives staffing and pay units; changing it under live orders is a migration decision. Rejected: letting an admin edit the JSON |
| **Optimistic concurrency by content hash**: `version` is the first 16 hex of SHA-256 over the editable fields; a PUT must carry the version it was shown, else `409 stale_version` with `current_version`. The ladder and the five weights each have ONE version | No migration (a `version` column would need one) and no timestamp precision traps. The same state is always the same version, so a retry of an applied edit is harmless. Rejected: `updated_at` as the token |
| **Idempotent**: a body equal to the current state succeeds with no write and no second audit row, **checked before the version**, so a retry after a timeout (which carries the old version) is a 200, not a 409 | Matches the service catalogue PUT |
| **Rows are locked for the edit** (`FOR UPDATE`): all nine plans in id order (the price rules read the neighbours), the whole task category, the add-on, condition and weight rows; the ladder takes `pg_advisory_xact_lock` because rows are added and deleted | Two admins cannot interleave, and two cannot each switch off "the other" last task |
| **Price rule: a higher tier costs more, and at one tier carers < nurses < combo** (strict). Only the pairs that involve the edited plan are checked | Catches a pasted zero or a swapped price; the seed satisfies it everywhere. Only the neighbours, so an old inconsistency elsewhere never blocks an unrelated edit |
| **Discount ladder replaced whole**; steps unique, none beyond `CARE_PACKAGE_MAX_TERM_MONTHS`, never decreasing; empty means no discount. Unchanged steps keep their `updated_at` / `updated_by` | A half-edited ladder is never visible to a patient. `price_package` already caps a discount at the subtotal |
| **Weights replaced as a set of five** (> 0, at most 100, at most 3 decimals, as `Numeric(8,3)`); returned as strings; `POST /pay-weights/preview` computes `plan_shares` for a proposal with the same `split_month` and the same unit list orders use | A half-changed set must never be seen by an order being priced. The preview lets the console show old and new pay per plan before saving (one row per choice for an either/or plan) |
| **Last enabled task of a category cannot be switched off** (`last_enabled_task`) | Otherwise no patient could pick a package of that kind |
| **Reason**: required (3 characters or more) for plans, add-ons, discounts and weights; optional for tasks and conditions. One `admin_audit_log` row per change, written in the same transaction: actions `care_package.plan.update`, `.addon.update`, `.discounts.update`, `.task.update`, `.condition.update`, `.pay_weights.update`; `before` and `after` are the editable fields | Like the Prices page. Rejected: auditing every field as its own row |
| **Orders already sold never change**: an order stores its own snapshot (`plan_snapshot`, totals, `pay_terms`); nothing here touches an order. A test sells an order, edits the plan price and the weights, and asserts the patient and admin order reads are byte-identical | The design's section 11 rule |

## What's involved
| Area | Where |
|---|---|
| Endpoints | `app/api/v1/endpoints/admin_package_catalogue.py`, registered in `app/api/v1/api.py` under `/admin/packages` |
| Service | `app/services/care_package_catalogue_admin.py` (snapshots, versions, rules, writes, `plan_shares`) |
| Schemas | `app/schemas/care_package_admin.py` (strict ints, bounds, `extra="forbid"`) |
| Reused | `AuditService`, `care_package_pay.split_month`, `care_package_orders._units`, `booking_policy.current` (the cut) |
| Tests | `app/tests/test_care_package_catalogue_admin.py` (80), `app/tests/test_admin_rbac.py` (eight routes added to the matrix) |
| Captures and guide | `scripts/capture_care_package_catalogue_admin.py`, `docs/fe-captures/admin-care-package-catalogue/`, [FE guide](../fe-integration-guide-admin-care-package-catalogue.md) |

## Verification
80 new tests (read, every PUT, audit rows, idempotency with an old version, `stale_version`, bad bodies, tier and family rules, the discount rules, `last_enabled_task`, weights, who may, order snapshots unchanged) plus the RBAC matrix rows, on a scratch Postgres. Live: 23 captures against a running API (success, retry, 409, each 422 code, 401, 403). `ruff` bug-class rules and `render_fe_guide --check` clean. One read-only Opus review of the diff (findings in the checklist note).

## Operate / roll back
No migration and no new setting: revert the merge to remove the routes; nothing stored changes shape. A bad edit is undone by another edit (the audit row shows the old values). The cut is not edited here: it stays the booking policy (`PATCH /admin/booking-policy`).

## Follow-ups
* The console screens (slice B, separate PR in the monorepo).
* No create or delete of plans, tasks or conditions: a new one is a migration. Say if the owner wants admin-created tasks.
* A true two-admin race is covered by the locks and by sequential tests, not by a concurrent test.
* Renewals (slice 7) will price at the then-current catalogue; the console copy already says so.
