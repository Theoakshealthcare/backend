# SOP: caregiver visit start on booking views, and the sibling slot off New Request (2026-12-03)

| | |
|---|---|
| **What shipped** | The two Medium backend findings of the caregiver simulator pass 2 (monorepo `docs/sop/2026-12-03-sim-pass-2-caregiver.md`, rows M-1 and M-2). Branch `fix/caregiver-clockout-and-sibling-slot` (base `develop` `c5e4a35`), one PR. No migration (head stays `0053`). |
| **Why** | **M-2 (pay-adjacent):** no booking read returned `actual_start_time`, so after an app reload the carer's clock-out dialog had no timer and skipped the warning "your pay is held for Finance review" for a short visit. The server still held the pay, so a carer could clock out early without being told. **M-1:** after a carer took one slot of a care package, the other slot (which accept refuses) still showed in Bookings > New Request and in Notifications; CG-N (#118) had filtered only `GET /caregiver/home`. |
| **FE guide** | [`docs/fe-integration-guide-sim-pass-2-caregiver.md`](../fe-integration-guide-sim-pass-2-caregiver.md), every body rendered from `docs/fe-captures/sim-pass-2-caregiver/` (live run, `scripts/capture_sim_pass_2_caregiver.py`); trap 13 added to the caregiver guide's section 12. |

## How

**M-2.** Read-only exposure. Nothing about the hold rule, the pay or any state transition changed.

- `visit_days.start_stamps(db, booking)` returns `(booking level, visit_day level)`. These are the columns the short-visit rule reads: the booking's `actual_start_time` for an ordinary booking (`earnings.is_short_visit`), the day row's `actual_start_time` for a series day (`visit_days._is_short_day`).
- **Root cause of a second, hidden bug.** For a series, the booking row's `actual_start_time` keeps the previous day's start after a day completes (`_reset_flow` clears only the on-my-way/arrived stamps). The raw action response already exposed that column, so right after "complete" it showed day 1's start while day 2 was current. The app reads `visit_day.actual_start_time`, then the top level, so it would have timed day 2 from yesterday. The booking-level value is now the **current open day's** start. Once no day is open, it is the column `close_series` sets (the last completed day).
- `attach_visit_start` in `app/api/v1/endpoints/booking.py` adds both values **only for the booking's assigned caregiver**, like `attach_caregiver_earning` and `attach_notes_window`. `enrich_booking_with_details` defaults the top level to null, so patients, admins and offer holders get null, and `visit_day` keeps its "no per-visit stamps" rule for them (the key is absent).
- Wired into all four caregiver views: Job Details, the bookings list, the notification list, and the action response. `BookingResponse` gains the documented field; `CaregiverActionBooking` already had it.
- Rejected: always putting the stamp in `visit_days.summary`, which reaches the family and offer holders (its docstring forbids stamps there); exposing the raw column (the day-2 bug above); a migration to reset the column on day change (that touches state, which is out of scope).

**M-1.** The CG-N condition moved out of the Home comprehension into `care_package_staffing.is_held_slot_sibling(db, booking, caregiver_id)`, a read-only check with no lock and no query for a non-slot booking. Three callers now use it:

| List | Filter |
|---|---|
| `GET /caregiver/home` `open_offers` | as before (now through the helper) |
| `GET /booking/caregiver/bookings?status=new_requests` | drops a held-slot sibling |
| `GET /booking/caregiver/notifications` | drops a held-slot sibling's **unanswered** offer only; answered ones stay as history |

Accept is untouched: `holds_another_slot` (with the order lock) still refuses with `package_slot_already_held`, "You already hold another slot of this care package".

## What's involved

| File | Change |
|---|---|
| `app/services/visit_days.py` | `start_stamps` (new) |
| `app/api/v1/endpoints/booking.py` | `attach_visit_start` (new); null default in `enrich_booking_with_details`; four call sites |
| `app/schemas/booking.py` | `BookingResponse.actual_start_time` with description; `visit_day` description |
| `app/services/care_package_staffing.py` | `is_held_slot_sibling` (new) |
| `app/services/caregiver_home.py` | uses the helper |
| `app/services/booking.py` | `get_caregiver_bookings` (`new_requests`), `get_booking_notifications` filter through the helper |
| `app/tests/test_caregiver_visit_start.py` | new, 5 tests |
| `app/tests/test_care_package_staffing.py` | 1 test (pinned to a Tuesday start) |
| `scripts/capture_sim_pass_2_caregiver.py`, `docs/fe-captures/sim-pass-2-caregiver/` | live captures (24 files) |
| `.github/workflows/ci.yml` | guide `--check` line for the new guide |

## Verification

- Tests written first, and they failed for the right reasons. M-2: the field was missing, and day 2 showed day 1's start in the action response. M-1: the sibling was still in `new_requests`. After the fix, all pass.
- Run locally: the two touched test files, plus a named neighbour set on the same endpoints (`test_caregiver_home`, `test_recurring_visits`, `test_caregiver_arrived_earning`, `test_chat_and_notes_windows`): **186 passed**.
- Also run locally: ruff (CI's rule set), `ci_smoke` (one head `0053`), every guide `--check`, and `security-scan.sh` (Semgrep: 0 blocking, 0 findings in the touched files). CI runs the full suite.
- Live: own uvicorn and scratch DB in `backend-db-1`, fake Paystack. Captured a started series day, a started ordinary booking, day 2 after day 1, the family's view, and both lists after one slot was accepted. SQL reads show that the returned value equals the stored column the hold uses.

## Operate / roll back

No migration, no config. Revert the PR to roll back (the app falls back to the start it saw locally, as before).

## Follow-ups

- Caregiver app: regenerate `packages/api-client` types from this branch, and re-check on the simulator that the clock-out timer and the short-visit warning appear after a reload (not seen live: app behaviour).
- `GET /caregiver/home` `today_visits` does not carry the start. The app reads Job Details for the clock-out, so it is not needed today.
- Pre-existing, not touched: ruff F841 `terms` unused in `visit_days.close_series`.
