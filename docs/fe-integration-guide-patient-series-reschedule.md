# FE integration guide: patient moves one visit day of a recurring booking

| | |
|---|---|
| **Backend work package** | branch `feature/series-reschedule`, **no migration**; [SOP](sop/2026-12-01-series-reschedule.md); builds on [recurring visits](fe-integration-guide-recurring-visits.md) and the single-visit [reschedule guide](fe-integration-guide-patient-booking-reschedule.md) |
| **Audience** | `apps/patient` (series booking detail, the days list, the reschedule screen), `apps/caregiver` (the "visit day moved" push and notice), `apps/admin` (history on the booking detail) |
| **Base URL** | local test harness; every path starts with `/api/v1` |
| **Source of truth** | Every body below is **rendered from a capture** in [`docs/fe-captures/series-reschedule/`](fe-captures/series-reschedule/) written by `app/tests/test_capture_series_reschedule.py` (the real app and a real Postgres; **Expo is a fake** that records the request the app makes to it; Paystack is not involved, the series is created already paid, as a care-package slot will be). Data is placeholder (names, ids, booking code, the push token). Timestamps are **naive UTC** (no `Z`): read them as UTC; send the new time as ISO 8601 (a `Z` or an offset is accepted and converted). Re-render: `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-patient-series-reschedule.md docs/fe-captures/series-reschedule` (`--check` fails when stale). |

## 1. What it is, in the patient's terms

A **recurring booking** (a series: one carer or nurse, many visit days, `recurrence` is not null on the booking) can have **one visit day moved at a time**. The patient picks a day, picks a new time, confirms. **Only that day moves**: the other days, the caregiver, the price and the visit code flow do not change.

The rules, all from the server (never hard-code a number; they come back in every response):

* The day starts **more than `free_hours` (12) from now**, and the new time is more than 12 hours from now and at most 28 days ahead.
* **Each day has its own `reschedules_allowed` (2) free moves** (`reschedules_used` / `reschedules_left` are per day). Moving a day back to its old time still counts.
* The new time must be **inside the booking's dates** (`term_start` to `term_end`), on a **day with no other visit of this booking**, and a time **the assigned caregiver can make** (no other accepted visit of theirs overlapping it). The visit keeps its length.
* The booking is paid, live, and **has a caregiver**: a series still being staffed refuses with `series_not_staffed`.
* **Moving the whole series and cancelling it stay with support** (section 6): `POST /booking/{id}/reschedule` on a series is still `409 series_not_reschedulable`, and the booking list still says `can_reschedule: false` for it. Do not use that flag for the day move: use the days list (section 2.1).

What happens behind it: the day's start moves; the caregiver gets a push and a notice and **stays on the booking**; nothing is dispatched again; **no money moves and the caregiver's earnings are unchanged** (the series pays once at the end, and a moved day is not a missed day).

## 2. Endpoints (patient, booker only, Bearer token)

| Method and path | Purpose |
|---|---|
| `GET /booking/{booking_id}/visit-days` | Every day of the series with `can_reschedule`, the reason, and the per-day count. |
| `GET /booking/{booking_id}/visit-days/{day_id}/reschedule-terms[?new_scheduled_date=ISO]` | One day: the limits, the allowed range, the price (unchanged); with a target time it also checks that time. Always 200 for the booker. |
| `POST /booking/{booking_id}/visit-days/{day_id}/reschedule` | Do it. Body `{new_scheduled_date, request_id?, accepted_total_kobo?}`. |

`day_id` is the day's `id` from the days list. **Use the `id`, never `day_index`**: when a day jumps over another, the open days are renumbered in date order (section 4), so an index can point at a different day a moment later.

### 2.1 The days list

<!-- capture: 001-p-visit-days.json response.body -->
```json
{
  "booking_id": "1bf368f9-9fea-4066-a7b1-5d312139f7f0",
  "booking_code": "3KF5KLS4",
  "status": "accepted",
  "free_hours": 12,
  "reschedules_allowed_per_day": 2,
  "term_start": "2026-12-04",
  "term_end": "2026-12-12",
  "caregiver_assigned": true,
  "earliest_new_time": "2026-12-03T23:00:00",
  "latest_new_time": "2026-12-12T22:59:59",
  "as_of": "2026-12-01T13:54:04.299204",
  "visit_days": [
    {
      "id": "1b16178b-4495-4815-9661-4f30bba59daa",
      "day_index": 1,
      "day_date": "2026-12-04",
      "starts_at": "2026-12-04T08:00:00",
      "ends_at": "2026-12-04T12:00:00",
      "status": "scheduled",
      "can_reschedule": true,
      "reason": null,
      "message": null,
      "reschedules_used": 0,
      "reschedules_left": 2
    },
    {
      "id": "59610325-81cf-4a54-853c-bd6b9942458f",
      "day_index": 2,
      "day_date": "2026-12-06",
      "starts_at": "2026-12-06T08:00:00",
      "ends_at": "2026-12-06T12:00:00",
      "status": "scheduled",
      "can_reschedule": true,
      "reason": null,
      "message": null,
      "reschedules_used": 0,
      "reschedules_left": 2
    },
    {
      "id": "243bd7c3-e943-41cc-96c0-7818ab36bf7a",
      "day_index": 3,
      "day_date": "2026-12-08",
      "starts_at": "2026-12-08T08:00:00",
      "ends_at": "2026-12-08T12:00:00",
      "status": "scheduled",
      "can_reschedule": true,
      "reason": null,
      "message": null,
      "reschedules_used": 0,
      "reschedules_left": 2
    },
    {
      "id": "516b1647-a033-4c3a-8b66-9fd84d923930",
      "day_index": 4,
      "day_date": "2026-12-10",
      "starts_at": "2026-12-10T08:00:00",
      "ends_at": "2026-12-10T12:00:00",
      "status": "scheduled",
      "can_reschedule": true,
      "reason": null,
      "message": null,
      "reschedules_used": 0,
      "reschedules_left": 2
    },
    {
      "id": "70e3576d-4517-440d-9347-318583b4a7e4",
      "day_index": 5,
      "day_date": "2026-12-12",
      "starts_at": "2026-12-12T08:00:00",
      "ends_at": "2026-12-12T12:00:00",
      "status": "scheduled",
      "can_reschedule": true,
      "reason": null,
      "message": null,
      "reschedules_used": 0,
      "reschedules_left": 2
    }
  ]
}
```

* `can_reschedule` and `reason` decide whether the "Reschedule this visit" button shows for that day; the server decides again at confirm. `reason` is one of `booking_already_cancelled`, `booking_not_reschedulable`, `booking_unpaid`, `series_not_staffed`, `visit_day_not_reschedulable` (the day is started, completed, missed or cancelled), `reschedule_window_closed`, `reschedule_limit_reached`; `message` is text you can show as is.
* Days are listed oldest first, **all statuses** (completed, missed and cancelled days included, with `can_reschedule: false`).
* The list carries no caregiver id and no visit code.

### 2.2 Terms (preview)

<!-- capture: 002-p-terms.json response.body -->
```json
{
  "booking_id": "1bf368f9-9fea-4066-a7b1-5d312139f7f0",
  "booking_code": "3KF5KLS4",
  "visit_day": {
    "id": "59610325-81cf-4a54-853c-bd6b9942458f",
    "day_index": 2,
    "day_date": "2026-12-06",
    "starts_at": "2026-12-06T08:00:00",
    "ends_at": "2026-12-06T12:00:00",
    "status": "scheduled"
  },
  "can_reschedule": true,
  "reason": null,
  "message": null,
  "free_hours": 12,
  "reschedules_used": 0,
  "reschedules_allowed": 2,
  "reschedules_left": 2,
  "term_start": "2026-12-04",
  "term_end": "2026-12-12",
  "earliest_new_time": "2026-12-03T23:00:00",
  "latest_new_time": "2026-12-12T22:59:59",
  "caregiver_assigned": true,
  "price": {
    "paid_amount": 100000.0,
    "paid_amount_kobo": 10000000,
    "new_amount": 100000.0,
    "new_amount_kobo": 10000000,
    "difference_amount": 0.0,
    "difference_kobo": 0,
    "handling": "none",
    "credit_amount": 0.0,
    "credit_kobo": 0
  },
  "new_time_ok": null,
  "new_time_reason": null,
  "new_time_message": null,
  "as_of": "2026-12-01T13:54:05.046228"
}
```

With a target time, the same body also says whether that time works (`new_time_ok`, and when not `new_time_reason` and `new_time_message`):

<!-- capture: 003-p-terms-with-target.json response.body keys=new_time_ok,new_time_reason,new_time_message -->
```json
{
  "new_time_ok": true,
  "new_time_reason": null,
  "new_time_message": null
}
```

<!-- capture: 004-p-terms-target-another-visit-that-day.json response.body keys=new_time_ok,new_time_reason,new_time_message -->
```json
{
  "new_time_ok": false,
  "new_time_reason": "another_visit_that_day",
  "new_time_message": "This booking already has a visit on that day. Please choose a day without a visit."
}
```

<!-- capture: 005-p-terms-target-outside-series.json response.body keys=new_time_ok,new_time_reason,new_time_message -->
```json
{
  "new_time_ok": false,
  "new_time_reason": "new_time_outside_series",
  "new_time_message": "This visit can only move to a day between 4 Dec 2026 and 12 Dec 2026, the dates of this booking. Please contact support to change the dates."
}
```

`new_time_reason` is one of `same_time`, `new_time_too_soon`, `new_time_too_far`, `new_time_outside_series`, `another_visit_that_day`. **The preview never checks the assigned caregiver's own visits** (a free preview would let anyone scan a caregiver's calendar): `caregiver_unavailable` only ever comes back from the confirm (`POST`), so `new_time_ok: true` does not promise the confirm succeeds. **The picker should use `earliest_new_time` / `latest_new_time` AND `term_start` / `term_end`** (the allowed range is the overlap of the two), and still handle the reasons above (and `caregiver_unavailable` at confirm), because the day and caregiver rules cannot be drawn on a calendar.

A day that cannot be moved at all comes back with `can_reschedule: false`, a `reason`, `price: null` and no checks of the target time:

<!-- capture: 014-p-terms-window-closed.json response.body keys=can_reschedule,reason,message,price -->
```json
{
  "can_reschedule": false,
  "reason": "reschedule_window_closed",
  "message": "A visit can only be rescheduled more than 12 hours before it starts. You can ask support to change it.",
  "price": null
}
```

### 2.3 Reschedule

<!-- capture: 006-p-reschedule.json request.body -->
```json
{
  "new_scheduled_date": "2026-12-07T10:00:00",
  "request_id": "00000000-0000-4000-8000-000000000001",
  "accepted_total_kobo": 10000000
}
```

<!-- capture: 006-p-reschedule.json response.body -->
```json
{
  "booking_id": "1bf368f9-9fea-4066-a7b1-5d312139f7f0",
  "booking_code": "3KF5KLS4",
  "status": "accepted",
  "already_rescheduled": false,
  "visit_day": {
    "id": "59610325-81cf-4a54-853c-bd6b9942458f",
    "day_index": 2,
    "day_date": "2026-12-07",
    "starts_at": "2026-12-07T10:00:00",
    "ends_at": "2026-12-07T14:00:00",
    "status": "scheduled"
  },
  "previous_starts_at": "2026-12-06T08:00:00",
  "reschedules_used": 1,
  "reschedules_left": 1,
  "caregiver_kept": true,
  "price": {
    "paid_amount": 100000.0,
    "paid_amount_kobo": 10000000,
    "new_amount": 100000.0,
    "new_amount_kobo": 10000000,
    "difference_amount": 0.0,
    "difference_kobo": 0,
    "handling": "none",
    "credit_amount": 0.0,
    "credit_kobo": 0
  }
}
```

* `visit_day` is the day **as it is now**: `day_index` may have changed. Refetch the days list after a success instead of patching it by hand.
* `price` is the same object as for a single visit reschedule and is **always unchanged** for a series (paid and new are the series total, `difference_kobo` 0, `handling` `none`): there is nothing to settle. `accepted_total_kobo` is optional and only guards a stale screen.
* `status` is the booking's status (`accepted`), not the day's.

### 2.4 Idempotency: send a `request_id`

Send a fresh UUID per tap and **reuse it on a retry**. Repeating it returns the first result with `already_rescheduled: true`, changes nothing, uses no second free move and tells the caregiver nothing again:

<!-- capture: 008-p-reschedule-replay.json response.body keys=already_rescheduled,reschedules_used,reschedules_left -->
```json
{
  "already_rescheduled": true,
  "reschedules_used": 1,
  "reschedules_left": 1
}
```

Repeating the **same target time** for a day that was already moved there (a double tap without an id) is a replay too. The same id for a different move is `409 request_id_reused` (a client bug).

### 2.5 A second move, then the limit

<!-- capture: 011-p-reschedule-second-free-one.json response.body keys=reschedules_used,reschedules_left -->
```json
{
  "reschedules_used": 2,
  "reschedules_left": 0
}
```

<!-- capture: 012-p-reschedule-limit-reached.json response.body -->
```json
{
  "detail": {
    "code": "reschedule_limit_reached",
    "message": "This visit has used its 2 free reschedules. Please contact support to move it again."
  }
}
```

The limit is **per day**: another day of the same booking still has its own two.

## 3. What the caregiver gets (for the caregiver app)

The caregiver **keeps the job**. They get a push and a notice; neither is an offer.

<!-- capture: 007-expo-push-to-caregiver.json observed -->
```json
{
  "observed": [
    {
      "to": "ExponentPushToken[placeholder-caregiver]",
      "title": "Visit day moved",
      "body": "One visit day of booking 3KF5KLS4 was moved by the patient.",
      "data": {
        "type": "booking_visit_day_rescheduled",
        "booking_id": "1bf368f9-9fea-4066-a7b1-5d312139f7f0"
      },
      "sound": "default",
      "priority": "high"
    }
  ]
}
```

The notice is an ordinary caregiver notification (`GET /booking/caregiver/notifications`) with `notification_type: "booking_update"`, `response: "info"` and a message in the series' own time zone. The booking inside it still has the caregiver's id (compare the single-visit reschedule, where it is empty):

<!-- capture: 009-c-notifications-notice.json response.body first=1 -->
```json
[
  {
    "id": "1c68d513-80f0-4da5-8752-856f57a20e70",
    "booking_id": "1bf368f9-9fea-4066-a7b1-5d312139f7f0",
    "title": "Visit day moved",
    "message": "The patient moved one visit day of this booking from Sun 6 Dec, 09:00 to Mon 7 Dec, 11:00. The rest of the series is unchanged.",
    "notification_type": "booking_update",
    "is_read": false,
    "created_at": "2026-12-01T13:54:05.800703",
    "response": "info",
    "booking": {
      "id": "1bf368f9-9fea-4066-a7b1-5d312139f7f0",
      "booking_code": "3KF5KLS4",
      "status": "accepted",
      "caregiver_id": "e055f436-dbb7-44f0-ab46-cf08731bb35e",
      "scheduled_date": "2026-12-04T08:00:00",
      "scheduled_end_date": "2026-12-04T12:00:00",
      "recurrence": {
        "pattern": "dates",
        "dates": [
          "2026-12-04",
          "2026-12-06",
          "2026-12-08",
          "2026-12-10",
          "2026-12-12"
        ],
        "start_local": "09:00",
        "minutes_per_day": 240,
        "tz": "Africa/Lagos",
        "start_date": "2026-12-04",
        "end_date": "2026-12-12",
        "visit_days": 5
      },
      "visit_day": {
        "day_index": 1,
        "day_date": "2026-12-04",
        "starts_at": "2026-12-04T08:00:00",
        "ends_at": "2026-12-04T12:00:00",
        "status": "scheduled",
        "days_total": 5,
        "days_completed": 0,
        "days_missed": 0,
        "days_cancelled": 0,
        "days_remaining": 5
      }
    }
  }
]
```

**Caregiver app consequence:** the existing notice handling treats `booking_update` + `info` as "no longer yours" only when `booking.caregiver_id` is empty; with the caregiver still on it, a tap must open **the job** (the booking is theirs), never the offer screen. The push type is new (`booking_visit_day_rescheduled`): a tap opens that booking. After the move, the booking's own `scheduled_date` is still **the current day** (see the recurring-visits guide); the series' next visit time shown to the caregiver may have changed if the moved day was the current one or jumped over it.

## 4. The order of the days can change (field-nesting trap)

`day_index` is the order of the days by date. When a patient moves a day past another, **the open (not yet done) days are renumbered in date order**; finished days keep their numbers. The second move in the captures puts the booking's second visit after its third, so afterwards the day with the earlier date is numbered 2 and the moved one is numbered 3 (same ids, new order; compare capture `010`, after the first move, where nothing was renumbered because the order did not change):

<!-- capture: 020-p-visit-days-after-the-jump.json response.body path=visit_days first=4 keys=id,day_index,day_date,starts_at,status -->
```json
[
  {
    "id": "1b16178b-4495-4815-9661-4f30bba59daa",
    "day_index": 1,
    "day_date": "2026-12-04",
    "starts_at": "2026-12-04T08:00:00",
    "ends_at": "2026-12-04T12:00:00",
    "status": "scheduled",
    "can_reschedule": true,
    "reason": null,
    "message": null,
    "reschedules_used": 0,
    "reschedules_left": 2
  },
  {
    "id": "243bd7c3-e943-41cc-96c0-7818ab36bf7a",
    "day_index": 2,
    "day_date": "2026-12-08",
    "starts_at": "2026-12-08T08:00:00",
    "ends_at": "2026-12-08T12:00:00",
    "status": "scheduled",
    "can_reschedule": true,
    "reason": null,
    "message": null,
    "reschedules_used": 0,
    "reschedules_left": 2
  },
  {
    "id": "59610325-81cf-4a54-853c-bd6b9942458f",
    "day_index": 3,
    "day_date": "2026-12-09",
    "starts_at": "2026-12-09T08:00:00",
    "ends_at": "2026-12-09T12:00:00",
    "status": "scheduled",
    "can_reschedule": false,
    "reason": "reschedule_limit_reached",
    "message": "This visit has used its 2 free reschedules. Please contact support to move it again.",
    "reschedules_used": 2,
    "reschedules_left": 0
  },
  {
    "id": "516b1647-a033-4c3a-8b66-9fd84d923930",
    "day_index": 4,
    "day_date": "2026-12-10",
    "starts_at": "2026-12-10T08:00:00",
    "ends_at": "2026-12-10T12:00:00",
    "status": "scheduled",
    "can_reschedule": true,
    "reason": null,
    "message": null,
    "reschedules_used": 0,
    "reschedules_left": 2
  }
]
```

* Identify a day by `id`. Show "Visit 3 of 5" from the current `day_index`, fetched fresh.
* **The caregiver's `visit_day` guard** (`409 visit_day_not_current`, recurring-visits guide) is an index: a caregiver app that held an old index gets that error and must refresh.
* The booking views (`visit_day` summary, `scheduled_date`) always describe the **current** day:

<!-- capture: 018-p-booking-view.json response.body path=visit_day -->
```json
{
  "day_index": 1,
  "day_date": "2026-12-04",
  "starts_at": "2026-12-01T16:54:08.502840",
  "ends_at": "2026-12-01T20:54:08.502840",
  "status": "scheduled",
  "days_total": 5,
  "days_completed": 0,
  "days_missed": 0,
  "days_cancelled": 0,
  "days_remaining": 5
}
```

## 5. Errors the FE must handle (all `detail = {code, message}`)

| Status | `code` | When | What to show |
|---|---|---|---|
| 403 | `not_your_booking` | not the booker | the message |
| 404 | `booking_not_found`, `visit_day_not_found` | no such booking, or the day is not on this booking | the message |
| 409 | `not_a_series` | the booking is a single visit | use the single reschedule instead |
| 409 | `reschedule_window_closed` | the day starts 12 hours from now or less | the message |
| 409 | `reschedule_limit_reached` | this day used its free moves | the message (contact support) |
| 409 | `visit_day_not_reschedulable` | the day is started, completed, missed or cancelled | the message |
| 409 | `series_not_staffed` | no caregiver on the booking yet | the message; try again once a caregiver is confirmed |
| 409 | `caregiver_unavailable` | the assigned caregiver has another visit then | the message; keep the picker open |
| 409 | `visit_under_way` | a visit of this booking is under way and the move would change the current day | the message; try again later |
| 409 | `booking_unpaid`, `booking_already_cancelled`, `booking_not_reschedulable` | not paid, cancelled, completed, refunded | the message |
| 409 | `price_changed` | `accepted_total_kobo` differs from the series total (`detail.price`) | re-show the price and ask again |
| 409 | `request_id_reused` | same id, other move | a client bug |
| 422 | `same_time`, `new_time_too_soon`, `new_time_too_far`, `new_time_outside_series`, `another_visit_that_day` | the picked time | the message; keep the picker open |
| 422 | `request_id_too_long` | more than 64 characters | a client bug |
| 422 | (FastAPI validation, `detail` is a list) | a missing or malformed `new_scheduled_date` | a client bug |

<!-- capture: 013-p-reschedule-caregiver-unavailable.json response.body -->
```json
{
  "detail": {
    "code": "caregiver_unavailable",
    "message": "Your caregiver cannot make that time. Please choose another time, or contact support."
  }
}
```

<!-- capture: 015-p-reschedule-window-closed.json response.body -->
```json
{
  "detail": {
    "code": "reschedule_window_closed",
    "message": "A visit can only be rescheduled more than 12 hours before it starts. You can ask support to change it."
  }
}
```

<!-- capture: 017-p-not-your-booking.json response.body -->
```json
{
  "detail": {
    "code": "not_your_booking",
    "message": "Only the person who made this booking can reschedule it."
  }
}
```

## 6. What stays with support (UX instructions)

* **Moving the whole series and cancelling it are refused for the patient.** The whole-booking reschedule says so, and now points at the day move:

<!-- capture: 016-p-whole-series-refused.json response.body -->
```json
{
  "detail": {
    "code": "series_not_reschedulable",
    "message": "A recurring booking cannot be moved as a whole. You can move one visit day at a time, or contact support to change all its days."
  }
}
```

* **The screen must say that only this day moves.** Suggested text: "Only this visit moves. Your other visits stay as they are." Do not show a total-price change: there never is one.
* **Show the caregiver rule honestly.** `caregiver_unavailable` means the caregiver has another visit then; offer a different time, or support. Do not say who or what the other visit is (the server does not tell you).
* **A day past its window** (12 hours or less) or **out of free moves** shows the server's message with a contact-support action, not a disabled button with no explanation.
* **Do not retry a refusal.** Only a network failure with no response is retried, with the same `request_id`.

## 7. Admin console

The booking detail already lists reschedules; a series' day moves appear there with the **old and new start of the day**, `price_handling: "none"`, difference 0 and `caregiver_released: false` (the whole-series move is refused, so every row of a series is one day's move). There is no day identifier on the row; the day is the one whose start matches `new_scheduled_date` (or later rows' `old_scheduled_date`). `visit_days` on the same response shows the current order:

<!-- capture: 019-a-booking-detail-history.json response.body path=reschedules -->
```json
[
  {
    "created_at": "2026-12-01T13:54:05.538505",
    "old_scheduled_date": "2026-12-06T08:00:00",
    "new_scheduled_date": "2026-12-07T10:00:00",
    "old_total_kobo": 10000000,
    "new_total_kobo": 10000000,
    "price_difference_kobo": 0,
    "price_handling": "none",
    "caregiver_released": false,
    "superseded": true
  },
  {
    "created_at": "2026-12-01T13:54:06.653497",
    "old_scheduled_date": "2026-12-07T10:00:00",
    "new_scheduled_date": "2026-12-09T08:00:00",
    "old_total_kobo": 10000000,
    "new_total_kobo": 10000000,
    "price_difference_kobo": 0,
    "price_handling": "none",
    "caregiver_released": false,
    "superseded": false
  }
]
```

`reschedule_count` on a series stays 0 (it counts whole-booking reschedules); `reschedule_credit_due_kobo` stays 0.

## 8. Verification

| Behaviour | Verified |
|---|---|
| Days list, terms (with and without a target; window closed), reschedule, replay, second move, limit, caregiver unavailable, window closed, whole-series refusal, not-your-booking, booking view, admin history, the caregiver's push and notice | **Yes, live on the test harness** (captures `001` to `020`: the real app and a real Postgres, Expo faked) |
| Renumbering of open days and the mirror re-pointing when the current day moves, finished days keeping numbers, exact 12 hours and 28 days, per-day limit (and back-to-the-old-time counting), two days swapping times, one visit per date and overlap, term bounds (including a window spilling past the last date), caregiver clash with a single visit and with another series' day, unstaffed / unpaid / cancelled / completed / started / missed days, visit under way, price guard, request-id reuse and length, the caregiver's earnings untouched | **Yes, by backend tests** (`app/tests/test_series_reschedule.py`); not in captures |
| `404 visit_day_not_found`, `409 not_a_series`, `series_not_staffed`, `visit_day_not_reschedulable`, `visit_under_way`, `price_changed`, `request_id_reused`, `request_id_too_long` shapes | Backend tests only; **no capture**: they follow the same `{code, message}` as the captured errors (`price_changed` also carries `detail.price`) |
| A real device push | **No.** Only the request to a fake Expo is captured |
| A series created through the real package order flow | **No.** There is no public route that creates a series yet (the package staffing slice); the captures create one with the internal creator, already paid |
| Patient app and caregiver app screens | **Not in this guide's backend change**; see the app PR |
