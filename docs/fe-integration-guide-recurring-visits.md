# FE integration guide: recurring visits (one booking, one caregiver, many visit days)

| | |
|---|---|
| **Backend work package** | branch `feature/recurring-visits`, migration `0041_recurring_visits`; [design](plans/2026-11-30-recurring-visits.md), [SOP](sop/2026-11-30-recurring-visits.md) |
| **Audience** | `apps/caregiver` (offer card, today's visit, the visit steps), `apps/admin` (booking detail), `apps/patient` (nothing new to build: the visit code and the refusals below) |
| **Base URL** | local test harness; every path starts with `/api/v1` |
| **Source of truth** | Every body below is **rendered from a capture** in [`docs/fe-captures/recurring-visits/`](fe-captures/recurring-visits/) written by `app/tests/test_capture_recurring_visits.py` against the real app and a real Postgres. Re-render: `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-recurring-visits.md docs/fe-captures/recurring-visits` (`--check` fails when stale; CI runs it). Data is placeholder: the factories' fake names, UUIDs and booking codes of a throwaway database. The series in the captures has **3** visit days (`dates` pattern) so it fits on a page; a real one has up to 93. |

## 1. What it is, in the FE's terms

A **recurring booking** is ONE booking that holds many scheduled visit days (a package slot: a carer or nurse for a month). One caregiver accepts the **whole** series once. After that the caregiver does the same four things as for any visit (on my way, I've arrived, start with the code, complete), **once per day**. When the last day is completed the booking is `completed`, and the caregiver is credited **one** earning for the whole series.

**Nothing in the apps creates one yet.** There is no public route: the care-packages backend creates it internally. So today you cannot see a series from a real patient order; this guide is the contract for when it exists, captured from a series the test harness created.

The one idea that keeps the apps simple: **the booking mirrors the CURRENT day.** For a recurring booking, `status`, `scheduled_date`, `scheduled_end_date`, `arrived_at` and the visit code are always the current day's, so every screen that already shows "a visit" shows the right day with no change. Two extra objects tell you it is a series: `recurrence` (the recipe) and `visit_day` (the current day and counts). **Both are `null` for an ordinary booking, which behaves exactly as before.**

## 2. Field-nesting traps (read first)

| Field | Where | Trap |
|---|---|---|
| `recurrence` | every booking view, home visits, home offers, admin detail | `null` for an ordinary booking. `start_date` / `end_date` are the **first and last real visit day** (derived, not necessarily what was asked for). `visit_days` is the count. `minutes_per_day` is one day's length: the booking's `duration_minutes` is the same number. |
| `visit_day` | booking views (caregiver action response, `GET /booking/booking/{id}`, lists), home `today_visits` / `upcoming_visits` | The **current** day plus counts (`days_total`, `days_completed`, `days_missed`, `days_cancelled`, `days_remaining`). After the last day it is that last day with `days_remaining: 0`. **Not on the admin detail**, which has `visit_days` (every day) instead. No caregiver id and no per-visit stamps inside it: read `arrived_at` etc. from the booking itself. |
| `scheduled_date` / `scheduled_end_date` | booking | A series' booking shows the **current day's** window, and it **moves to the next day** after each completed day. It is not the series' start: use `recurrence.start_date`. |
| `visit_days` | admin detail only | Every day in date order, with `caregiver_id` (who started it), the stamps and the status. `[]` for an ordinary booking. Never contains a visit code. |
| `visit_code` | `GET /booking/booking/{id}` as the patient | Today's code. It **changes after every completed day** (a new code per day). |
| `caregiver_earning` | caregiver views | The **whole series'** one earning (the same number on every day), not a per-day amount. |

## 3. The caregiver

### 3.1 The offer (`GET /caregiver/home`, capture `01`, 200)

An offer for a series carries `recurrence`; show how many days and how long each, so the caregiver knows what accepting commits to. `scheduled_date` is the first day's start.

<!-- capture: 01-home-with-the-offer.json response.body path=open_offers first=1 -->
```json
[
  {
    "booking_id": "5496b838-3420-4680-9c08-4e294ca85417",
    "service_type": "nurse",
    "scheduled_date": "2026-11-30T09:59:55.696400",
    "scheduled_end_date": "2026-11-30T13:59:55.696400",
    "duration_minutes": 240,
    "duration_hours": 4,
    "area": "Lagos",
    "state": "Lagos",
    "offered_at": "2026-11-30T09:29:55.797206",
    "recurrence": {
      "pattern": "dates",
      "dates": [
        "2030-01-01",
        "2030-01-02",
        "2030-01-03"
      ],
      "start_local": "09:00",
      "minutes_per_day": 240,
      "tz": "Africa/Lagos",
      "start_date": "2030-01-01",
      "end_date": "2030-01-03",
      "visit_days": 3
    }
  }
]
```

### 3.2 Accept once (`POST /booking/caregiver/action/{id}`, capture `02`, 200)

`{"action": "accept"}` accepts the whole series. Nothing is accepted per day. The response is the usual action response; the booking now carries `recurrence` and `visit_day`.

<!-- capture: 02-accept-the-whole-series.json response.body path=booking keys=status,scheduled_date,scheduled_end_date,duration_minutes,recurrence,visit_day -->
```json
{
  "status": "accepted",
  "scheduled_date": "2026-11-30T09:59:55.696400",
  "scheduled_end_date": "2026-11-30T13:59:55.696400",
  "duration_minutes": 240,
  "recurrence": {
    "pattern": "dates",
    "dates": [
      "2030-01-01",
      "2030-01-02",
      "2030-01-03"
    ],
    "start_local": "09:00",
    "minutes_per_day": 240,
    "tz": "Africa/Lagos",
    "start_date": "2030-01-01",
    "end_date": "2030-01-03",
    "visit_days": 3
  },
  "visit_day": {
    "day_index": 1,
    "day_date": "2030-01-01",
    "starts_at": "2026-11-30T09:59:55.696400",
    "ends_at": "2026-11-30T13:59:55.696400",
    "status": "scheduled",
    "days_total": 3,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 3
  }
}
```

### 3.3 The day-aware actions

The four visit actions (`on_my_way`, `arrived`, `start`, `complete`) and `cancel` take an **optional `visit_day`** (integer, the 1-based `day_index` the app is showing):

```json
{"action": "on_my_way", "visit_day": 1}
```

It is a **staleness guard, never a way to pick another day.** The server always acts on the current day. If the series has moved on (an admin changed it, or another device completed the day) the answer is a 409 and nothing changes (capture `04`). Omit it and the current day is used. Send it for a recurring booking (`visit_day.day_index`); do not send it for an ordinary one.

**Stale day (capture `04`, 409).** A recurring booking's errors are always `detail = {code, message}` (even for `start` and `complete`, whose other errors are plain strings). Read the **code**, never the sentence.

<!-- capture: 04-stale-day-refused.json response.body -->
```json
{
  "detail": {
    "code": "visit_day_not_current",
    "message": "Visit day 2 is not the current visit day (day 1). Refresh and try again"
  }
}
```

**On my way (capture `05`, 200)** and **I've arrived (capture `06`, 200)** behave as for any visit (the same time windows, measured from the **day's** start). The booking becomes `en_route`; the day stays `scheduled` (the stamps are on the booking).

<!-- capture: 05-on-my-way.json response.body path=booking keys=status,on_my_way_at,arrived_at,visit_day -->
```json
{
  "status": "en_route",
  "arrived_at": null,
  "visit_day": {
    "day_index": 1,
    "day_date": "2030-01-01",
    "starts_at": "2026-11-30T09:59:55.696400",
    "ends_at": "2026-11-30T13:59:55.696400",
    "status": "scheduled",
    "days_total": 3,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 3
  }
}
```

<!-- capture: 06-arrived.json response.body path=booking keys=status,on_my_way_at,arrived_at -->
```json
{
  "status": "en_route",
  "arrived_at": "2026-11-30T09:29:56.152947"
}
```

**Start (captures `07` wrong code 400, `08` start 200).** The code is the **day's** code (the patient reads it from `GET /booking/booking/{id}`, capture `03`). Wrong-code and lock behaviour are the existing ones. The booking becomes `in_progress` and the day `in_progress`.

<!-- capture: 07-start-wrong-code.json response.body -->
```json
{
  "detail": "Incorrect visit code. 2 attempts left before the code is locked"
}
```

<!-- capture: 08-start.json response.body path=booking keys=status,actual_start_time,visit_day -->
```json
{
  "status": "in_progress",
  "actual_start_time": "2026-11-30T09:29:56.186380",
  "visit_day": {
    "day_index": 1,
    "day_date": "2030-01-01",
    "starts_at": "2026-11-30T09:59:55.696400",
    "ends_at": "2026-11-30T13:59:55.696400",
    "status": "in_progress",
    "days_total": 3,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 3
  }
}
```

**Start is time-gated for a series (capture `12`, 409).** Not before 60 minutes before the day's start (`ARRIVAL_EARLIEST_MINUTES_BEFORE`). An ordinary booking has no such gate. After a completed day the current day is the next one, so a tap on "start" before that day's gate answers this:

<!-- capture: 12-start-too-early-refused.json response.body -->
```json
{
  "detail": {
    "code": "visit_day_not_started_yet",
    "message": "This visit day starts later. You can start it from 60 minutes before it begins"
  }
}
```

**Cancel (drop out) while a day is in progress is refused (capture `09`, 409).** Between days it is allowed and means "I can't do the **remaining** days": the series is offered to someone else (see 6). The app must not offer "cancel" as a one-tap action on a series without saying so.

<!-- capture: 09-cancel-while-in-progress-refused.json response.body -->
```json
{
  "detail": {
    "code": "visit_day_in_progress",
    "message": "Finish today's visit first, or contact support"
  }
}
```

**Complete a day (capture `10`, 200).** The booking goes **back to `accepted`**, its window and code move to the **next** day, and `visit_day` is now the next day with `days_completed` increased. Do not show the "you have ended your appointment" page as if the booking were over: use `status` to tell (see 5). No earning is credited yet.

<!-- capture: 10-complete-day-1.json response.body path=booking keys=status,scheduled_date,scheduled_end_date,arrived_at,actual_end_time,visit_day -->
```json
{
  "status": "accepted",
  "scheduled_date": "2026-12-01T09:59:55.696400",
  "scheduled_end_date": "2026-12-01T13:59:55.696400",
  "arrived_at": null,
  "actual_end_time": "2026-11-30T09:29:56.212601",
  "visit_day": {
    "day_index": 2,
    "day_date": "2030-01-02",
    "starts_at": "2026-12-01T09:59:55.696400",
    "ends_at": "2026-12-01T13:59:55.696400",
    "status": "scheduled",
    "days_total": 3,
    "days_completed": 1,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 2
  }
}
```

**Complete the last day (capture `16`, 200).** `status` is `completed`, `visit_day` is that last day with `days_remaining: 0`, and the series' one earning exists (`caregiver_earning`, here 70% of the booking's service fee).

<!-- capture: 16-complete-last-day-closes-the-series.json response.body path=booking keys=status,visit_day,caregiver_earning,actual_start_time,actual_end_time -->
```json
{
  "status": "completed",
  "visit_day": {
    "day_index": 3,
    "day_date": "2030-01-03",
    "starts_at": "2026-11-30T09:39:56.510339",
    "ends_at": "2026-11-30T13:39:56.510339",
    "status": "completed",
    "days_total": 3,
    "days_completed": 3,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 0
  },
  "caregiver_earning": 63000.0,
  "actual_start_time": "2026-11-30T05:29:56.535098",
  "actual_end_time": "2026-11-30T09:29:56.549174"
}
```

### 3.4 Today's visit on Home (capture `11`, 200)

After day 1 the home shows the booking with its **next** day. It is in `today_visits` when the current day starts before tomorrow (local time), else in `upcoming_visits`; the entry carries `recurrence` and `visit_day`.

<!-- capture: 11-home-after-day-1.json response.body keys=today_visits,upcoming_visits -->
```json
{
  "today_visits": [],
  "upcoming_visits": [
    {
      "id": "5496b838-3420-4680-9c08-4e294ca85417",
      "booking_code": "ALYJ7U61",
      "service_type": "nurse",
      "status": "accepted",
      "dispatch_state": "matched",
      "scheduled_date": "2026-12-01T09:59:55.696400",
      "scheduled_end_date": "2026-12-01T13:59:55.696400",
      "duration_minutes": 240,
      "duration_hours": 4,
      "patient_name": "Test Patient",
      "patient_address": "1 Test Close, Lekki",
      "patient_city": "Lagos",
      "patient_state": "Lagos",
      "recurrence": {
        "pattern": "dates",
        "dates": [
          "2030-01-01",
          "2030-01-02",
          "2030-01-03"
        ],
        "start_local": "09:00",
        "minutes_per_day": 240,
        "tz": "Africa/Lagos",
        "start_date": "2030-01-01",
        "end_date": "2030-01-03",
        "visit_days": 3
      },
      "visit_day": {
        "day_index": 2,
        "day_date": "2030-01-02",
        "starts_at": "2026-12-01T09:59:55.696400",
        "ends_at": "2026-12-01T13:59:55.696400",
        "status": "scheduled",
        "days_total": 3,
        "days_completed": 1,
        "days_missed": 0,
        "days_cancelled": 0,
        "days_remaining": 2
      }
    }
  ]
}
```

## 4. The patient

* **Visit code (capture `03`, 200).** `GET /booking/booking/{id}` returns `visit_code` as for any booking (while `accepted` / `en_route`), and for a series it is **today's** code. It is a different code each day: never cache it across days.

<!-- capture: 03-patient-reads-todays-code.json response.body keys=status,visit_code,visit_day,scheduled_date -->
```json
{
  "status": "accepted",
  "visit_code": "0822",
  "visit_day": {
    "day_index": 1,
    "day_date": "2030-01-01",
    "starts_at": "2026-11-30T09:59:55.696400",
    "ends_at": "2026-11-30T13:59:55.696400",
    "status": "scheduled",
    "days_total": 3,
    "days_completed": 0,
    "days_missed": 0,
    "days_cancelled": 0,
    "days_remaining": 3
  },
  "scheduled_date": "2026-11-30T09:59:55.696400"
}
```

* **Reschedule is refused (capture `14`, 409).** `can_reschedule` is `false` on the patient's booking list for a series.

<!-- capture: 14-patient-reschedule-refused.json response.body -->
```json
{
  "detail": {
    "code": "series_not_reschedulable",
    "message": "A recurring booking cannot be moved as a whole. You can move one visit day at a time, or contact support to change all its days."
  }
}
```

* **Cancel is refused (capture `15`, 409)** on both `GET /booking/{id}/cancel-terms` and `POST /booking/{id}/cancel`. The money of a package belongs to its order, which routes cancellation later. Do not draw a Cancel button for a booking with `recurrence`; show "Contact support".

<!-- capture: 15-patient-cancel-terms-refused.json response.body -->
```json
{
  "detail": {
    "code": "series_not_cancellable_by_patient",
    "message": "A recurring booking cannot be cancelled here. Please contact support."
  }
}
```

## 5. State machines and polling

**Booking `status`, mirrored from the current day:**

| Booking `status` | Meaning for a series | What the caregiver app shows |
|---|---|---|
| `pending` | waiting for a caregiver (also after a drop-out: the remaining days are offered again) | offer |
| `accepted` | accepted; between days, or the current day not set out yet | On my way step for the current day |
| `en_route` | on my way / arrived for the current day | code step |
| `in_progress` | the current day is under way | in-progress step |
| `completed` | **every day is done** (at least one was worked) | the clocked-out page |
| `cancelled` | an admin cancelled it, or **no day was attended** (`cancel_reason` `series_not_attended`) | closed |

**A day's status** (admin `visit_days[].status`): `scheduled` -> `in_progress` -> `completed`; `scheduled` -> `missed` (nobody started it an hour after it ended); `scheduled` -> `cancelled` (an admin cancelled the booking).

**After `complete` use the response's `status`:** `accepted` means "this day is done, the series goes on" (show `visit_day` as the NEXT day: its `starts_at`, "Day N of M"); `completed` means the series is over. Poll the booking as for any visit (about every 20 seconds while a visit is active; the home about every 20 to 60 seconds).

## 6. UX consequences the FE must surface

* **Pay arrives once, at the end.** The caregiver's earning is credited when the **last** day closes, not per day. After a day that is not the last, say so ("your pay for this booking is credited once, when its last visit day is finished"). It can be **held for Finance review** if fewer than 50% of the scheduled days were attended or the series changed hands: the existing "under review" wording applies.
* **A new code every day, and a gate.** The patient must open the code each day; the caregiver cannot start until 60 minutes before the day's start.
* **A missed day is not announced.** An hour after a day ends with no start it becomes `missed` and the booking moves on to the next day. There is no push or feed event for it yet (a follow-up); the caregiver sees the day counter move.
* **Drop-out between days hands over the REMAINING days**, never the completed ones; the same person is not offered the series again; the patient is not notified yet (follow-up). While a day is in progress it is refused (capture `09`).
* **No whole-series reschedule, no patient cancel** for a series (captures `14`, `15`): both route to support. One visit DAY can be moved: [series reschedule guide](fe-integration-guide-patient-series-reschedule.md).
* **Chat is one thread for the series** and stays open until 24 hours after the **last** day. A caregiver can start a note during a day and for the usual grace (120 minutes) after **any** day ends.
* **The offer says what accepting commits to** (`recurrence.visit_days`, `minutes_per_day`): show it before Accept.

## 7. Admin

`GET /admin/bookings/{id}` gains `recurrence` and `visit_days` (capture `13`, 200, after day 1; capture `17` after the series closes). `status` and `scheduled_date` describe the **current** day. `available_actions` is unchanged except that `correct_status` is **refused** for a series (409, "A recurring booking moves day by day: its status cannot be corrected as a whole"): the console should hide it when `recurrence` is not null. Admin **cancel** works and cancels the days that have not happened; **assign** and **reassign** work on the whole series (the current day gets the new code).

<!-- capture: 13-admin-detail.json response.body keys=status,scheduled_date,recurrence,visit_days,available_actions -->
```json
{
  "status": "accepted",
  "scheduled_date": "2026-12-01T09:59:55.696400",
  "recurrence": {
    "pattern": "dates",
    "dates": [
      "2030-01-01",
      "2030-01-02",
      "2030-01-03"
    ],
    "start_local": "09:00",
    "minutes_per_day": 240,
    "tz": "Africa/Lagos",
    "start_date": "2030-01-01",
    "end_date": "2030-01-03",
    "visit_days": 3
  },
  "visit_days": [
    {
      "day_index": 1,
      "day_date": "2030-01-01",
      "starts_at": "2026-11-30T09:59:55.696400",
      "ends_at": "2026-11-30T13:59:55.696400",
      "status": "completed",
      "caregiver_id": "deac21f3-3d78-4b24-bbee-c99bb6f73f6b",
      "on_my_way_at": "2026-11-30T09:29:56.132589",
      "arrived_at": "2026-11-30T09:29:56.152947",
      "actual_start_time": "2026-11-30T09:29:56.186380",
      "actual_end_time": "2026-11-30T09:29:56.212601"
    },
    {
      "day_index": 2,
      "day_date": "2030-01-02",
      "starts_at": "2026-12-01T09:59:55.696400",
      "ends_at": "2026-12-01T13:59:55.696400",
      "status": "scheduled",
      "caregiver_id": null,
      "on_my_way_at": null,
      "arrived_at": null,
      "actual_start_time": null,
      "actual_end_time": null
    },
    {
      "day_index": 3,
      "day_date": "2030-01-03",
      "starts_at": "2026-12-02T09:59:55.696400",
      "ends_at": "2026-12-02T13:59:55.696400",
      "status": "scheduled",
      "caregiver_id": null,
      "on_my_way_at": null,
      "arrived_at": null,
      "actual_start_time": null,
      "actual_end_time": null
    }
  ],
  "available_actions": [
    "reassign",
    "cancel",
    "correct_status"
  ]
}
```

<!-- capture: 17-admin-detail-after-close.json response.body keys=status,recurrence,visit_days -->
```json
{
  "status": "completed",
  "recurrence": {
    "pattern": "dates",
    "dates": [
      "2030-01-01",
      "2030-01-02",
      "2030-01-03"
    ],
    "start_local": "09:00",
    "minutes_per_day": 240,
    "tz": "Africa/Lagos",
    "start_date": "2030-01-01",
    "end_date": "2030-01-03",
    "visit_days": 3
  },
  "visit_days": [
    {
      "day_index": 1,
      "day_date": "2030-01-01",
      "starts_at": "2026-11-30T09:59:55.696400",
      "ends_at": "2026-11-30T13:59:55.696400",
      "status": "completed",
      "caregiver_id": "deac21f3-3d78-4b24-bbee-c99bb6f73f6b",
      "on_my_way_at": "2026-11-30T09:29:56.132589",
      "arrived_at": "2026-11-30T09:29:56.152947",
      "actual_start_time": "2026-11-30T09:29:56.186380",
      "actual_end_time": "2026-11-30T09:29:56.212601"
    },
    {
      "day_index": 2,
      "day_date": "2030-01-02",
      "starts_at": "2026-11-30T09:39:56.412014",
      "ends_at": "2026-11-30T13:39:56.412014",
      "status": "completed",
      "caregiver_id": "deac21f3-3d78-4b24-bbee-c99bb6f73f6b",
      "on_my_way_at": null,
      "arrived_at": null,
      "actual_start_time": "2026-11-30T05:29:56.467685",
      "actual_end_time": "2026-11-30T09:29:56.486477"
    },
    {
      "day_index": 3,
      "day_date": "2030-01-03",
      "starts_at": "2026-11-30T09:39:56.510339",
      "ends_at": "2026-11-30T13:39:56.510339",
      "status": "completed",
      "caregiver_id": "deac21f3-3d78-4b24-bbee-c99bb6f73f6b",
      "on_my_way_at": null,
      "arrived_at": null,
      "actual_start_time": "2026-11-30T05:29:56.535098",
      "actual_end_time": "2026-11-30T09:29:56.549174"
    }
  ]
}
```

## 8. Verification table

| Behaviour | Status |
|---|---|
| Offer carries `recurrence` on home (capture 01) | verified live |
| Accept once; booking carries `recurrence` and `visit_day` (02) | verified live |
| Patient reads today's code; stale-day 409 `visit_day_not_current` (03, 04) | verified live |
| on my way, arrived, wrong code, start (05 to 08) | verified live |
| Start gate 409 `visit_day_not_started_yet`; cancel in progress 409 `visit_day_in_progress` (12, 09) | verified live |
| Complete a day: booking back to `accepted`, next day mirrored (10); home shows the next day (11) | verified live |
| Complete the last day: `completed`, one earning (16); admin detail days (13, 17) | verified live |
| Reschedule and patient cancel refusals (14, 15) | verified live |
| Missed-day sweep, attendance hold (incl. exactly 50%), drop-out and replacement, changed-hands hold, unstaffed tail, admin cancel, admin assign, admin `correct_status` refusal, chat and note windows | **tested in pytest only (`app/tests/test_recurring_visits.py`), not captured**: the clock-driven and multi-caregiver paths need time travel or two sessions, so the shapes are the ones above and no new body is introduced |
| A new visit code is issued each time a day becomes the current one (right after the previous day closes) | tested in pytest (`test_a_whole_day...` asserts the next day's code differs); not captured as a separate body (the patient's `visit_code` simply changes) |
| Per-day notifications to the patient (`visit_started` / `visit_completed` keyed per day) | **not captured** (outbox events, no HTTP shape) |
| The caregiver app's screens | **not run on a device**; see the app PR |
| A series created from a patient order | **cannot be exercised**: no route creates one yet (the care-packages orders slice) |
