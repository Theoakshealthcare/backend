# FE integration guide: care packages, specialist and add-on visits (patient app, caregiver app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-visits` (slice 5, migration `0048`) of care packages; [design](plans/2026-11-30-care-packages.md) (sections 3.4, 4, 7, 8, 11, 14), [SOP](sop/2026-12-01-care-package-visits.md). Selling and paying is [its own guide](fe-integration-guide-patient-care-package-orders.md); the carer and nurse positions are [the staffing guide](fe-integration-guide-patient-care-package-staffing.md) |
| **Audience** | `apps/patient` ("Your visits" on a paid package), the caregiver app (how a specialist offer reads), the admin console (the visits queue, setting a date, skipping, assigning) |
| **Base URL** | every path starts with `/api/v1`; every call needs `Authorization: Bearer <access token>`: a **patient** token for section 2, a **caregiver** token for section 3, an **admin** token for section 4 |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-package-visits/`](fe-captures/patient-care-package-visits/), written by `scripts/capture_care_package_visits.py` against the running API and Postgres. **Paystack was a local fake.** Three things were SIMULATED and are labelled in the captures: the passing of the dispatch window (the real dispatch tick run in the script with a clock 31 minutes ahead), a visit that has started (the booking was put in progress in the database; the completion after it is the real caregiver action), and the end of the month (the real lapse sweep run in the script with a clock after the month). `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed with `first=` / `keys=` and say so. IDs, codes and dates change on every capture run; the personal data is placeholder |

## 1. What this is, in the app's terms

Some packages include **specialist visits** a month (Carers Gold: one nutritionist OR physiotherapist visit; Combo Premium: two of each, and so on) and a patient can buy **add-on visits** (a monthly doctor visit, a monthly nurse visit). When the order is **paid**, the server creates one **visit** for each of them, for every month of the term, all with no date. **Oakly sets the date** after speaking to the patient (the patient cannot pick one in the app yet); the server then creates a booking of that provider type and offers it to nearby, approved providers who hold the skill (a physiotherapist visit goes to physiotherapists, never to a nurse), like any booking request.

Nothing is sent by the patient app to make any of this happen. The patient app only **reads**: `GET /packages/orders/{id}/visits`.

### Visit `status` (what the patient app shows in each)

| `status` | Meaning | Patient app |
|---|---|---|
| `pending_schedule` | Paid, no date yet | "Oakly will contact you to agree a date" (show the month it belongs to). **Not an error and not a delay to apologise for** |
| `dispatching` | A date is set; a provider is being found (`scheduled_for` is set, `provider_name` is `null`). Also what you see again if the provider dropped out and a replacement is being found | The date, and "Finding your {kind_label}" |
| `unfilled` | Nobody accepted in time; Oakly's team is assigning someone by hand | Same as `dispatching`: do **not** show a failure |
| `scheduled` | A provider accepted (`provider_name` is set) | The date and the provider's name, with a way into the visit (`booking_id`: chat, visit code, tracking, like any booking) |
| `done` | The visit took place | "Completed" |
| `skipped` | Oakly recorded that the visit will not happen (the patient declined or was away) | "Skipped". The reason is **not** sent to the patient app |
| `lapsed` | The month ended and nobody took the visit | "This month's {kind_label} visit did not take place. Please contact support." **Explicit instruction**: a lapsed visit is not refunded or credited automatically; support decides, so the app must not promise either |

## 2. Patient app: reading the visits

`GET /packages/orders/{id}/visits` (patient token; the order must be the patient's own). An order that is not paid has none yet:

<!-- capture: 002-visits-unpaid.json response.body -->
```json
{
  "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
  "order_code": "PKG-O5L9AA8B",
  "visits": []
}
```

Another patient's order is a 404 (never 403), so an id reveals nothing. Note the error body: `detail` is an **object** with `code` and `message`.

<!-- capture: 003-error-visits-other-patient.json response.body -->
```json
{
  "detail": {
    "code": "order_not_found",
    "message": "We could not find that order."
  }
}
```

Right after the payment (the webhook creates the rows in the same step; a Carers Gold order with the doctor add-on over two months): four visits, all `pending_schedule`.

<!-- capture: 005-visits-paid.json response.body -->
```json
{
  "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
  "order_code": "PKG-O5L9AA8B",
  "visits": [
    {
      "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
      "month_index": 1,
      "kind": "doctor",
      "kind_label": "Doctor",
      "source": "addon",
      "status": "pending_schedule",
      "scheduled_for": null,
      "provider_name": null,
      "booking_id": null
    },
    {
      "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
      "month_index": 1,
      "kind": "physiotherapist",
      "kind_label": "Physiotherapist",
      "source": "plan",
      "status": "pending_schedule",
      "scheduled_for": null,
      "provider_name": null,
      "booking_id": null
    },
    {
      "id": "2bcef787-896d-41c5-bc72-5cdf90581915",
      "month_index": 2,
      "kind": "doctor",
      "kind_label": "Doctor",
      "source": "addon",
      "status": "pending_schedule",
      "scheduled_for": null,
      "provider_name": null,
      "booking_id": null
    },
    {
      "id": "71eb98b1-f185-4334-bc8f-d8b836d8bd2e",
      "month_index": 2,
      "kind": "physiotherapist",
      "kind_label": "Physiotherapist",
      "source": "plan",
      "status": "pending_schedule",
      "scheduled_for": null,
      "provider_name": null,
      "booking_id": null
    }
  ]
}
```

When Oakly sets a date the visit becomes `dispatching`, and `booking_id` and `scheduled_for` are set (UTC, no `Z` suffix: parse as UTC):

<!-- capture: 015-visits-dispatching.json response.body path=visits first=2 -->
```json
[
  {
    "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
    "month_index": 1,
    "kind": "doctor",
    "kind_label": "Doctor",
    "source": "addon",
    "status": "pending_schedule",
    "scheduled_for": null,
    "provider_name": null,
    "booking_id": null
  },
  {
    "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
    "month_index": 1,
    "kind": "physiotherapist",
    "kind_label": "Physiotherapist",
    "source": "plan",
    "status": "dispatching",
    "scheduled_for": "2026-12-04T10:00:00",
    "provider_name": null,
    "booking_id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb"
  }
]
```

When a provider accepts it is `scheduled` with the provider's name:

<!-- capture: 018-visits-scheduled.json response.body path=visits first=2 -->
```json
[
  {
    "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
    "month_index": 1,
    "kind": "doctor",
    "kind_label": "Doctor",
    "source": "addon",
    "status": "pending_schedule",
    "scheduled_for": null,
    "provider_name": null,
    "booking_id": null
  },
  {
    "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
    "month_index": 1,
    "kind": "physiotherapist",
    "kind_label": "Physiotherapist",
    "source": "plan",
    "status": "scheduled",
    "scheduled_for": "2026-12-04T10:00:00",
    "provider_name": "Placeholder Physio One",
    "booking_id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb"
  }
]
```

If the provider cancels before the visit, the SAME booking is offered to others: the visit goes back to `dispatching` with no `provider_name`. Nothing is refunded and the package is untouched:

<!-- capture: 024-visits-after-dropout.json response.body path=visits first=2 -->
```json
[
  {
    "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
    "month_index": 1,
    "kind": "doctor",
    "kind_label": "Doctor",
    "source": "addon",
    "status": "pending_schedule",
    "scheduled_for": null,
    "provider_name": null,
    "booking_id": null
  },
  {
    "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
    "month_index": 1,
    "kind": "physiotherapist",
    "kind_label": "Physiotherapist",
    "source": "plan",
    "status": "dispatching",
    "scheduled_for": "2026-12-04T10:00:00",
    "provider_name": null,
    "booking_id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb"
  }
]
```

The whole package at the end of the term (month 1: the doctor add-on `scheduled`, the physiotherapist visit `done`; month 2: the doctor add-on `skipped`, the physiotherapist visit `lapsed`):

<!-- capture: 040-visits-final.json response.body -->
```json
{
  "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
  "order_code": "PKG-O5L9AA8B",
  "visits": [
    {
      "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
      "month_index": 1,
      "kind": "doctor",
      "kind_label": "Doctor",
      "source": "addon",
      "status": "scheduled",
      "scheduled_for": "2026-12-06T10:00:00",
      "provider_name": "Placeholder Doctor",
      "booking_id": "0d633915-e2b3-482c-bbdb-0569b8e7b9e0"
    },
    {
      "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
      "month_index": 1,
      "kind": "physiotherapist",
      "kind_label": "Physiotherapist",
      "source": "plan",
      "status": "done",
      "scheduled_for": "2026-12-04T10:00:00",
      "provider_name": "Placeholder Physio Two",
      "booking_id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb"
    },
    {
      "id": "2bcef787-896d-41c5-bc72-5cdf90581915",
      "month_index": 2,
      "kind": "doctor",
      "kind_label": "Doctor",
      "source": "addon",
      "status": "skipped",
      "scheduled_for": null,
      "provider_name": null,
      "booking_id": null
    },
    {
      "id": "71eb98b1-f185-4334-bc8f-d8b836d8bd2e",
      "month_index": 2,
      "kind": "physiotherapist",
      "kind_label": "Physiotherapist",
      "source": "plan",
      "status": "lapsed",
      "scheduled_for": null,
      "provider_name": null,
      "booking_id": null
    }
  ]
}
```

### Field-nesting traps and rules the patient app must follow

1. **`booking_id` is `null` unless the visit has a live booking.** It is `null` for `pending_schedule`, `skipped` and `lapsed`, set for `dispatching`, `unfilled`, `scheduled`, `done`. Use it to open the visit's chat, visit code and tracking exactly as for any booking.
2. **`scheduled_for` is `null` until a date is set** and stays set after `done`. For `skipped` and `lapsed` it is `null`.
3. **`kind` is the machine value** (`nutritionist`, `physiotherapist`, `doctor`, `nurse`); show **`kind_label`** ("Nutritionist / Dietitian", "Physiotherapist", "Doctor", "Nurse"). The PDF's dietitian and nutritionist are one provider type.
4. **`source`** is `plan` (included in the package) or `addon` (bought as a monthly add-on); an add-on is a separate visit from the plan's.
5. **The visits are not part of the order response**: the order, `care_team` and `staffing` of the staffing guide are unchanged. Poll `GET .../visits` every 30 to 60 seconds only while the patient is looking at the screen.
6. **The visit's booking is a normal booking to the patient's other screens.** `GET /booking/booking/{booking_id}` shows its `total_amount`, `service_fee` and `platform_fee` as **0**: the provider's pay is never a price the patient paid (the order is). Do not show those numbers for a booking that belongs to a package.

<!-- capture: 022-patient-booking-view.json response.body keys=id,booking_code,service_type,assistance_type,status,payment_status,total_amount,service_fee,platform_fee,scheduled_date,duration_minutes -->
```json
{
  "id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb",
  "booking_code": "K136NMFD",
  "service_type": "physiotherapist",
  "assistance_type": "Care package visit: Physiotherapist",
  "status": "accepted",
  "payment_status": "paid",
  "total_amount": 0.0,
  "service_fee": 0.0,
  "platform_fee": 0.0,
  "scheduled_date": "2026-12-04T10:00:00",
  "duration_minutes": 60
}
```

7. **The patient cannot cancel or move a visit** from the booking screens. Both calls answer `409` with `detail.code` `package_booking` (the order owns the money; support changes a visit). Hide the cancel and reschedule buttons for a booking that belongs to a package, and if they are called anyway show the `message`:

<!-- capture: 020-error-patient-cancel-visit.json response.body -->
```json
{
  "detail": {
    "code": "package_booking",
    "message": "This visit belongs to your care package, so it cannot be cancelled here. Please contact support."
  }
}
```

<!-- capture: 021-error-patient-reschedule-visit.json response.body -->
```json
{
  "detail": {
    "code": "package_booking",
    "message": "This visit belongs to your care package, so it cannot be moved here. Please contact support."
  }
}
```

## 3. Caregiver app: how a specialist offer reads

A specialist or add-on visit reaches an approved provider who holds the visit's skill as an ordinary booking request. The notification `title` is `New care package slot` and the `message` names the package order and the date (an ordinary offer says `New Booking Request`). The offered booking has `service_type` of the visit's kind, `duration_minutes` 60 and `assistance_type` "Care package visit: {kind label}", no `recurrence`, and its `total_amount` and `service_fee` are the provider's pay for the visit (the caregiver sees it; the patient never does).

<!-- capture: 016-provider-notifications.json response.body path=0 keys=id,booking_id,title,message,notification_type,response -->
```json
{
  "id": "3a16ebc7-342a-48fe-b641-719511e5ed22",
  "booking_id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb",
  "title": "New care package slot",
  "message": "Care package: Physiotherapist visit for PKG-O5L9AA8B, Fri 04 Dec - 0.22km away, ETA 5 min",
  "notification_type": "new_booking",
  "response": null
}
```

Accepting, declining, going to the visit, the visit code, notes and completing are **unchanged**: every booking action works on it. The provider's earning is credited by the existing earnings machinery when the visit completes (the whole pay, no platform fee on top). A provider who cancels before the visit has started reopens the visit for a replacement; nothing is refunded and the patient's order is untouched:

<!-- capture: 023-provider-drops-out.json response.body keys=message -->
```json
{
  "message": "Booking cancel successfully"
}
```

The caregiver app has **no package field on the booking payload yet**: the package is only visible in the notification text.

## 4. Admin console

All routes are `/api/v1/admin/packages/visits...`. Reading needs `bookings.read`; setting a date needs `bookings.dispatch`; skipping needs `bookings.cancel`; assigning a provider is the **existing** `POST /admin/bookings/{booking_id}/assign` on the visit's `booking_id`.

### 4.1 The queue

`GET /admin/packages/visits` lists what needs an admin first: `unfilled` (nobody accepted), `pending_schedule` (no date: nearest month end first), then `dispatching`. Filters: `status` (any visit status; `lapsed`, `scheduled`, `done` and `skipped` are only listed when asked for), `order_id`, `kind`, `limit` (1 to 100), `offset`. The patient is masked without `people.pii` (a Support admin below). `month_starts_on` / `month_ends_on` is the window the date must fall in; a visit nobody took lapses a few hours after `month_ends_on`.

<!-- capture: 006-admin-queue.json response.body path=items first=2 -->
```json
[
  {
    "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
    "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
    "order_code": "PKG-O5L9AA8B",
    "month_index": 1,
    "months_total": 2,
    "month_starts_on": "2026-12-02",
    "month_ends_on": "2027-01-01",
    "kind": "doctor",
    "source": "addon",
    "status": "pending_schedule",
    "needs_date": true,
    "required_skill": "doctor",
    "scheduled_for": null,
    "duration_minutes": 60,
    "provider_pay_kobo": 4000000,
    "patient": {
      "id": "e2503e25-3164-4311-a43b-c55bc661c301",
      "full_name": "Placeholder P.",
      "phone": "+234****5001",
      "masked": true
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": null,
    "booking_code": null,
    "dispatch_state": null,
    "caregiver_id": null,
    "caregiver_name": null,
    "skipped_reason": null,
    "lapsed_at": null,
    "label": "PKG-O5L9AA8B: Doctor visit (addon), month 1 of 2"
  },
  {
    "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
    "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
    "order_code": "PKG-O5L9AA8B",
    "month_index": 1,
    "months_total": 2,
    "month_starts_on": "2026-12-02",
    "month_ends_on": "2027-01-01",
    "kind": "physiotherapist",
    "source": "plan",
    "status": "pending_schedule",
    "needs_date": true,
    "required_skill": "physiotherapist",
    "scheduled_for": null,
    "duration_minutes": 60,
    "provider_pay_kobo": 5866666,
    "patient": {
      "id": "e2503e25-3164-4311-a43b-c55bc661c301",
      "full_name": "Placeholder P.",
      "phone": "+234****5001",
      "masked": true
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": null,
    "booking_code": null,
    "dispatch_state": null,
    "caregiver_id": null,
    "caregiver_name": null,
    "skipped_reason": null,
    "lapsed_at": null,
    "label": "PKG-O5L9AA8B: Physiotherapist visit (plan), month 1 of 2"
  }
]
```

<!-- capture: 007-admin-queue-doctor-only.json response.body keys=total,limit,offset -->
```json
{
  "total": 2,
  "limit": 4,
  "offset": 0
}
```

A status that does not exist is a plain FastAPI 422 (**`detail` is a list** here, unlike the object of the business errors):

<!-- capture: 008-error-admin-queue-bad-status.json response.body -->
```json
{
  "detail": [
    {
      "type": "string_pattern_mismatch",
      "loc": [
        "query",
        "status"
      ],
      "msg": "String should match pattern '^(pending_schedule|dispatching|scheduled|done|skipped|lapsed|unfilled)$'",
      "input": "bogus",
      "ctx": {
        "pattern": "^(pending_schedule|dispatching|scheduled|done|skipped|lapsed|unfilled)$"
      }
    }
  ]
}
```

### 4.2 Set the date

`PUT /admin/packages/visits/{id}` with `{"scheduled_for": "<ISO 8601 datetime>"}` (an offset or UTC; stored as UTC). Only a `pending_schedule` visit can be dated. The date must be at least 30 minutes ahead and inside the visit's own month. The server creates the booking and offers it; the answer is the visit in the queue's shape. **Explicit instruction:** show the admin `month_starts_on` to `month_ends_on` next to the date picker, because a date outside it is refused.

<!-- capture: 013-admin-set-date.json request.body -->
```json
{
  "scheduled_for": "2026-12-04T10:00:00Z"
}
```

<!-- capture: 013-admin-set-date.json response.body -->
```json
{
  "id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
  "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
  "order_code": "PKG-O5L9AA8B",
  "month_index": 1,
  "months_total": 2,
  "month_starts_on": "2026-12-02",
  "month_ends_on": "2027-01-01",
  "kind": "physiotherapist",
  "source": "plan",
  "status": "dispatching",
  "needs_date": false,
  "required_skill": "physiotherapist",
  "scheduled_for": "2026-12-04T10:00:00",
  "duration_minutes": 60,
  "provider_pay_kobo": 5866666,
  "patient": {
    "id": "e2503e25-3164-4311-a43b-c55bc661c301",
    "full_name": "Placeholder Patient",
    "phone": "+2340000325001",
    "masked": false
  },
  "city": "Lagos",
  "state": "Lagos",
  "booking_id": "f6c0b95a-73dd-43c5-adeb-0f0de6de7ddb",
  "booking_code": "K136NMFD",
  "dispatch_state": "dispatching",
  "caregiver_id": null,
  "caregiver_name": null,
  "skipped_reason": null,
  "lapsed_at": null,
  "label": "PKG-O5L9AA8B: Physiotherapist visit (plan), month 1 of 2"
}
```

The refusals. Business errors have `detail` as an object with `code` and `message`; the permission error has `detail` as a **plain string**:

<!-- capture: 009-error-support-cannot-date.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: bookings.dispatch"
}
```

<!-- capture: 010-error-date-in-the-past.json response.body -->
```json
{
  "detail": {
    "code": "date_in_past",
    "message": "Choose a date and time at least 30 minutes from now."
  }
}
```

<!-- capture: 011-error-date-outside-month.json response.body -->
```json
{
  "detail": {
    "code": "date_outside_month",
    "message": "This is the visit of month 1: choose a day from 2026-12-02 to 2027-01-01."
  }
}
```

<!-- capture: 012-error-visit-not-found.json response.body -->
```json
{
  "detail": {
    "code": "visit_not_found",
    "message": "Visit not found"
  }
}
```

<!-- capture: 014-error-date-again.json response.body -->
```json
{
  "detail": {
    "code": "visit_not_schedulable",
    "message": "This visit already has a date and is being offered to providers."
  }
}
```

The other codes of this route (**not captured live, they need a broken order**): `409 order_not_active` (the order is not active and paid), `409 order_has_no_address` (the patient's care address was erased), and `409 visit_not_schedulable` for every state other than `pending_schedule` (the `message` names the state). To change a date, cancel the visit's booking in the booking console: the visit goes back to `pending_schedule` (no date, no booking) and can be dated again, which makes a new booking.

### 4.3 Nobody accepted: assign by hand

After the dispatch window the visit is `unfilled`. The existing assign action takes the visit's **`booking_id`** and refuses a caregiver who lacks the visit's skill, forced or not (the `detail` is a plain string):

<!-- capture: 027-admin-queue-unfilled.json response.body path=items first=1 -->
```json
[
  {
    "id": "2f56b2b5-d37f-4655-8e85-46045535ba04",
    "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
    "order_code": "PKG-O5L9AA8B",
    "month_index": 1,
    "months_total": 2,
    "month_starts_on": "2026-12-02",
    "month_ends_on": "2027-01-01",
    "kind": "doctor",
    "source": "addon",
    "status": "unfilled",
    "needs_date": false,
    "required_skill": "doctor",
    "scheduled_for": "2026-12-06T10:00:00",
    "duration_minutes": 60,
    "provider_pay_kobo": 4000000,
    "patient": {
      "id": "e2503e25-3164-4311-a43b-c55bc661c301",
      "full_name": "Placeholder P.",
      "phone": "+234****5001",
      "masked": true
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": "0d633915-e2b3-482c-bbdb-0569b8e7b9e0",
    "booking_code": "BLLXUVDA",
    "dispatch_state": "unmatched",
    "caregiver_id": null,
    "caregiver_name": null,
    "skipped_reason": null,
    "lapsed_at": null,
    "label": "PKG-O5L9AA8B: Doctor visit (addon), month 1 of 2"
  }
]
```

<!-- capture: 028-error-assign-wrong-skill.json response.body -->
```json
{
  "detail": "This caregiver does not hold the doctor skill this care package visit needs"
}
```

<!-- capture: 029-admin-assign-doctor.json response.body keys=id,status,dispatch_state,caregiver_id -->
```json
{
  "id": "0d633915-e2b3-482c-bbdb-0569b8e7b9e0",
  "status": "accepted",
  "dispatch_state": "matched",
  "caregiver_id": "fdf19431-7870-4883-bf12-b31dc766e189"
}
```

The existing admin booking detail and queues label a visit's booking: `package.visit_id` and `visit_status` are set, and `package.slot_id` and `slot_status` are `null` (a staffing slot's booking is the other way round; `provider_kind` is the visit kind for a visit):

<!-- capture: 019-admin-booking-detail.json response.body path=package -->
```json
{
  "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
  "order_code": "PKG-O5L9AA8B",
  "slot_id": null,
  "visit_id": "50fbd75f-563f-4c26-80ff-a5d4eb5e3d91",
  "month_index": 1,
  "months_total": 2,
  "provider_kind": "physiotherapist",
  "ordinal": 1,
  "slot_status": null,
  "visit_status": "scheduled",
  "label": "PKG-O5L9AA8B: Physiotherapist visit, month 1 of 2"
}
```

### 4.4 Skip

`POST /admin/packages/visits/{id}/skip` with `{"reason": "..."}` (3 to 2000 characters) records that the visit will not happen (the patient declined or was away). Final. The visit's booking, if any, is cancelled with **no charge to anyone and no refund**, and a provider who had accepted it is told. Nothing is credited or refunded. It is audited. Refused once the visit has started or is closed.

<!-- capture: 036-admin-skip.json request.body -->
```json
{
  "reason": "Patient is away that month"
}
```

<!-- capture: 036-admin-skip.json response.body -->
```json
{
  "id": "2bcef787-896d-41c5-bc72-5cdf90581915",
  "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
  "order_code": "PKG-O5L9AA8B",
  "month_index": 2,
  "months_total": 2,
  "month_starts_on": "2027-01-02",
  "month_ends_on": "2027-02-01",
  "kind": "doctor",
  "source": "addon",
  "status": "skipped",
  "needs_date": false,
  "required_skill": "doctor",
  "scheduled_for": null,
  "duration_minutes": 60,
  "provider_pay_kobo": 4000000,
  "patient": {
    "id": "e2503e25-3164-4311-a43b-c55bc661c301",
    "full_name": "Placeholder Patient",
    "phone": "+2340000325001",
    "masked": false
  },
  "city": "Lagos",
  "state": "Lagos",
  "booking_id": null,
  "booking_code": null,
  "dispatch_state": null,
  "caregiver_id": null,
  "caregiver_name": null,
  "skipped_reason": "Patient is away that month",
  "lapsed_at": null,
  "label": "PKG-O5L9AA8B: Doctor visit (addon), month 2 of 2"
}
```

<!-- capture: 034-error-skip-too-short-reason.json response.body -->
```json
{
  "detail": [
    {
      "type": "string_too_short",
      "loc": [
        "body",
        "reason"
      ],
      "msg": "String should have at least 3 characters",
      "input": "x",
      "ctx": {
        "min_length": 3
      }
    }
  ]
}
```

<!-- capture: 035-error-support-cannot-skip.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: bookings.cancel"
}
```

<!-- capture: 037-error-skip-again.json response.body -->
```json
{
  "detail": {
    "code": "visit_already_closed",
    "message": "This visit was already skipped."
  }
}
```

<!-- capture: 038-error-skip-done-visit.json response.body -->
```json
{
  "detail": {
    "code": "visit_already_closed",
    "message": "This visit is already done."
  }
}
```

Also **not captured live** (it needs a visit that is part-way through): `409 visit_in_progress` ("This visit has started, so it cannot be skipped.").

### 4.5 Month end: a visit nobody took lapses

A visit still `pending_schedule`, `dispatching` or `unfilled` when its month ended (plus six hours) becomes `lapsed`: its booking, if any, is cancelled with no charge and no refund, and the admins who assign bookings get an e-mail naming the **order code** only. Nothing is refunded or credited automatically: an admin or Finance decides. A visit a provider **accepted** is never lapsed by the sweep. Lapsed visits stay in the queue under `status=lapsed`:

<!-- capture: 041-admin-queue-lapsed.json response.body path=items first=1 -->
```json
[
  {
    "id": "71eb98b1-f185-4334-bc8f-d8b836d8bd2e",
    "order_id": "496eb6f8-cb6a-461b-86a9-f81eea6c9e26",
    "order_code": "PKG-O5L9AA8B",
    "month_index": 2,
    "months_total": 2,
    "month_starts_on": "2027-01-02",
    "month_ends_on": "2027-02-01",
    "kind": "physiotherapist",
    "source": "plan",
    "status": "lapsed",
    "needs_date": false,
    "required_skill": "physiotherapist",
    "scheduled_for": null,
    "duration_minutes": 60,
    "provider_pay_kobo": 5866666,
    "patient": {
      "id": "e2503e25-3164-4311-a43b-c55bc661c301",
      "full_name": "Placeholder P.",
      "phone": "+234****5001",
      "masked": true
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": null,
    "booking_code": null,
    "dispatch_state": null,
    "caregiver_id": null,
    "caregiver_name": null,
    "skipped_reason": null,
    "lapsed_at": "2027-02-02T06:00:00",
    "label": "PKG-O5L9AA8B: Physiotherapist visit (plan), month 2 of 2"
  }
]
```

**Explicit instruction for the console:** a `lapsed` visit needs a human decision (credit, extension, or nothing); show it prominently on the order. There is no endpoint for the decision yet.

## 5. States and polling

| Who | What to poll | Cadence |
|---|---|---|
| Patient app, on the "Your visits" screen only | `GET /packages/orders/{id}/visits` | every 30 to 60 seconds while visible |
| Admin console, queue screen | `GET /admin/packages/visits` | on open and on demand; a visit needs an admin only in `pending_schedule` and `unfilled` |

State machine: `pending_schedule` (admin sets a date) to `dispatching` (a provider accepts) to `scheduled` (the visit completes) to `done`. Side exits: `dispatching` to `unfilled` (dispatch ended with nobody) back to `scheduled` (admin assigns); `scheduled` back to `dispatching` (the provider dropped out); a booking cancelled in the console back to `pending_schedule`; `skipped` and `lapsed` from the states above, final.

## 6. Verification table

| Behaviour | Verified |
|---|---|
| Rows created at payment for every month, the visit kind of the patient's pick, add-on rows | verified live (captures 004, 005) and by tests (`test_care_package_visits.py`) |
| Patient read, empty before payment, another patient's order is 404 | verified live (002, 003) |
| Admin queue, filters, masking for Support, bad status 422 | verified live (006 to 008) |
| Setting a date, the refusals (past, outside the month, already dated, no permission, unknown id) | verified live (009 to 014) |
| The offer reaches only a provider with the skill; its text | verified live (016) and by tests (a nurse is not offered a physiotherapist visit) |
| Accept to `scheduled`; completion to `done` | verified live (017, 018, 032, 033). The visit's START was simulated in the database; the completion is the real action |
| Drop-out reopens the same booking, no refund | verified live (023 to 025) and by tests (no `Refund` row, no `refund_required`) |
| Nobody accepted: `unfilled`, wrong-skill assignment refused, assignment by a Super Admin | verified live (026 to 030). The passing of the dispatch window was simulated (the real tick, a clock 31 minutes ahead) |
| Patient cancel / reschedule of a visit's booking refused; amounts 0 on the patient's view | verified live (020 to 022) |
| Skip, its refusals | verified live (034 to 038). `visit_in_progress` only by tests |
| Month-end lapse | verified live (039 to 041) with a simulated clock (the real sweep run in the script); the admin e-mail only by tests (no mail transport in the capture) |
| `order_not_active`, `order_has_no_address` | by tests only |
| The provider's earning equals the visit's pay share exactly | by tests only (the ledger was not read in the capture): 5,866,666 kobo for a Carers Gold physiotherapist visit, 4,000,000 for a doctor add-on |
| A real Paystack payment, a real worker run of the two cron jobs, a push to a device, staging | **not verified** |
