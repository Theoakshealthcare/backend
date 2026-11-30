# SOP: care package orders and payment (slice 3)

| | |
|---|---|
| **What shipped** | A patient can BUY a care package: `POST /packages/orders` re-prices the selection on the server (the same function as the quote), snapshots price, term, discount, add-ons, tasks, conditions, either/or picks, address and the provider pay shares onto an order, and starts a Paystack payment through the existing payment code. The webhook and a `verify-payment` call settle the order through ONE idempotent function. Patient reads (own order, own list), the pay-link, an unpaid-order expiry sweep, and an admin read. Migration `0042_care_package_orders`. Branch `feature/care-package-orders` (PR number in the checklist note). Design: [care packages](../plans/2026-11-30-care-packages.md) sections 3.2, 4, 6, 8, 12 |
| **Why** | Slice 1 only quoted. Taking money is the first step of everything after it (staffing, visits, renewal, cancel/refund), and it is the riskiest, so it ships alone: no child bookings, slots, visit rows, renewal, cancel, refund, admin staffing or app screens |
| **Status** | Backend tested on a scratch Postgres (files below); API captures recorded against the running app with a **local fake Paystack**. **No real Paystack payment has been made** (test or live keys), no staging deploy, no app screens |

## How, and the decisions that matter
| Decision | Why / alternative rejected |
|---|---|
| **The server prices.** `care_packages.quote` (the quote endpoint's own function) prices the order; the body has no price, patient, plan or status field (`extra="forbid"`) | Never trust a client price. `expected_total_kobo` is an optional guard only: a stale total is `409 price_changed`, nothing is created (so a price change is never silent) |
| **The patient is the token's patient.** No way to name another patient; another patient's order is a 404 on read, pay-link and verify | "Order for a patient who is not the payer" cannot be expressed. 404 not 403, so an id reveals nothing |
| **Idempotency key.** `unique (patient_id, idempotency_key)`; same key + same request = the first order (200); same key + different request = `409 idempotency_key_reused` (`request_hash`); a race inserts once and the loser reads the winner | A retried checkout can never make a second order or a second Paystack transaction |
| **One settlement function** `care_package_payment.settle_order_payment`, called by the webhook (`PKG_` references in `payment.py`) and `verify_and_settle`. Row-locked (`FOR UPDATE`); already paid = no-op; the Paystack amount must equal `total_kobo` exactly (int, not bool/None/str/float) or the order is NOT paid and `payment_failure_reason` records it | Mirrors `booking_payment`: the rules cannot drift between the two entry points |
| **State**: `pending_payment` -> `active` (paid) per design section 4; `expired` by the sweep. The prompt's "paid" is `payment_status = paid` (`status` becomes `active`). `completed` and `cancelled` are allowed by the CHECK but nothing sets them yet | DB checks: an `active`/`completed` order is paid; `payment_status = paid` iff `paid_at` and `paid_kobo` are set |
| **Money after expiry** is recorded (`payment_status paid`) and flagged `refund_required` (`paid_after_expiry` / `paid_after_cancellation`); the order is NOT reinstated; **nothing is refunded, credited or queued** | The owner's rule for this slice; the refund queue is a later slice. (Bookings reinstate a late payment when the visit is far enough away; an order has no such time-critical visit yet, so the design's "refund queue" rule is followed) |
| **A failed charge** only records the reason; the order stays payable until its window closes | Paystack lets the person try the same link again; cancelling (as bookings do) would strand a retry |
| **Pay link** reuses the booking pattern: Paystack is asked first (a late webhook settles the order instead of offering a second link), one reference per order (`PKG_<code>_<patient>`), a stored link is handed back, an advisory lock gives `payment_link_in_progress`, `channels` honoured when a new link is made | Paystack charges a reference once, so two links can never charge twice |
| **Pay terms snapshot** (`pay_terms`): the platform cut (`100 - booking_policies.caregiver_visit_share_percent`), the weights (`care_package_pay_weights`, seeded 1.0 per kind) and each provider unit's monthly pay computed by the pure `care_package_pay.split_month` (floor each share, remainder to the platform); add-on visits `floor(price x (100 - cut) / 100)`. All the worked examples of design section 8 are tests | Later edits of the cut or a weight reach new orders only. Rejected: storing per-slot rows now (slots are slice 4); the order carries the numbers they will copy |
| **Plan snapshot** (`plan_snapshot`: name, `provider_slots`, `monthly_visits`) on the order | The composition is data that changes with a migration; staffing must build from what was sold |
| **Conditions** stored Fernet-encrypted (`condition_codes_encrypted`, like `bookings.condition_encrypted`); the owner reads them back, the admin read omits them | Health data; least privilege until staffing needs it |
| **Admin read** uses `bookings.read` (no new permission, so no RBAC migration) | The same people who read bookings; the matrix is in `test_admin_rbac.py` |
| **New settings** `CARE_PACKAGE_PAYMENT_WINDOW_HOURS` (24) in both env examples | The design listed it for this slice |
| **Expiry sweep** `expire_unpaid_orders`, worker cron every five minutes (`expire_unpaid_orders_job`), row lock `SKIP LOCKED`, re-checked under the lock | Same shape as `expire_unpaid_bookings` |
| `starts_on` defaults to tomorrow (Lagos), at most 60 days ahead; `ends_on` = `starts_on` + term months - 1 day | A start date is needed by staffing; the default can be wrong if the patient pays late (follow-up) |

## What's involved
| Area | Where |
|---|---|
| Migration | `app/alembic/versions/0042_care_package_orders.py` (`down_revision` = `0041_recurring_visits`, the develop head when written; the lead re-points it if another migration merges first) |
| Models | `app/db/models/care_package_order.py` (`CarePackageOrder`, `CarePackagePayWeight`); `app/tests/conftest.py` re-seeds the weights after each test's TRUNCATE |
| Services | `app/services/care_package_orders.py` (create, snapshot, reads, views), `care_package_payment.py` (settle, verify, link, expiry), `care_package_pay.py` (pure pay split) |
| API | `app/api/v1/endpoints/packages.py` (5 patient routes), `admin_package_orders.py` (2 admin reads), webhook branch for `PKG_` in `payment.py`, cron in `app/worker.py` |
| Schemas | `app/schemas/care_package.py` |
| Config | `CARE_PACKAGE_PAYMENT_WINDOW_HOURS` in `app/core/config.py`, `.env.example`, `deploy/env.example` |
| Docs | design doc (sections 3.2, 10, 12 marked), the checklist, `docs/fe-integration-guide-patient-care-package-orders.md`, its captures `docs/fe-captures/patient-care-package-orders/` (recorded by `scripts/capture_care_package_orders.py`, checked in CI) |

## Verification
Local, fast checks only (CI runs the full suite): `ruff check --select E9,F63,F7,F82`, `scripts.ci_smoke` (one head `0042`), `render_fe_guide --check`, and the files touched: `test_care_package_pay.py` (31), `test_care_package_orders.py` (39), `test_care_package_payment.py` (38), `test_care_package_orders_migration.py`, `test_migrations.py` (models match the migration), `test_admin_rbac.py`, `test_worker.py`, `test_staging_env_example.py`, `test_settings_env_file.py`, `test_care_package_catalogue.py`, `test_response_shapes.py` (golden unchanged: no existing response shape changed). Each money rule has a test: client price/patient/plan/status refused; live-catalogue re-pricing; stale `expected_total_kobo`; snapshot immutable under catalogue, weight and cut edits; idempotent replay, reused key, key per patient, two requests racing on one key; replayed webhook changes nothing (state and `updated_at` identical); six simultaneous callbacks and webhook-plus-verify race pay once; settlement blocks on the row lock; every wrong amount type; amount checked against the snapshot not the live price; money after expiry flagged, no refund/wallet rows; expiry vs payment race and `SKIP LOCKED`; pay-link never makes a second reference; another patient's order unreadable, unpayable, unverifiable.

**Not verified:** a real Paystack payment (the captures and tests use a fake); the worker cron in a running worker; staging; any app.

## Operate / roll back
- Config: `CARE_PACKAGE_PAYMENT_WINDOW_HOURS` (hours an unpaid order stays payable). Weights are rows in `care_package_pay_weights` (an admin edit comes with the admin catalogue slice; until then edit with SQL and an audit note).
- Support: `GET /admin/packages/orders?refund_required=true` lists orders that took money they could not accept; `?payment_status=pending` with a `payment_failure_reason` is an amount mismatch to review.
- Roll back: revert the PR. `alembic downgrade -1` drops both tables, which **deletes every order and so the record of what patients paid for packages**: only do it before any real order exists, or export `care_package_orders` first. The webhook `PKG_` branch is inert without the table's rows.

## Follow-ups
- **Account erasure**: a patient with a paid or pending order can still delete their account (orders keep the address; no erasure hook, no guard). Needs a rule with the owner before the first real order.
- Refund / credit for `refund_required` orders and cancel (slice 8); renewal (7); staffing and slots (4); visits (5); the pay weights' admin edit (slice 2).
- Default `starts_on` of tomorrow can already have passed when a patient pays late in the window: staffing (slice 4) should decide whether the term starts at payment.
- A patient can create many unpaid orders (no rate limit on `POST /packages/orders`); they expire, but add a limit if abused.
- Patient app checkout screens (monorepo), admin console screens.
- The lead re-points `down_revision` if another migration merges before this one.
