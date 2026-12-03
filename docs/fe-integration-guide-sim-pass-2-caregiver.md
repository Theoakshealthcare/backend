# FE integration guide: caregiver simulator pass 2, backend fixes (2026-12-03)

| | |
|---|---|
| **Backend work package** | branch `fix/caregiver-clockout-and-sibling-slot`; no migration (head stays `0053`) |
| **Audience** | `apps/caregiver` (clock-out dialog, Bookings > New Request, Notifications). No change for `apps/patient` or `apps/admin`. |
| **Base URL** | `http://127.0.0.1:8071` for the local run; every path starts with `/api/v1` |
| **Source of truth** | Every status, field and error below was **copied from a real response** captured by `scripts/capture_sim_pass_2_caregiver.py` against the running API on a scratch database (people registered, onboarded and approved through the endpoints; the care package and the ordinary booking created and paid through the real endpoints against a local fake Paystack, settled by a signed webhook). Files: [`docs/fe-captures/sim-pass-2-caregiver/`](fe-captures/sim-pass-2-caregiver/). Steps that are SQL, not API calls, are labelled where they appear. |

All data is placeholder (`example.com`, "Placeholder Carer One", fake phones). The visit codes in the start requests are replaced by
a placeholder. Timestamps are **naive UTC with no `Z`**: append `Z` before parsing (the app's `parseBackendDate` does).

## 1. M-2: when the visit really started, `actual_start_time`

**What it is.** The moment the carer entered the visit code (UTC). The clock-out dialog times the visit from it and decides from it
whether to warn "your pay is held for Finance review" before a short visit. Until now no booking read returned it, so after an app
reload (or a visit started on another phone) the dialog had no timer and skipped the warning, while the server still held the pay.
The value is the one the server's short-visit hold is judged from: an ordinary booking's own start, a series day's own start.

**Where.** Every caregiver view of her own booking:

| Endpoint | Where |
|---|---|
| `GET /booking/booking/{id}` (Job Details) | top level, and `visit_day.actual_start_time` for a series |
| `GET /booking/caregiver/bookings` (any `status`) | each item, same two places |
| `GET /booking/caregiver/notifications` | each item's `booking`, same two places |
| `POST /booking/caregiver/action/{id}` (start, complete, ...) | `booking`, same two places |

**Nesting and null rules (read these).**

- **Top level** `actual_start_time` is **always present** on these responses. It is **null** before the start, for the family, for an
  admin, and for a carer who only holds the offer.
- **`visit_day.actual_start_time`** (a series only) is present **only on the assigned carer's own views**. On the family's view
  and on an offer, the key is **absent** from `visit_day` (not null). `visit_day` itself is null for an ordinary booking.
- **A series: both values are the CURRENT visit day's start.** When a day is completed the series moves to the next day and both go
  back to **null** until that day is started. Before this fix the action response carried the **previous day's** start at the top
  level in that moment (the booking row keeps it; see the SQL capture `017`): never time a visit from a start older than the
  current day's window.
- The app's `serverVisitStart` (reads `visit_day.actual_start_time`, then the top level) is right as written; nothing to change.

**UX the app must surface.** After a reload, if `status` is `in_progress` and `actual_start_time` is set, show the timer from it and
run the short-visit check from it, so the "pay held for Finance review" warning appears exactly as it does without a reload. If
`status` is `in_progress` and `actual_start_time` is null (it should not happen for the assigned carer), do not skip the warning
silently: say the start time is unknown.

### A series day (a care package slot)

SQL, not an API call: the package's first visit day is moved to start in ten minutes, standing in for waiting until the visit day
(`008`). Before the start (`009`):

<!-- capture: 009-m2-series-detail-before-start.json response.body keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "accepted",
  "actual_start_time": null,
  "visit_day": {
    "day_index": 1,
    "day_date": "2026-12-08",
    "starts_at": "2026-12-03T16:45:15.656798",
    "ends_at": "2026-12-03T20:45:15.656798",
    "status": "scheduled",
    "days_total": 22,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 22,
    "actual_start_time": null
  }
}
```

The start (`010`, the action response):

<!-- capture: 010-m2-series-start-day-1.json request.body -->
```json
{
  "action": "start",
  "visit_code": "<4-digit visit code from the family>"
}
```

<!-- capture: 010-m2-series-start-day-1.json response.body path=booking keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "in_progress",
  "actual_start_time": "2026-12-03T16:35:15.712593",
  "visit_day": {
    "day_index": 1,
    "day_date": "2026-12-08",
    "starts_at": "2026-12-03T16:45:15.656798",
    "ends_at": "2026-12-03T20:45:15.656798",
    "status": "in_progress",
    "days_total": 22,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 22,
    "actual_start_time": "2026-12-03T16:35:15.712593"
  }
}
```

After a reload, Job Details (`011`) and the in-progress list (`012`) carry the same moment:

<!-- capture: 011-m2-series-detail-after-reload.json response.body keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "in_progress",
  "actual_start_time": "2026-12-03T16:35:15.712593",
  "visit_day": {
    "day_index": 1,
    "day_date": "2026-12-08",
    "starts_at": "2026-12-03T16:45:15.656798",
    "ends_at": "2026-12-03T20:45:15.656798",
    "status": "in_progress",
    "days_total": 22,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 22,
    "actual_start_time": "2026-12-03T16:35:15.712593"
  }
}
```

<!-- capture: 012-m2-series-in-progress-list.json response.body path=0 keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "in_progress",
  "actual_start_time": "2026-12-03T16:35:15.712593",
  "visit_day": {
    "day_index": 1,
    "day_date": "2026-12-08",
    "starts_at": "2026-12-03T16:45:15.656798",
    "ends_at": "2026-12-03T20:45:15.656798",
    "status": "in_progress",
    "days_total": 22,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 22,
    "actual_start_time": "2026-12-03T16:35:15.712593"
  }
}
```

The stored stamps (`013`, SQL, read only): day 1's own start is what the API returned.

<!-- capture: 013-m2-series-sql-stored-stamps.json response.body -->
```json
[
  {
    "booking_status": "IN_PROGRESS",
    "booking_actual_start_time": "2026-12-03T16:35:15.712593",
    "day_index": 1,
    "day_status": "in_progress",
    "day_actual_start_time": "2026-12-03T16:35:15.712593"
  },
  {
    "booking_status": "IN_PROGRESS",
    "booking_actual_start_time": "2026-12-03T16:35:15.712593",
    "day_index": 2,
    "day_status": "scheduled",
    "day_actual_start_time": null
  }
]
```

The family's view of the same booking (`014`): top level null, and **no** `actual_start_time` key in `visit_day`:

<!-- capture: 014-m2-series-patient-detail.json response.body keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "in_progress",
  "actual_start_time": null,
  "visit_day": {
    "day_index": 1,
    "day_date": "2026-12-08",
    "starts_at": "2026-12-03T16:45:15.656798",
    "ends_at": "2026-12-03T20:45:15.656798",
    "status": "in_progress",
    "days_total": 22,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 22
  }
}
```

Completing day 1 (`015`, done at once here only to reach day 2): the series is on day 2 and both values are null.

<!-- capture: 015-m2-series-complete-day-1.json response.body path=booking keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "accepted",
  "actual_start_time": null,
  "visit_day": {
    "day_index": 2,
    "day_date": "2026-12-09",
    "starts_at": "2026-12-09T08:00:00",
    "ends_at": "2026-12-09T12:00:00",
    "status": "scheduled",
    "days_total": 22,
    "days_completed": 1,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 21,
    "actual_start_time": null
  }
}
```

Day 2 in Job Details (`016`), and the database at that moment (`017`, SQL): the booking row still holds day 1's start, the API does
not show it.

<!-- capture: 016-m2-series-detail-day-2.json response.body keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "status": "accepted",
  "actual_start_time": null,
  "visit_day": {
    "day_index": 2,
    "day_date": "2026-12-09",
    "starts_at": "2026-12-09T08:00:00",
    "ends_at": "2026-12-09T12:00:00",
    "status": "scheduled",
    "days_total": 22,
    "days_completed": 1,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 21,
    "actual_start_time": null
  }
}
```

<!-- capture: 017-m2-series-sql-stamps-day-2.json response.body -->
```json
[
  {
    "booking_status": "ACCEPTED",
    "booking_actual_start_time": "2026-12-03T16:35:15.712593",
    "day_index": 1,
    "day_status": "completed",
    "day_actual_start_time": "2026-12-03T16:35:15.712593"
  },
  {
    "booking_status": "ACCEPTED",
    "booking_actual_start_time": "2026-12-03T16:35:15.712593",
    "day_index": 2,
    "day_status": "scheduled",
    "day_actual_start_time": null
  }
]
```

### An ordinary booking

Accepted (`018`: `actual_start_time` null, `visit_day` null), then started (`019`). Job Details after a reload (`020`):

<!-- capture: 020-m2-ordinary-detail-after-reload.json response.body keys=id,status,scheduled_date,actual_start_time,visit_day -->
```json
{
  "id": "486df1a1-90b5-4d98-a9a1-81ef6a9bc6fd",
  "status": "in_progress",
  "scheduled_date": "2026-12-03T17:25:15",
  "actual_start_time": "2026-12-03T16:35:16.021638",
  "visit_day": null
}
```

The in-progress list (`021`) and the notification list's embedded booking (`022`) carry the same value:

<!-- capture: 021-m2-ordinary-in-progress-list.json response.body path=0 keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "486df1a1-90b5-4d98-a9a1-81ef6a9bc6fd",
  "status": "in_progress",
  "actual_start_time": "2026-12-03T16:35:16.021638",
  "visit_day": null
}
```

<!-- capture: 022-m2-ordinary-notifications.json response.body path=0.booking keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "486df1a1-90b5-4d98-a9a1-81ef6a9bc6fd",
  "status": "in_progress",
  "actual_start_time": "2026-12-03T16:35:16.021638",
  "visit_day": null
}
```

The stored column the ordinary short-visit hold reads (`023`, SQL), and the family's view (`024`, null):

<!-- capture: 023-m2-ordinary-sql-stored-stamp.json response.body -->
```json
[
  {
    "booking_status": "IN_PROGRESS",
    "booking_actual_start_time": "2026-12-03T16:35:16.021638",
    "day_index": null,
    "day_status": null,
    "day_actual_start_time": null
  }
]
```

<!-- capture: 024-m2-ordinary-patient-detail.json response.body keys=id,status,actual_start_time,visit_day -->
```json
{
  "id": "486df1a1-90b5-4d98-a9a1-81ef6a9bc6fd",
  "status": "in_progress",
  "actual_start_time": null,
  "visit_day": null
}
```

## 2. M-1: a sibling slot leaves New Request and Notifications

**What it is.** A care package month has two slots, offered to every eligible carer. One carer never holds two slots of the same
package month: accept refuses the second (CG-M). Since CG-N (backend #118) the sibling left `GET /caregiver/home` `open_offers`;
it now also leaves the two other lists the app shows offers in. The rule is the same function everywhere.

| Endpoint | What is dropped for the carer who holds a slot of that package month |
|---|---|
| `GET /booking/caregiver/bookings?status=new_requests` | the sibling slot's booking |
| `GET /booking/caregiver/notifications` | the sibling slot's **unanswered** offer (`response` null). An offer she answered stays as history. |
| `GET /caregiver/home` `open_offers` | the sibling slot (unchanged since #118) |

Another carer who holds nothing in that package still sees the slot everywhere.

Before anyone accepts, Carer One is offered both slots (`001`, first item):

<!-- capture: 001-m1-carer-one-new-requests-before.json response.body path=0 keys=id,status,package,recurrence -->
```json
{
  "id": "7d327ad7-8e05-4f37-8777-0612ea78822b",
  "status": "pending",
  "package": {
    "kind": "carer",
    "slot_label": "Carer slot, month 1 of 1 (2 carers needed)",
    "month_index": 1,
    "term_months": 1,
    "term_label": "1 month",
    "slots_needed": 2
  },
  "recurrence": {
    "pattern": "weekdays",
    "start_date": "2026-12-08",
    "end_date": "2027-01-06",
    "minutes_per_day": 240,
    "start_local": "09:00",
    "weekdays": [
      0,
      1,
      2,
      3,
      4
    ],
    "tz": "Africa/Lagos",
    "visit_days": 22
  }
}
```

Carer One accepts slot 1 (`002`). Her New Request list is now empty (`003`):

<!-- capture: 003-m1-carer-one-new-requests-after.json response.body -->
```json
[]
```

Her notifications keep only her own slot's offer (`004`):

<!-- capture: 004-m1-carer-one-notifications-after.json response.body path=0 keys=booking_id,title,notification_type,response -->
```json
{
  "booking_id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "title": "New care package slot",
  "notification_type": "new_booking",
  "response": "accept"
}
```

Carer Two still has slot 2 (`005`), and in her notifications slot 2's offer is open while slot 1's was auto-declined (`006`):

<!-- capture: 005-m1-carer-two-new-requests-after.json response.body path=0 keys=id,status,package -->
```json
{
  "id": "7d327ad7-8e05-4f37-8777-0612ea78822b",
  "status": "pending",
  "package": {
    "kind": "carer",
    "slot_label": "Carer slot, month 1 of 1 (2 carers needed)",
    "month_index": 1,
    "term_months": 1,
    "term_label": "1 month",
    "slots_needed": 2
  }
}
```

<!-- capture: 006-m1-carer-two-notifications-after.json response.body path=0 keys=booking_id,title,notification_type,response -->
```json
{
  "booking_id": "7d327ad7-8e05-4f37-8777-0612ea78822b",
  "title": "New care package slot",
  "notification_type": "new_booking",
  "response": null
}
```

<!-- capture: 006-m1-carer-two-notifications-after.json response.body path=1 keys=booking_id,title,notification_type,response -->
```json
{
  "booking_id": "ff0313c0-c23d-46f1-9bd7-11c8131e5914",
  "title": "New care package slot",
  "notification_type": "new_booking",
  "response": "auto_declined"
}
```

If the app still shows an old copy of the offer, accept is refused with the same sentence as before (`007`, **403**, `detail` is a
plain string on the accept action):

<!-- capture: 007-m1-carer-one-accepts-slot-2-refused.json response.body -->
```json
{
  "detail": "You already hold another slot of this care package"
}
```

## 3. Verification table

| Behaviour | Verified live | Capture |
|---|---|---|
| Series day: start at both levels on action, Job Details, list | yes | 010-012 |
| Series day: the value equals the day row's stored start (what the hold reads) | yes (SQL read) | 013 |
| Series: next day reads null until started, although the booking row keeps the old start | yes | 015-017 |
| Ordinary booking: start on action, Job Details, list, notifications | yes | 019-022 |
| Ordinary: the value equals the booking's stored start (what the hold reads) | yes (SQL read) | 023 |
| Family's view: null at top level, key absent in `visit_day` | yes | 014, 024 |
| Offer holder sees null | no (pytest `test_nobody_but_the_assigned_caregiver_sees_the_start`) | n/a |
| Sibling slot leaves New Request and Notifications; the other carer keeps it | yes | 001-006 |
| Accept of the sibling still refused, same sentence | yes | 007 |
| The short-visit warning in the app after a reload | **no**: app behaviour, to be checked on the simulator; the server side it reads is verified above | n/a |
| Real Paystack | **no**: local fake (settlement only; nothing here depends on it) | n/a |
