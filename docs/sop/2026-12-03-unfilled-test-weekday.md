# SOP: the unfilled-slot tests no longer depend on the weekday they run on (2026-12-03)

| | |
|---|---|
| **What shipped** | A test-only fix: `app/tests/test_care_package_unfilled.py` now starts every order on a **Tuesday**. Branch `fix/unfilled-test-date` from `develop` `450f3e0`, one PR. **No product code changed.** |
| **Why** | `develop` CI went red on 3 Dec (run 47079100759, shard 2/4): `test_the_whole_order_when_every_place_is_empty_refunds_everything_but_the_visits_of_the_started_month` failed with `assert 12 == 14` on `extension_days`. It passed on 2 Dec. Nothing in the money logic had changed; the real calendar had moved. |
| **Root cause** | A time bomb in the test, not a bug in #117. An order with no start date starts **tomorrow**, and the slots visit on **weekdays only**. The test checks out its second (gold) order while `clock` is pinned to `first day + 14`, so that order starts on a day set by the real date: on 3 Dec it started on Saturday 19 Dec. The slot's first visit then moves to Monday 21 Dec (`create_month` builds the recipe, `visit_days` drops the weekend), `lost_days` counts from the first visit day, and the carers lost 12 days, not 14. Counting from the first visit day is the intended rule (nothing was lost on a weekend with no visit). |

## What else the weekday leaked into

Fixing only the failing line would have left the file red on other days. The same leak sits in every test that takes the start from the
real clock:

| Real start weekday | Effect in this file |
|---|---|
| Saturday or Sunday | First visit moves to Monday: counts from the first visit day are 1 or 2 short; the refund option (14 days after the first visit) has not opened at `starts_on + 14`. |
| a start such that sold last day + 5 is a weekend | `test_the_term_is_extended_by_the_unstaffed_days...` expects the recipe `end_date` to move by 5, but a weekend end is cut back to the Friday. |

The suite had been passing only because the real start happened to be a weekday that avoids both. It would have gone red again on
the next Friday and Saturday runs.

## How

`paid_order` in this file is now a thin wrapper over the shared one (`test_care_package_staffing.paid_order`) that sends
`starts_on = next_tuesday()`: the first Tuesday from tomorrow, by whatever "today" is then (the real one, or the one `clock` has
pinned, so a second order made under a pin still starts after the pinned day). `gold()` goes through it too.

| Decision | Why |
|---|---|
| Pin the **weekday**, not the calendar date | An absolute date (say 8 Dec 2026) would pass today and fail once the real date passes it (the start must be within 60 days of today). The weekday is the only thing that moved the numbers. |
| **Tuesday**, not Monday | A Monday start makes the sold last day a Tuesday; the 5 make-up days then end on a Sunday and the recipe is cut to Friday, failing the extension test. Tuesday keeps the first visit on the start day and the last day plus five on a weekday. |
| Fix it in one wrapper, not per test | 21 calls create orders; any new test in this file gets the safe start by default. A test that needs another start can pass `starts_on`. |

## Verification

| Check | Result |
|---|---|
| Reproduced on `develop` before the change (real date 3 Dec) | `assert 12 == 14`, the exact CI failure; a debug print showed the gold order's `starts_on` 2026-12-19 (Saturday) and its first visit 2026-12-21 (Monday) |
| `app/tests/test_care_package_unfilled.py` after the change | **29 passed** (scratch DB in `backend-db-1`, dropped afterwards) |
| Ruff, CI's selection (`E9,F63,F7,F82`) | clean |
| Everything else | left to CI (house rule) |

## Not covered / follow-ups

- Other test files that build orders from the real clock (`test_care_package_staffing`, `_cancel`, `_renewal`, ...) were not audited; they passed on 3 Dec, but a weekday-sensitive one would fail the same way on another day. Worth a sweep for `paid_order` / `checkout` calls that assert dates.
- The calendar (month length) can still move the numbers of the 3-month tests; none failed.

## Operate / roll back

Tests only; nothing to deploy. Revert the squash commit to roll back.
