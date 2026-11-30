# SOP: Recurring visits (one booking, one caregiver, many scheduled visit days)

| | |
|---|---|
| **What shipped** | A booking can now be a **series**: `bookings.recurrence` (the recipe) plus `booking_visit_days` (one row per visit day). One caregiver accepts the whole series once; the caregiver's on-my-way / arrived / start / complete act on the **current day**; the series closes after its last day and credits **one** earning. Internal service function only (`recurring_visits.create_recurring_booking`), **no public package API**. Migration `0041_recurring_visits`. Branch `feature/recurring-visits`, PR to `develop`. Design: [`docs/plans/2026-11-30-recurring-visits.md`](../plans/2026-11-30-recurring-visits.md). |
| **Why** | Slice 4a-pre of the care-packages build (design section 7a, PR #97): a package slot (a carer or nurse for a month) must be ONE booking, or a month is 30 bookings with 30 dispatches, 30 chat threads and a different caregiver a day. The booking model had one window, one status, one visit code and one completion. |
| **Status** | Backend tested on a scratch Postgres (files below). Not run on staging, not run from the apps on a device. The real monthly schedule of a slot is **not confirmed by the owner**; the model works for any pattern. |

## How (the model in six lines)
1. `bookings.recurrence` jsonb, NULL for every ordinary booking: `{pattern: daily | weekdays | per_week | dates, start_date, end_date, start_local, minutes_per_day, tz, weekdays? visits_per_week? dates?, visit_days}`. `visit_days.expand` turns it into day windows; `normalise` stores it with the real first/last day and the count.
2. `booking_visit_days` rows (`day_index`, window, status `scheduled | in_progress | completed | missed | cancelled`, `caregiver_id` of whoever started it, the day's visit code, on-my-way / arrived / start / end stamps).
3. **The booking row mirrors the current day** (the first day not finished): `status`, `scheduled_date`/`scheduled_end_date`, `on_my_way_*`, `arrived_at`, `actual_*`, visit-code columns. Every existing reader (arrival window, visit-code check, notes, care plans, push, home, patient visit-code read) therefore sees an ordinary single visit and was not rewritten.
4. Accept (or an admin assign) once for the whole series; `visit_day` on an action is a staleness guard (`409 visit_day_not_current`), never a way to pick another day. A series `start` is time-gated (`visit_day_not_started_yet`), an ordinary one is not.
5. Close = no open day left: at least one completed -> booking `completed` and `credit_visit` once (held on short **attendance**, or when the series changed hands); none completed -> booking `cancelled` (`series_not_attended`), no earning, no refund flag.
6. Missed day: an ARQ cron (`visit_day_sweep_job`, every 10 minutes) marks a `scheduled` day `missed` an hour after it ended. Caregiver drop-out of a series reopens the **remaining** days for a replacement (never the same person again).

Key decisions and rejected alternatives: the mirror rather than teaching every reader about days (a dozen readers, money paths among them); one earning at close because `uq_caregiver_transactions_booking_type` allows one per booking (a per-day money rule goes into the no-op `earnings.on_visit_day_completed`, for the packages slice); `scheduled_date` is the **current** day, not the first (the design doc's first-day idea would have shown a month-old window to every reader); series reschedule and patient cancel are refused, not half-supported.

## What's involved
| Area | Where |
|---|---|
| Migration, models | `app/alembic/versions/0041_recurring_visits.py`, `app/db/models/visit_day.py`, `Booking.recurrence` in `app/db/models/booking.py` |
| Service | `app/services/visit_days.py` (recipe, mirror, complete, close, sweep, drop-out), `app/services/recurring_visits.py` (creator) |
| Hooks in existing code | `app/services/booking.py` (`handle_booking_action`: accept, `pre_action`, `record_flow`, `complete_day`, series branch of `apply_caregiver_dropout`), `earnings.py` (`on_visit_day_completed`, series hold in `credit_visit`), `notification_service.py` (`day_key`), `visit_windows.py` (`can_start_note`), `offline_entries.py` (late sync judged against the day rows for a series), `booking_reschedule.py` (refusal), `patient_booking_cancel.py` (refusal), `admin_bookings.py` (detail, cancel, correct_status, assign), `caregiver_home.py`, `worker.py`, `config.py` (`VISIT_DAY_MISSED_GRACE_MINUTES`) |
| API | `POST /booking/caregiver/action/{id}` gains optional `visit_day`; booking views gain `recurrence` and `visit_day`; home visits and offers gain `recurrence` (and `visit_day`); admin booking detail gains `recurrence` and `visit_days`. All additive, null for an ordinary booking. [FE guide](../fe-integration-guide-recurring-visits.md) |

## Verification
`app/tests/test_recurring_visits.py` (53 tests: recipe expansion and refusals, create, accept, a whole day, last-day close and the one earning, stale day, start gate, missed sweep, attendance thresholds incl. exactly 50 %, short day, drop-out and replacement with the changed-hands hold, unstaffed tail, admin detail/cancel/correct/assign, home, chat and note windows, reschedule and patient-cancel refusals) and `test_recurring_visits_migration.py` (chain, one head, checks, downgrade and re-upgrade). **Unchanged behaviour for ordinary bookings** is proved by running these existing files unchanged, all green: `test_booking_reschedule`, `test_booking_reschedule_fixes`, `test_caregiver_arrived_earning`, `test_caregiver_earnings`, `test_chat_and_notes_windows`, `test_dispatch`, `test_dispatch_push`, `test_dropout_redispatch`, `test_caregiver_cancel_window`, `test_caregiver_home`, `test_visit_lifecycle`, `test_visit_rules`, `test_patient_booking_cancel`, `test_admin_bookings`, `test_onmyway_movement`, `test_capture_post_visit_windows`, `test_voice_notes_api`. **Two existing tests were edited, deliberately and only for the new always-null keys:** `test_caregiver_home` (two exact-dict assertions gain `recurrence: None` / `visit_day: None`, the home visit and offer JSON) and the response-shape golden `app/tests/golden/response_shapes.json` (`recurrence` and `visit_day` null on the action response; regenerated with `REGEN_SHAPES=1`, diff is exactly those keys). Nothing else in any named file changed. `ruff check --select E9,F63,F7,F82` clean. CI runs the full suite.

## Operate / roll back
Nothing creates a series yet (no route calls the creator), so the feature is dormant until the packages slice. Migration `0041` points at `0040_specialist_providers` (the head of develop after #93, #95, #97, #98 and #99); it is last in the queue (no test names it as the head). Downgrade drops `booking_visit_days` and `bookings.recurrence` (any series data is lost; ordinary bookings are untouched). Tune the missed-day grace with `VISIT_DAY_MISSED_GRACE_MINUTES` (60).

## Review before merge (money-adjacent state machine)
Accept/assign day initialisation, `complete` (close and the one earning), the attendance and changed-hands holds in `earnings.credit_visit`, the drop-out reopen, and the mirror invariant (a wrong mirror shows the wrong day's code or window).

## Notes across days (checked after care notes #99 merged)
Append-only (`409 entry_is_final`, `client_entry_id` idempotency) is per entry and unchanged. One real gap was found and fixed: the late-sync rule only accepted a `in_progress` / `completed` booking, so a note written on day 1 and synced between days (booking `accepted`) would have been refused; for a series it now checks the day rows (`visit_days.written_during_a_day`). Tests: `test_a_note_written_on_day_one_still_syncs_between_days_and_stays_append_only`, `test_a_late_note_must_be_inside_a_day_this_caregiver_worked`. Notes are not tagged with a day (the server `created_at` and the phone's `client_created_at` place them); a per-day tag is a follow-up. The specialists catalogue rows are not read by the series creator (it takes the service type from its caller; the packages slice validates it).

## Follow-ups
- Series reschedule; admin reinstate of a `missed` day, admin per-day override; patient-facing per-day schedule.
- Per-person earning split for a series that changed hands (needs the unique key relaxed or a per-day earning) and weekly pay: the packages slice, via `earnings.on_visit_day_completed`.
- No notification for a missed day or a series that closes unattended (needs new `booking_events` types); the patient is not told on a mid-series drop-out.
- The missed-task care alert judges only the series' final day; the nurse's post-visit care-plan grace is available after the series closes only.
- The real monthly schedule (owner decision) and the money split (packages slice 3/6).
