# Recurring visits: design addendum (2026-11-30)

Slice **4a-pre** of the care-packages build (section 7a of `2026-11-30-care-packages.md`, PR #97). Goal: one booking, assigned to one caregiver, that holds many scheduled visit days, so a package slot (a carer or nurse for a month) can be ONE child booking. The real monthly schedule is not confirmed by the owner (placeholder: one 4-hour visit a day for 30 days), so the model works for **any** pattern. No public package API here: the booking is created through an internal service function.

## 0. Decisions in one table

| # | Question | Decision |
|---|---|---|
| 1 | Where does a series live? | On `bookings`: `recurrence` (jsonb, NULL for every ordinary booking) plus child rows in `booking_visit_days` (one row per visit day). A booking without `recurrence` has **no day rows** and every code path is the one that exists today. |
| 2 | How do the existing visit actions (on my way, arrived, start, complete) keep working? | **The booking row mirrors the current day.** The booking's `status`, `scheduled_date`, `scheduled_end_date`, `on_my_way_at`, `arrived_at`, `actual_start_time`, `actual_end_time` and visit-code columns always describe the *current day*: the first day that is not finished. So every existing reader (arrival window, notes, care plans, chat, push, caregiver home, admin timeline) sees an ordinary single visit and needs no change. The day rows are the durable record of every day. |
| 3 | What does "accept" mean? | The caregiver accepts the **whole** series, once, with the normal accept action. Nothing is accepted per day. |
| 4 | Money | **One earning per booking, credited when the series closes** (the existing `uq_caregiver_transactions_booking_type` allows exactly one). A per-day completion hook exists (`earnings.on_visit_day_completed`) and credits nothing today; the packages slice decides what it does. |
| 5 | Attendance hold | At close, if attended days are under `short_visit_min_percent` of the scheduled days, the credit is born `held` (same machinery as the short-visit hold). |
| 6 | Series reschedule | **Not in this slice.** Reschedule of a recurring booking is refused: `409 series_not_reschedulable`. (2026-12-01: one visit DAY can now be moved by the patient, see [the SOP](../sop/2026-12-01-series-reschedule.md); moving the whole series stays refused.) |
| 7 | Patient cancel of a series | Refused: `409 series_not_cancellable_by_patient` (a package child's money belongs to the order; slice 8 routes it). Admin cancel works and cancels the open days. |

## 1. Data model (migration `0041_recurring_visits`)

`bookings.recurrence` jsonb, nullable. The *recipe*; the day rows are the truth.

```json
{"pattern": "daily",                       // daily | weekdays | per_week | dates
 "start_date": "2026-12-01", "end_date": "2026-12-30",   // inclusive local dates (Africa/Lagos)
 "start_local": "09:00", "minutes_per_day": 240, "tz": "Africa/Lagos",
 "weekdays": [0, 2, 4],                    // weekdays only: 0 = Monday
 "visits_per_week": 3,                     // per_week only: spread evenly over each 7-day block from start_date
 "dates": ["2026-12-01", "2026-12-04"]}    // dates only: explicit list, start/end derived
```

`expand()` (pure function, `app/services/visit_days.py`) turns it into day windows. `daily` = every date; `weekdays` = dates whose weekday is listed; `per_week` = in each 7-day block counted from `start_date`, `visits_per_week` days at offsets `round(i * 7 / n)`; `dates` = the list. At most `MAX_VISIT_DAYS` (93) days; minutes per day 1 to 1440. `bookings.duration_minutes` = ONE day's minutes (so every rule that reads it still means a visit). `service_fee_kobo` etc. are passed in by the caller (the packages slice sets them).

`booking_visit_days`: `id`, `booking_id` (CASCADE), `day_index` (1-based, unique with the booking), `day_date` (local date), `starts_at`, `ends_at` (naive UTC like every timestamp), `status` (CHECK: `scheduled`, `in_progress`, `completed`, `missed`, `cancelled`), `caregiver_id` (who started the day: needed when a series changes hands), `visit_code_enc` (the day's code, set when the day becomes current), `on_my_way_at`, `on_my_way_distance_m`, `arrived_at`, `actual_start_time`, `actual_end_time`, `created_at`, `updated_at`. Index on `(booking_id, status)`.

## 2. How the booking relates to its days

The **current day** is the lowest `day_index` whose status is `scheduled` or `in_progress`. `visit_days.sync_mirror` copies its window onto the booking (`scheduled_date`, `scheduled_end_date`) and, when the current day changes, clears the per-visit columns (`on_my_way_*`, `arrived_at`) and issues the day's visit code onto `visit_code_enc` (counters reset). The span of the whole series stays readable from `recurrence.start_date` / `end_date` and from the day rows.

| Moment | Booking `status` | Current day | Day status |
|---|---|---|---|
| created (paid), dispatching | `pending` | day 1 | `scheduled` |
| a caregiver accepts or an admin assigns | `accepted` | day 1 | `scheduled`, code issued |
| "on my way" (inside the existing window before the day's start) | `en_route` | same | `scheduled`, `on_my_way_at` set |
| "arrived" (existing 60-minute rule, measured from the day's start) | `en_route` / `accepted` | same | `arrived_at` set |
| "start" with the day's code | `in_progress` | same | `in_progress`, `actual_start_time`, `caregiver_id` |
| "complete", more days remain | `accepted` | next open day | `completed`; the booking's `actual_start_time`/`actual_end_time` keep that day's, so "a visit happened" stays true for admin and refund readers |
| "complete", it was the last open day | `completed` | none | `completed` + the series closes (section 4) |
| day not started `VISIT_DAY_MISSED_GRACE_MINUTES` (60) after it ended | `accepted` | next open day | `missed` |

Actions take an optional `visit_day` (the 1-based `day_index` the app is showing). It is a **staleness guard**: if the series has moved on and that day is no longer the current one the server answers `409 visit_day_not_current` and changes nothing. Omitted, the current day is used. **Start is time-gated for a series only**: not before `ARRIVAL_EARLIEST_MINUTES_BEFORE` before the day's start (`409 visit_day_not_started_yet`), because otherwise a caregiver could burn tomorrow's code today and the attendance count would mean nothing. An ordinary booking keeps its current behaviour (no gate).

## 3. Missed days, drop-out, replacement

* **Missed day**: `visit_days.sweep_missed` (ARQ cron, every 10 minutes) marks a `scheduled` day `missed` once `ends_at + grace` has passed, under the booking lock, then advances the mirror. A day left `in_progress` is NOT auto-missed (the caregiver is on site and forgot to complete): it shows on the admin booking for a person.
* **Caregiver drops out mid-series** (the normal cancel action): refused with `409 visit_day_in_progress` while a day is under way. Otherwise the series is **reopened for a replacement who takes the remaining days**: a `caregiver_dropouts` row (so the same person is never re-offered), `status=pending`, `caregiver_id=NULL`, mirror reset to the next open day, wave dispatch restarts (`renotify`), `dropout_state` stays NULL (the WhatsApp family-choice machine is not used for a series; an unfilled series ends in the admin unmatched queue). Completed days stay completed and keep their `caregiver_id`. Today this applies to a recurring booking of **any channel**; an ordinary app booking still cancels exactly as before.
* **Series changes hands, money**: the credit goes to the caregiver who holds the booking at close. When more than one caregiver completed days, the earning is created `held` with reason `series_changed_hands` for Finance, and `visit_days.completed_days_by_caregiver` gives the per-person split. Splitting the earning per person is the packages slice's job (it needs the unique key `(booking_id, type)` relaxed or a per-day earning); this slice only guarantees nobody is silently shorted or overpaid.
* **No day completed at all**: the series closes `cancelled` with `cancel_reason = series_not_attended`, no earning. It does NOT flag a refund (the order owns the money in packages; slice 8 decides).

## 4. Earnings

* Close = no `scheduled`/`in_progress` day left. If at least one day is `completed`: booking `completed`, `actual_end_time` = the last completed day's end, then `earnings.credit_visit(..., check_short_visit=True)` exactly once, under the same lock and in the same transaction as the last action.
* `credit_visit` already holds a short visit through `is_short_visit(booking)`. For a booking with `recurrence` the same call uses **attendance** instead: a day counts as attended if it was completed and was not itself short (on-site minutes >= `short_visit_min_percent` of `minutes_per_day`); `missed` counts against; `cancelled` days are excluded from the denominator (a cancellation is not the caregiver's fault). Held when `attended * 100 < scheduled * min_percent`, with its own reason text. Precedence of holds: no-show flag, then changed-hands, then attendance.
* **Per-day event**: `earnings.on_visit_day_completed(db, booking, day, now)` is called once per completed day under the booking lock, inside the transaction. It is a deliberate no-op today. The day row (`status=completed`, `actual_end_time`, `caregiver_id`) is the durable fact it can read.
* Pay-per-month timing is therefore unchanged from the design (credited at month end). If the owner wants weekly pay, that is a change inside the hook plus a relaxed unique key, not a change to this model.

## 5. Chat, notes and the other windows

* **Chat** (`chat_window`): open while the booking is not terminal, so open for the whole series; it closes 24 h after the **series** completes (the booking's `actual_end_time` is the last day's end). One thread for the month, by design (a different thread per day was rejected in the packages design).
* **Notes**: a note can start while a day is `in_progress` (booking `in_progress`, unchanged rule) and, new, for the usual grace after **any** day ends: `can_start_note` also accepts an `accepted` recurring booking whose `actual_end_time` (the last finished day) is inside the grace. Reading is unchanged (live statuses). `notes_readable_until` stays null until the series completes.
* **Append-only notes and offline sync (care notes #99):** entries stay final per entry (`409 entry_is_final`) whatever the booking is. The late-sync rule (`offline_entries.late_entry_allowed`) judged a phone-written entry against the booking's own `in_progress` / `completed` status and `actual_start_time`, which for a series describe only the CURRENT day, so a note written on day 1 and synced between days would have been refused. For a recurring booking it now asks the day rows (`visit_days.written_during_a_day`): the entry must fall inside a day THIS caregiver started, or inside the post-visit grace after it (only for authors entitled to the grace).
* **Care plans / vitals / location**: read the booking's status, so they follow the mirror (visit under way means that day). The nurse's post-visit care-plan note grace (`_grace_query`) needs `completed`, so a nurse gets it after the **series** closes only: follow-up.
* **Missed care-task alerts** (`care_alert_missed_tasks`) judge a completed booking over `scheduled_date`..`ended`. Because the booking mirrors the current day, a closed series is judged **once, over its final day's window** only (the earlier days are never evaluated). Left as is (no skip); per-day evaluation is a follow-up.
* **Arrival window / on-my-way / cancel lead**: unchanged code, they read the mirrored `scheduled_date` (the day's start).
* **Matching**: `smart_caregiver_matching` / `LocationService` have **no schedule-conflict test at all** (availability is a flag plus a fresh location), so section 7a item 5 needs no change here.

## 6. What stays exactly as today for ordinary bookings

Every new line is behind `booking.recurrence is not None` (or a lookup of rows that exist only for a series). No existing column changes meaning, no constraint is tightened, and **no existing query is edited**: the caregiver home lists need no change because the booking mirrors the current day. The only visible difference on an ordinary booking is two new keys that are always `null`, `recurrence` and `visit_day`, on the booking views and the action response; the response-shape golden file (`app/tests/golden/response_shapes.json`) was regenerated for exactly those two keys. **Proof**: the existing booking, dispatch, arrival, visit-code, reschedule, earnings, chat/notes and drop-out test files are run unchanged (named in the PR and the SOP), and a new test file asserts a booking created without `recurrence` has no day rows and that `handle_booking_action` produces the same timestamps and earning as before.

## 7. Admin and app surface

* **Admin**: `GET /admin/bookings/{id}` gains `recurrence` (null for an ordinary booking) and `visit_days` (empty list for an ordinary booking); admin cancel cancels the open days; `correct_status` is refused for a series (`Conflict`: use the day actions) because it would bypass the days.
* **Caregiver**: `POST /caregiver/bookings/{id}/action` gains optional `visit_day`; the response booking carries `recurrence` and `visit_day` (the current day: `day_index`, `starts_at`, `ends_at`, `status`, `days_total`, `days_completed`). Home `today_visits` / `upcoming_visits` entries carry the same `visit_day` object (the current day's window and status plus counts; deliberately no caregiver id and no per-visit stamps, because it also reaches the family and a caregiver who only holds an offer); a recurring booking is in `today_visits` exactly when its current day starts before tomorrow (local), else in `upcoming_visits`.
* **Patient**: the visit-code endpoint already returns the booking's current code, which for a series is today's.
* **Creating a series**: `app/services/recurring_visits.create_recurring_booking(db, *, patient_id, service_type, ..., recurrence, money, paid)` flushes the booking and its day rows; the caller commits and calls `dispatch.start_dispatch`. No HTTP route.

## 8. Review needed before merge (money-adjacent state machine)

The accept/assign day init, `complete` (series close and the one earning), the attendance hold and the changed-hands hold in `earnings.py`, the drop-out reopen, and the mirror invariant (a wrong mirror shows the wrong day's code or window). Everything else (admin read, app card, sweeper) is low risk.

## 9. Follow-ups (not in this slice)

Series reschedule; patient-visible per-day schedule screen; admin reinstate of a `missed` day; admin per-day override; per-person earning split and weekly pay; notifications for a missed day (needs new `booking_events` types); per-day missed-task alerts; the nurse's care-plan grace per day.
