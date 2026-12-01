# SOP: a patient moves one visit day of a recurring booking

| | |
|---|---|
| **What shipped** | `GET /booking/{id}/visit-days`, `GET /booking/{id}/visit-days/{day_id}/reschedule-terms` and `POST /booking/{id}/visit-days/{day_id}/reschedule` for the booker of a recurring booking (a series). One visit day moves; the caregiver stays; nothing else changes. Branch `feature/series-reschedule`, PR to `develop`; **no migration**. Owner decision 2026-12-01 ("go with the lead's recommendation"): one day at a time, the same free rules as a single booking. |
| **Why** | Until now a series could not be rescheduled at all (`409 series_not_reschedulable`) and a patient had to phone support to move one visit. Moving the whole series and cancelling it as a whole stay refused (support does those by hand). |
| **Status** | Backend tested on a scratch Postgres (files below). Not run on staging; no device; no series made through a real package order (no public route creates one yet). |

## Rules as built

| Rule | Value | Where |
|---|---|---|
| Who | the booker only (the cancel rule); 403 `not_your_booking` | `series_reschedule._load_booking` |
| Which booking | a series, paid, not cancelled/completed, **with a caregiver** (`series_not_staffed` otherwise) | `_booking_problem` |
| Which day | status `scheduled`; starts MORE than `reschedule_free_hours` (12) from now (exactly 12 h refused) | `_day_problem` |
| Free moves | `reschedule_max_free` (2) **per day**, counted from the day's own chain of reschedule rows (moving back to the old time counts) | `day_chain` |
| New time | different; more than 12 h from now; at most `reschedule_max_days_ahead` (28) days; local START date inside `recurrence.start_date`..`end_date` (a long visit may end after it, like the recipe's own days); no other non-cancelled day of the series on that date or overlapping; the assigned caregiver has no other accepted visit overlapping (their single bookings and other series' open days) | `_new_time_problem`, `_caregiver_busy` |
| Length | kept | `_apply` |
| Picker range | `earliest_new_time` / `latest_new_time` (days list and terms) are the 12 h / 28 day limits narrowed to the booking's dates | `_window_limits` |
| Price | never changes: the response carries the single-reschedule `price` object with paid = new = the series total, difference 0, handling `none` | `_quote` |

## How (decisions and rejected alternatives)

| Decision | Why / alternative rejected |
|---|---|
| **The caregiver stays; no release, no new wave.** They get a notice row (`booking_update`, response `info`) and a push (`booking_visit_day_rescheduled`, booking id only). | The single reschedule releases the caregiver and re-dispatches, which would throw away a month's staffing for one day. The system has no availability calendar, so "can they make it" is a clash check against their own accepted visits, refused with `caregiver_unavailable` (the message never says what the other visit is, and the check runs only at confirm, never in the terms preview, so a patient cannot scan the caregiver's calendar with free reads; a refused confirm costs nothing, so repeated confirms are still a slow probe: a follow-up if a rate limit is wanted). Rejected: release the caregiver for that day only (a day has no caregiver of its own until it starts); ask the caregiver to confirm (a new state and timer). |
| **Open days are renumbered in date order** among their own index slots; finished days keep theirs; the booking mirror is re-pointed (`visit_days.advance`). Two passes through parked indexes because `(booking_id, day_index)` is unique and not deferrable. | `day_index` is "the order of the days" and the mirror is the lowest open one; leaving it unsorted would show the wrong current day. Rejected: only allow moves that keep the order (stops "move Wednesday to Saturday"). The URL uses the day's `id`, which does not change. |
| **No migration: a day's free-move count is the chain of `booking_reschedules` rows that led to its current start** (each row's `old` is the previous row's `new`, walked back without reusing a row and never past the time a row was written). | `booking_reschedules` has no day column. Safe because a series has only day moves (the whole-series move is refused) and one visit per date, so two days cannot hold the same start at once. A `visit_day_id` column on the row (migration `0045`) would remove the cleverness; deliberately not done, see follow-ups. |
| **Per-day limit, not per-booking.** | The owner said "the same free rules as a single booking"; a booking-wide 2 would allow two moves in a whole month of 22 visits. Each day behaves like a single booking. |
| **Price fixed.** | A series (a package slot) is priced when it is ordered and the order owns the money; the per-visit price engine does not apply and has no time input anyway. The response keeps the single-reschedule `price` shape so the app can reuse its quote card. |
| **Earnings untouched.** | The series earns once at close (`visit_days.close_series`); a moved day is not `missed`, so attendance is not hurt. Nothing is credited, voided or held by a move (tested). |
| **A package child booking may be moved.** | The care-packages plan (section 7, "slice-4 audit items") listed reschedule of a child as `409 package_booking` pending a decision; the owner's 2026-12-01 decision is exactly the reschedule of a recurring booking, and package slots are the only series. There is no package link column on `bookings` on develop yet, so nothing here can tell them apart: allowed, noted. If the package order must keep the day plan, add the check in `_booking_problem`. |
| **Unstaffed series refused** (`series_not_staffed`). | Moving the current day while offers are out would change the offer; dispatch is owned by the staffing slice. |
| **While a visit is under way** a move that would change which day is current, or moves that day, is refused (`visit_under_way`); a later day still moves. | The booking mirror describes the day in progress. |
| The whole-series refusal message now points at the day move. | The old text said "cannot be rescheduled yet". Code unchanged (`series_not_reschedulable`). |
| Idempotent: same `request_id` replays while the day is still where that move put it (after a later move of the same day the id is `request_id_reused`); the same target time for a day already moved there replays; a replay tells the caregiver nothing again. | Same as the single reschedule. |

## What's involved

- `app/services/series_reschedule.py` (new), `app/schemas/series_reschedule.py` (new), `app/api/v1/endpoints/booking_series.py` (new, three routes), `app/api/v1/api.py` (one include).
- `app/services/booking_reschedule.py` (message of the whole-series refusal only).
- Reused unchanged: `visit_days` (days_of, current_day, advance), `booking_reschedule` (Quote, naive_utc, REQUEST_ID_MAX), `patient_booking_cancel` (is_booker, error type), `BookingReschedule` rows as the audit and the idempotency key.
- Docs: [FE guide](../fe-integration-guide-patient-series-reschedule.md), live captures `docs/fe-captures/series-reschedule/` (+ `recurring-visits/14` re-captured for the new message), checklist section 22.

## Verification

`app/tests/test_series_reschedule.py` (51 tests): the move and what does not move, notice and push (no patient details), the audit row, renumbering and mirror re-pointing, finished days keeping numbers, 12 h and 28 d boundaries, admin settings, per-day limit (and back-to-old-time, and two days swapping times), the series rules (term, one visit per date, overlap, spill past the last date, cancelled day), caregiver clashes (single visit, other series, touching ends fine, other caregiver fine), which bookings and days, visit under way, price guard, idempotency, whole-series refusal, HTTP shapes and errors. Neighbours run green: `test_recurring_visits`, `test_response_shapes`, `test_admin_rbac` (route matrix includes the new routes). Captures by `test_capture_series_reschedule.py` (`CAPTURE_SERIES_RESCHEDULE=1`). `ruff check --select E9,F63,F7,F82` clean. CI runs the full suite.

## Operate / roll back

Deploy: nothing to migrate. Settings are the single reschedule's (`PATCH /admin/booking-policy`: `reschedule_free_hours`, `reschedule_max_free`, `reschedule_max_days_ahead`): a change applies to day moves too. Roll back: revert the PR; moved days keep their new times; the app that ignores the new routes keeps working.

## Follow-ups

- Admin console: label a series' reschedule rows as day moves (the row has no day id); admin-made day move; admin move of the whole series.
- A `visit_day_id` on `booking_reschedules` (and per-day count) if the chain walk is ever in the way.
- The caregiver app must open the job (not the offer) for a `booking_update` + `info` notice when the booking still has their id (see the FE guide section 3); the new push type.
- Patient notice of a day moved by an admin.
- The package order may need to veto day moves outside its own plan once a package link exists on `bookings`.
- The caregiver's real availability (working hours) when the system gets a calendar.

## Review (Opus, diff only, round 1)
No high-severity defect. Fixed: two moves racing onto one caregiver's calendar (the caregiver row is now locked after the booking row, before the clash check); a move of a later day cleared a visit-code lockout (the mirror is re-pointed only when the current day can change); `latest_new_time` is clamped to the booking's dates; the last-date rule tests the START date; the replay promise is stated as "while the day is still where that move put it". Also from the commit security review: the caregiver-clash check is not run in the terms preview (calendar-scanning oracle). Residual: a refused confirm costs nothing, so repeated confirms still probe slowly; a concurrent caregiver accept of a single booking is not serialised against a move (accept has no overlap check at all).
