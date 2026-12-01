# SOP: care package cancel and refund (slice 8)

| | |
|---|---|
| **What shipped** | A patient (or an admin for them) can **cancel a care package**: it ends with the month that has already started, every later month is voided (slots' child bookings and visits that have not started are cancelled, carers released and told, a child that started or finished is never touched), and a **refund request** for the unused months is created: `unused months x monthly list price`, **less the upfront term discount that no longer applies**, integer kobo, never more than is left to refund. A person approves it through the **existing refund flow** (Finance limit, separation of duties, Paystack send and confirm, reconcile): the refund machine now handles refunds that belong to an **order** as well as a booking. `GET /packages/orders/{id}/cancellation-preview` for the confirm screen. Migration `0051_care_package_cancel`. Branch `feature/care-package-cancel`, **stacked on slice 7** (`feature/care-package-renewal`, PR #115). Design: [care packages](../plans/2026-11-30-care-packages.md) sections 4, 11, 14 question 5 |
| **Why** | Without it a patient could not stop a package and money could not go back for a package at all (every refund was keyed to a booking; the order owns the package's money). Owner decisions of 2026-12-01 (final): effective at the end of the current month, unused whole months refunded at the price paid less the discount clawed back, Finance approves, never automatic, admin may cancel for the patient |
| **Status** | Backend tested on a scratch Postgres (files below); captured live ([FE guide](../fe-integration-guide-patient-care-package-cancel.md)) with a local fake Paystack, a simulated clock and the real refund send job run in the script. No real Paystack refund, no real card, no push or e-mail for the notices, no app or console screen |

## The rule
`months_used` = months whose first Lagos day is today or earlier (a started month is used in full). `effective_on` = the last day of the last used month (today when none).

| | Refund suggested |
|---|---|
| `months_used = 0` (before the term starts) | the whole `paid_kobo` (the discount stands: nothing was used) |
| `months_used >= 1` | `unused x monthly_list - min(discount, unused x monthly_list)`, where `monthly_list` = package plus add-ons per month BEFORE the discount. Equal to the design's `paid - used x monthly_list` floored at 0 |
| any | capped by `paid_kobo` less every refund already committed or paid by Paystack (`counted_refund_clause`); zero means no request is created |

Worked: Nurses Gold 6 months paid 173,000,000, cancelled in month 3: 3 unused x 29,000,000 = 87,000,000, less 1,000,000 = **86,000,000**. Carers Gold 3 months paid 65,500,000, cancelled in month 2: 22,000,000 - 500,000 = **21,500,000**. The formula is a pure function tested at terms 1, 2, 3, 5, 6, 8, 9 and 12 for every number of months used, with and without add-ons.

## How, and the decisions that matter
| Decision | Why / alternative rejected |
|---|---|
| **`refunds.order_id`; `booking_id` nullable; exactly one set** (`ck_refunds_one_subject`); **`refunds.subject_id`** is a generated column `COALESCE(booking_id, order_id)`; one open refund per order (`uq_refunds_one_open_per_order`) | Reuses the whole audited refund machine (limits, approval, send once, webhook, reconcile, review, retry, close, resolve) instead of a second one. A booking id and an order id are different uuids, so every "refunds of this payment" query became one `subject_id` filter, a mechanical change that is identical for bookings (the refund test files pass unchanged). Rejected: a synthetic booking row for the order's payment (it would appear in every booking list, dispatch and earnings query) and a separate package-refund state machine |
| **`refunds.OrderPayment`**: an order read the way the refund code reads a booking (`id`, `patient_id`, `total_amount_kobo` = what the order PAID, `paystack_reference`). Locks: order, refund, attempts | The Paystack refund is made against the ORDER's own reference (`PKG_...`); the webhook finds the order by that reference (and refuses if a booking and an order ever shared one) |
| **What an order refund does NOT do**: no wallet credit (`422`), no caregiver take-back (`422`: carers of a month that ran are still paid), and the order's payment stays `paid` (a CHECK ties paid to its fields); the order records what really left in `refund_kobo` (sum of succeeded refunds, no upper bound on purpose: money that left must always be recordable) | Design 11: a consumed month is not refunded and its carers are paid |
| **The patient is told through feed notices** written in the same transaction (`package_cancelled`, `refund_started`, `refund_completed`, `refund_needs_bank_details`, each once: the id is derived from the key) | A booking has the booking-event outbox; an order has none. No push or e-mail yet (the callers hold locks): follow-up |
| **A cancel creates a REQUEST** (`pending_approval`): `open_order_refund`, patient: origin `system`, reason `cancelled_by_booker`; admin: origin `staff`, reason `admin_cancelled`, `requested_by_admin_id` set, so **a different admin approves (RF-D11)**. Finance's limit is the existing `finance_refund_limit_naira`: a package refund is large, so it will nearly always need a Super Admin | "Finance approves through the existing flow, never automatic money movement". Not changed: the limit |
| **`status` becomes `cancelled` at once, care continues to `cancel_effective_on`** (new columns: `cancelled_at`, `cancel_effective_on`, `cancel_reason`, `cancelled_by`, `cancelled_by_admin_id`, `cancel_months_used`, `refund_kobo`). Guards that needed `active` now also accept a cancelled order for its USED months: a specialist visit of a used month can still be dated, the lapse sweep still lapses used months, account erasure is blocked until the effective date. The rollover and the renewal skip a cancelled order (they only look at `active`) | Rejected: keeping `active` until the end of the month and flipping it by a cron (a second state, a second job). The status is truthful and filterable now |
| **Voiding**: slots of months after the last used one: the child booking is cancelled (the slot follows it to `void`), a slot with no child is set `void`; visits are set `skipped` ("The care package was cancelled") and their child cancelled; accepted carers get an in-app notice and a push; **a child `in_progress` or `completed` is skipped over** | "never completed ones". Reuses the visit module's child cancel |
| **Lock order**: the future child bookings (id order), then the order. The accept path takes booking then order. A child created by a rollover between the read and the lock is locked after the order (a deadlock is possible only against a simultaneous accept of that brand-new child; Postgres would abort one and the request can be repeated) | Documented, accepted |
| **Idempotent and race-safe**: the order row lock serialises cancels; a cancelled order answers `already_cancelled` (200) with nothing changed; one open refund per order is also a database index (three simultaneous cancels make one request: a test) | |
| **Unpaid**: Paystack is asked first whether it was paid (a late webhook): paid means it is settled and cancelled as a paid order; Paystack silent is `503`. Unpaid it is closed (`cancelled`; an unpaid renewal becomes `expired`, as the owner said); a payment on its old link afterwards is recorded and flagged `refund_required` (`paid_after_cancellation` / `paid_after_expiry`) | Money is never lost silently |
| **Renewals**: cancelling a package closes its unpaid renewal; a PAID renewal blocks it (`409 renewal_paid`: cancel the renewal first, which refunds it whole before it starts) | Two refunds from one click was too much money logic for one slice |
| **A slot nobody ever filled**: the design's rule (end date extends, pro-rata refund after 14 days, question 6) **is not in the code** (nothing extends `ends_on`); the lead's note said it was already built. I did not build it. In this slice a started month counts as used whether or not it was staffed; the Finance detail shows `staffed_months` so a reviewer can see a used month nobody worked and approve a goodwill amount above the suggestion (an approver may enter any amount up to what is left to refund, the existing rule RF-D9). Flagged to the lead as a gap |

## What's involved
| Area | Where |
|---|---|
| Migration | `app/alembic/versions/0051_care_package_cancel.py` (`down_revision` `0050_care_package_renewal`) |
| Models | `refund.py` (`order_id`, `subject_id`, the check, the indexes), `care_package_order.py` (cancellation columns) |
| Refund machine | `app/services/refunds.py`: `OrderPayment`, `_load_subject`, `_new_refund`, `_emit`, `open_order_refund`, `_claim_for_send` (bookings, then orders), every `Refund.booking_id` filter now `subject_id`, reconcile joins both |
| Cancel | `app/services/care_package_cancel.py` (`quote`, `months_used`, `preview`, `cancel`, `cancellation_view`) |
| Other services | `care_package_orders.py` (`cancellation` and admin fields), `care_package_visits.py` (`set_date`, `lapse_due`), `account_erasure.py` |
| API | patient `GET /packages/orders/{id}/cancellation-preview`, `POST /packages/orders/{id}/cancel`; admin `GET /admin/packages/orders/{id}/cancellation-preview`, `POST /admin/packages/orders/{id}/cancel` (`bookings.cancel`); `GET /admin/refunds` rows gain `order_id`, `order_code` and filter `order_id`, the detail has `order` (and `booking` may be null) |
| Docs | design doc, checklist, [FE guide](../fe-integration-guide-patient-care-package-cancel.md) with captures `docs/fe-captures/patient-care-package-cancel/` (`scripts/capture_care_package_cancel.py`, checked in CI) |

## Verification
Local, fast checks only (CI runs the full suite): `ruff check --select E9,F63,F7,F82`, `scripts.ci_smoke`, `render_fe_guide --check`, and the files touched: `test_care_package_cancel.py` (the formula at every boundary, before the start, mid-term, voiding, started children untouched, never more than paid, idempotency and three simultaneous cancels, unpaid, an unpaid order Paystack had in fact been paid, renewals, admin cancel with RF-D11, the end-to-end refund through the existing approve/send/webhook, wallet and take-back refused, the admin queue, account erasure), `test_care_package_cancel_migration.py`, `test_migrations.py` (models match the migration), and the refund suites that exercise the changed machine (`test_refunds_create`, `_approve`, `_settle`, `_failures`, `_take_back`, `test_admin_refunds_api`) plus `test_account_deletion`, `test_admin_rbac`, `test_response_shapes`, `test_worker`, `test_care_package_visits`, `test_care_package_rollover`.

**Not verified:** a real Paystack refund (the fake accepts what the real one is documented to), a real card receiving it, push or e-mail for the notices, a real worker run of the send job, any app or console screen. The seeded random-sequence refund fuzzer (`test_refunds_sequences.py`) and the race tests (`test_refunds_final_review.py`) were left to CI.

## Operate / roll back
- No new setting. Finance's limit is `finance_refund_limit_naira` (booking policy). To stop package refunds without a rollback: do not approve them.
- Support: a cancelled order's refund is in `GET /admin/refunds?order_id=...`; `status: cancelled` with `cancel_effective_on` in the future is still being served.
- Roll back: revert the PR. `alembic downgrade -1` **deletes every refund (and its attempts) that belongs to an order**, because `booking_id` must be NOT NULL again: that erases the record of package refunds, and Paystack money already sent is not undone. Once a real package refund exists, do not downgrade; write a forward migration.

## Follow-ups
- A slot nobody ever filled (design question 6: extend the end date, refund pro rata after 14 days) is not built anywhere.
- Push and e-mail for the cancel and refund notices (feed rows only today).
- Package refunds will need a Super Admin under today's limit; the owner may want a higher Finance limit for them.
- Cancelling a package with a paid renewal is two steps (`renewal_paid`).
- A deadlock is theoretically possible between a cancel and a simultaneous accept of a child created a moment before.
- Patient app and console screens (cancel flow, refund status, the admin cancel action).
