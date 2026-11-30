# SOP: "Live-in" booking length (a configurable 24-hour choice)

| | |
|---|---|
| **What shipped** | One extra, configurable booking length, **Live-in = `LIVE_IN_MINUTES` (default 1440 = 24 hours)**. Every bookable service accepts it even above its catalogue maximum; it is priced by the ordinary pricing rule; `GET /booking/services` now carries `live_in_minutes`. Branch `feature/live-in-duration`, PR to `develop`. **No migration.** |
| **Why** | The owner wants "Live-in" under Duration in the patient app. Their real answer (length per day, a day or week price, payout) is not in yet, so this is a **placeholder that is safe to change**: the length is one setting, and the price is derived from the normal rate (base fee per hour x the service multiplier x 24 hours, then surge, discount and platform fee) so no new number was invented. |
| **Status** | Tests only, against a scratch Postgres (named files below). Not run on staging. |

## How
| # | Decision | Rejected / why |
|---|---|---|
| 1 | New setting `Settings.LIVE_IN_MINUTES` (`app/core/config.py`, both env example files). `0` turns it off. Changing it is an env-file edit and a redeploy: **no code change, no migration**. | A `service_catalog` column or a `booking_settings` field: the catalogue has no spare field and the lead asked for no migration unless unavoidable; an admin-editable column is the follow-up if the owner wants to change it from the console. |
| 2 | `service_catalog.live_in_minutes()` and `duration_allowed()` (`app/services/service_catalog.py`): the length is allowed when it is the live-in length, **or** the ordinary min / step / max rule holds. So the catalogue maximum is not raised: only this one value is let through above it. Preview, create, and the reschedule check (`booking_reschedule.py`, which re-checks the stored length) all use `check_duration`, so they accept it together. | Raising `max_minutes`: it would also open every length between the old maximum and 24 h. |
| 3 | `422 invalid_duration` lists the live-in length at the end of `allowed_minutes` (when it is not already inside the ordinary list). | |
| 4 | `GET /booking/services` adds `live_in_minutes` (int, or `null` when switched off) to each service. Additive: old apps ignore it. The OpenAPI snapshot in the monorepo is regenerated from it. | A separate endpoint: one more call for one number. |
| 5 | **Price override: not built.** The price is only ever the derived one. A fixed day rate would be a pricing change (money path); build it when the owner gives the number. | |

## Long-visit audit (what assumed "a few hours", read in code and tested where noted)
| Path | Result |
|---|---|
| Price, `scheduled_end_date`, Paystack amount | Duration-agnostic: end = start + minutes, amount = the previewed total (**tested**, 1440 minutes). |
| Chat closing 24 h after the visit, typed/voice note windows, care-plan access | All measured from `actual_end_time`, else `scheduled_end_date` (`visit_windows.ended_at`), so a 24-hour stay closes 24 h after it ENDS, not after it starts (**tested**). |
| Earnings short-visit rule | Proportional to the booked minutes (`earnings.py`): fine. |
| Cancellation and no-show timing, "on my way" window, dropout, dispatch offers | Measured from `scheduled_date` (the start) only: fine for a long stay. |
| Reschedule | Re-checks the stored length with `check_duration`: a live-in booking can be moved (the new time is priced for 1440 minutes). |
| **Not checked / not handled** | No caregiver-overlap check exists anywhere (a caregiver can accept two overlapping bookings, long or short); no rest-hours, sleep-time or overnight rules; the caregiver app's visit screens were not looked at with a 24-hour visit; the WhatsApp booking flow lists lengths from the catalogue and does not offer live-in. Payout for a day-long stay uses the same percentages. |

## What's involved
`app/core/config.py`, `.env.example`, `deploy/env.example`, `app/services/service_catalog.py`, `app/schemas/service_catalog.py`, `app/api/v1/endpoints/booking.py` (`list_bookable_services`), tests `app/tests/test_live_in_duration.py` (new), `test_service_catalogue.py` and `test_booking_minutes.py` (two expectations updated), capture `app/tests/test_capture_live_in.py` and `docs/fe-captures/live-in/`, [FE guide](../fe-integration-guide-patient-live-in.md).

## Verification
`pytest` on a scratch Postgres, named files: `test_live_in_duration`, `test_staging_env_example`, `test_service_catalogue`, `test_booking_minutes`, `test_chat_and_notes_windows`: all pass; `ruff check --select E9,F63,F7,F82 app` clean. CI runs the full suite.

## Operate / roll back
Change the length: set `LIVE_IN_MINUTES` in the stack's env file (`./scripts/env.sh decrypt <env>`, edit, re-encrypt) and redeploy. Switch it off: `LIVE_IN_MINUTES=0`. Roll back by reverting the PR (the field is additive, nothing is stored).

## Follow-ups
- Owner's real answer: length per day, day or week price (then a flat day rate or a `service_catalog` column editable in the admin), caregiver payout, rest rules.
- A console control for the length (needs a column and a migration).
- Offer live-in in the WhatsApp flow; look at the caregiver app with a 24-hour visit.
