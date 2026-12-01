# SOP: care package staffing, admin side (slice 4b): queue, labels, skill-checked assignment, refund guard

| | |
|---|---|
| **What shipped** | The admin can see and fill care package slots: (1) `package` (order code and slot) on the admin booking list, the unmatched queue and the booking detail; (2) `GET /admin/packages/staffing-queue`, every slot of a paid running order that needs a caregiver, most urgent first; (3) the existing assign / reassign actions refuse a caregiver who lacks the slot's skill; (4) the admin order detail gains `staffed_months` and `refund_needs_finance_review`; (5) the drop-out of a caregiver from a child is covered by tests. **No migration.** Branch `feature/care-package-staffing-admin`, stacked on `feature/care-package-staffing` (slice 4a, [SOP](2026-12-01-care-package-staffing.md)); the PR targets 4a's branch until the lead retargets it. Design: [care packages](../plans/2026-11-30-care-packages.md) sections 4, 7, 9, 11, 16 |
| **Why** | After 4a a slot nobody accepts lands in the existing unmatched queue with nothing saying what it is, a nurse slot could be given to someone who is not a nurse by an admin pick, and nothing warned Finance that an order had staffed months. The booking-level refund guard itself already shipped in 4a (an Opus review finding on that PR: a child must never reach the booking refund paths), so this slice adds the order-level warning |
| **Status** | Backend tested on a scratch Postgres (files below), captured live against the running API ([FE guide](../fe-integration-guide-patient-care-package-staffing.md) section 6, local fake Paystack, simulated dispatch clock). Not run on staging, no console screens |

## How, and the decisions that matter
| Decision | Why / alternative rejected |
|---|---|
| **Labels are one query per page**: `care_package_staffing.package_labels(db, bookings)` maps the bookings that are children to `{order_id, order_code, slot_id, month_index, months_total, provider_kind, ordinal, slot_status, label}`; ordinary bookings are absent (`package: null`) | A per-row lookup would add a query per queue row. A new nullable key on the three admin booking shapes; `test_response_shapes` golden is unchanged (it does not cover these) |
| **The staffing queue is its own read**, not a filter on the booking queue: it lists SLOTS (`unfilled`, `replacing`, `open`) of orders that are `active` and `paid`, ordered `unfilled`, `replacing`, `open`, then soonest first visit. `waiting_minutes` counts from `dispatch_started_at`. Router `app/api/v1/endpoints/admin_package_staffing.py`, prefix `/admin/packages/staffing-queue` (the orders router's `/{order_id}` would have swallowed a `staffing-queue` path) | Gives the console one worklist across orders and shows `replacing`, which the booking unmatched queue does not (a replacement still being offered is not "unmatched"). Needs `bookings.read` like the order reads (matrix row added to `test_admin_rbac.py`); the patient is masked without `people.pii` |
| **No new assign route.** The existing `POST /admin/bookings/{booking_id}/assign` (and reassign) take the slot's `booking_id`; they refuse a package child's caregiver who lacks the skill (`caregiver` for a carer slot, `nurse` for a nurse slot), forced or not, `409` with a plain string `detail` | The task asked for the existing action to accept a matching provider. The planned slot-keyed route (design section 10) adds a second way to do the same thing. Skill is checked for package children only: an ordinary booking's assignment has never checked a skill and is unchanged (pre-existing; not touched) |
| **Refund guard, in two layers.** Booking level (shipped in 4a): flag, refund row, staff refund, late-cancel credit and admin cancel-with-refund all skip or refuse a child. Order level (this slice): the admin order detail reports `staffed_months` (months in which a slot was ever filled or is done: judged on `filled_at`, so a drop-out or a cancel never makes a worked month disappear; an Opus review finding, tested) and `refund_needs_finance_review` | There is no order refund endpoint until slice 8, so today the order flag is information for the console and the contract that slice 8's refund must read (a staffed month is consumed, design section 11). Rejected: a hard block in code with nothing to block |
| **Drop-out guard**: a caregiver cancelling a child reopens the booking for a replacement through the existing series drop-out (never a cancel plus refund); the slot is `replacing` and shows in the staffing queue; the dropped-out caregiver is never re-offered that child. A test pins: status back to `pending`, no `refund_required`, no `Refund` row, replacement accepted, order untouched | The 4a guards make the cancel/refund branches inert for children; this proves the drop-out path end to end |

## What's involved
| Area | Where |
|---|---|
| Services | `app/services/admin_package_staffing.py` (queue), `care_package_staffing.py` (`package_labels`, `lacks_skill`, `staffed_months`), `admin_bookings.py` (`package` on list, unmatched, detail; the assign/reassign guard), `care_package_orders.admin_detail` |
| API | `GET /admin/packages/staffing-queue` (new); `package` on `GET /admin/bookings`, `/admin/bookings/unmatched`, `/admin/bookings/{id}`; `staffed_months` and `refund_needs_finance_review` on `GET /admin/packages/orders/{id}` |
| Schemas | `PackageLabelOut` and `package` in `app/schemas/admin_booking.py`; `StaffingQueueItem/Out` and the two detail fields in `app/schemas/care_package.py` |
| Docs | this SOP, the checklist, [FE guide](../fe-integration-guide-patient-care-package-staffing.md) section 6 with captures 018 to 026 (`scripts/capture_care_package_staffing.py`), the orders captures re-recorded |

## Verification
Local, fast checks only: `ruff check --select E9,F63,F7,F82`, `scripts.ci_smoke`, `render_fe_guide --check` for both package guides, and the touched files: `test_care_package_staffing_admin.py` (8), `test_care_package_staffing.py` (31, including the 4a assign tests under the new skill rule), `test_admin_bookings.py`, `test_admin_rbac.py`, `test_response_shapes.py`, `test_care_package_orders.py`. The new tests prove: the label on the unmatched queue, list and detail (null for an ordinary booking), the queue's order, filters, paging, masking and 403 for a role without `bookings.read`, `replacing` in the queue, the wrong-skill refusal on assign (offer and forced) and reassign for carer and nurse slots, an ordinary booking untouched, a drop-out with no refund and a replacement, and the staffed-month flag.

**Not verified:** a real device or console screen; the queue under real load; a real worker dispatch (the tick was run in-process).

## Operate / roll back
No config, no migration. Revert the PR to remove the endpoint and the labels; 4a is unaffected. The skill rule can only stop an assignment, never create one.

## Follow-ups
- A slot-keyed assign route (`POST /admin/packages/orders/{id}/slots/{slot_id}/assign`, design section 10) and the admin order cancel are not built (slice 8); the console uses the booking assign with the slot's `booking_id`.
- The order-level refund (slice 8) must read `refund_needs_finance_review` / `staffed_months` and require a Finance approval; nothing enforces it until that endpoint exists.
- Ordinary-booking assignment still does not check a caregiver's skill (pre-existing); decide whether the same rule belongs there.
- Admin console screens (the queue, the label on the unmatched screen).
