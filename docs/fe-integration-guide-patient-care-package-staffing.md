# FE integration guide: care packages, staffing (patient app, caregiver app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-staffing` (slice 4a, migration `0044`) and `feature/care-package-staffing-admin` (slice 4b, section 6, no migration) of care packages; [design](plans/2026-11-30-care-packages.md) (sections 3.3, 4, 7, 8), [SOP](sop/2026-12-01-care-package-staffing.md). Selling and paying is [its own guide](fe-integration-guide-patient-care-package-orders.md) |
| **Audience** | `apps/patient` ("Your care team" on a paid package), the caregiver app (how a package offer reads), the admin console (the slots of an order, the staffing queue) |
| **Base URL** | every path starts with `/api/v1`; every call needs `Authorization: Bearer <access token>`: a **patient** token for section 2, a **caregiver** token for section 3, an **admin** token for section 5 |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-package-staffing/`](fe-captures/patient-care-package-staffing/), written by `scripts/capture_care_package_staffing.py` against the running API and Postgres. **Paystack was a local fake** and the "nobody accepted" case ran the real dispatch tick in the script with a clock 31 minutes ahead (see section 7). `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed with `first=` / `keys=` and say so. IDs, codes and dates change on every capture run; the personal data is placeholder |

## 1. What this is, in the app's terms

When a package order is **paid**, the server staffs its first month by itself: for every carer or nurse position in the plan it creates a **slot** and a **child booking** (an ordinary booking that repeats on the weekdays of the month, with one caregiver for the whole month), then offers each one to nearby caregivers who have the right skill, exactly like any booking request. A slot is "carer 1 of 2, month 1".

Nothing new is sent by the apps to make this happen. The patient app only **reads** it: every order response carries two new fields, `staffing` and `care_team`.

| | `staffing` | `care_team` |
|---|---|---|
| Order not paid | `null` | `[]` |
| Paid, nobody has accepted | `"unstaffed"` | one entry per position, status `open` |
| Some accepted | `"partial"` | accepted ones `filled` with a name, the rest `open` |
| Every position of the CURRENT month accepted | `"full"` | all `filled` |

`staffing` describes the **current month**: the first month that is not wholly finished. Month 1 is staffed when the order is paid; each later month is added by the monthly rollover about a week before it starts (see [the rollover guide](fe-integration-guide-patient-care-package-rollover.md)), so `care_team` grows by one entry per position per month.

### Slot `status` (what the patient app shows in each)

| `status` | Meaning | Patient app |
|---|---|---|
| `open` | Offered to caregivers, nobody has accepted yet | "Finding your carer" |
| `filled` | A caregiver accepted (`caregiver_name` is set) | The caregiver's name, with a way into the visit (`booking_id`) |
| `done` | The month's visits are finished | "Completed" |
| `unfilled` | Dispatch ended with nobody accepting; it is in Oakly's unmatched queue and a person will assign someone | Still "Finding your carer" (do **not** show a failure) |
| `replacing` | The caregiver dropped out; a replacement is being found | "Finding a replacement" |
| `void` | The child booking was cancelled | Hide it |

## 2. Patient app: reading the care team

Both fields appear on `GET /packages/orders`, `GET /packages/orders/{id}`, `POST /packages/orders` (201 and the 200 replay), `POST /packages/orders/{id}/payment-link` and the `order` inside `POST /packages/orders/{id}/verify-payment`. **They sit at the top level of the order, next to `status`.** Poll `GET /packages/orders/{id}` every 30 to 60 seconds while the patient looks at the screen; nothing is pushed to the patient.

An order that has not been paid (trimmed to the new fields and `status`):

<!-- capture: 001-create-order-unpaid.json response.body keys=status,payment_status,staffing,care_team -->
```json
{
  "status": "pending_payment",
  "payment_status": "pending",
  "staffing": null,
  "care_team": []
}
```

The same order right after the payment arrived (the webhook staffs it in the same step; trimmed):

<!-- capture: 003-get-order-paid.json response.body keys=status,payment_status,staffing,care_team -->
```json
{
  "status": "active",
  "payment_status": "paid",
  "staffing": "unstaffed",
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "37ea8560-3607-499b-a050-dcf0dd436cf0"
    }
  ]
}
```

One caregiver accepted (trimmed):

<!-- capture: 009-get-order-partly-staffed.json response.body keys=staffing,care_team -->
```json
{
  "staffing": "partial",
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer One",
      "booking_id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "37ea8560-3607-499b-a050-dcf0dd436cf0"
    }
  ]
}
```

Every position accepted (trimmed):

<!-- capture: 012-get-order-fully-staffed.json response.body keys=staffing,care_team -->
```json
{
  "staffing": "full",
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer One",
      "booking_id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "37ea8560-3607-499b-a050-dcf0dd436cf0"
    }
  ]
}
```

Nobody accepted within the dispatch window (30 minutes by default) (trimmed). Note `staffing` is `unstaffed` and the positions are `unfilled`:

<!-- capture: 016-get-order-unfilled.json response.body keys=staffing,care_team -->
```json
{
  "staffing": "unstaffed",
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "unfilled",
      "caregiver_name": null,
      "booking_id": "9de844be-4f96-43e2-9dbe-133f53600f40"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "unfilled",
      "caregiver_name": null,
      "booking_id": "42c1b479-ad72-4cc3-aeb8-5c62df0dc137"
    }
  ]
}
```

Entry fields: `month_index` (1-based), `provider_kind` (`carer` or `nurse`), `ordinal` (1-based **per kind**, so a Combo has carer 1, carer 2, nurse 1, nurse 2), `status`, `caregiver_name` (`null` until someone accepts and while a replacement is found), `booking_id`. `booking_id` is the child booking: open it with the existing booking endpoints (visit code, chat, tracking) like any booking. **There is no caregiver id, photo or pay in `care_team`.**

A replayed payment webhook changes nothing: capture 005 is identical to capture 003 (the script asserts it), so staffing is never doubled.

## 3. Caregiver app: how a package offer reads

A package offer is an ordinary new request with different text **and a structured `package` marker** (see below: badge from the marker, never by reading the text). It appears where any offer does (`GET /booking/caregiver/notifications`, `GET /booking/caregiver/bookings?status=new_requests`, the home screen, and the push). Trimmed to the notification fields:

<!-- capture: 006-caregiver-notifications.json response.body path=0 keys=booking_id,title,message,notification_type,response -->
```json
{
  "booking_id": "37ea8560-3607-499b-a050-dcf0dd436cf0",
  "title": "New care package slot",
  "message": "Care package: Carer slot, month 1 of 1 (2 carers needed), 4-hour visits from Wed 02 Dec - 0.22km away, ETA 5 min",
  "notification_type": "new_booking",
  "response": null
}
```

* `title` is `New care package slot` (an ordinary offer says `New Booking Request`). The push has the same title and a body that starts with the same `Care package: ...` text; the push **data** keys are unchanged (`type`, `booking_id`, `area`, `scheduled_at`).
* `message` is `Care package: <Carer|Nurse> slot, month <m> of <months> (<n> <carers|nurses> needed), <h>-hour visits from <date> - <km>km away, ETA <min> min`. **Accepting commits the caregiver to the whole term.** Show that text, not a one-visit card.
* The booking inside the notification is a **recurring booking**: `recurrence` describes the visit days (pattern, first and last day, minutes a day), `duration_minutes` is ONE visit, and `total_amount` / `service_fee` (naira, here 68,000.0) is what the caregiver earns for the month. The address is masked until they accept, like any offer. See the [recurring visits guide](fe-integration-guide-recurring-visits.md).

The list of new requests for the same caregiver (the first item of the list, trimmed to the keys that matter here):

<!-- capture: 007-caregiver-new-requests.json response.body path=0 keys=id,booking_code,service_type,assistance_type,status,payment_status,duration_minutes,total_amount,dispatch_state,recurrence,package -->
```json
{
  "id": "37ea8560-3607-499b-a050-dcf0dd436cf0",
  "booking_code": "9EMAWJH0",
  "service_type": "caregiver",
  "assistance_type": "Laundry services",
  "status": "pending",
  "payment_status": "paid",
  "duration_minutes": 240,
  "total_amount": 68000.0,
  "dispatch_state": "dispatching",
  "recurrence": {
    "pattern": "weekdays",
    "start_date": "2026-12-02",
    "end_date": "2026-12-31",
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
  },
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

### The `package` marker: badge from this, never from the text

Every booking payload the caregiver app reads carries one nullable field, `package`: **`null` for an ordinary booking, an object for a package slot.** Use it to badge a package offer and an accepted package job. **Do not string-match the notification `title` or `message`** (that text is for people and may be reworded).

The object has exactly these keys, always all present when it is set:

| Key | Meaning |
|---|---|
| `kind` | `"carer"` or `"nurse"`: which provider the slot is for |
| `slot_label` | Ready-to-show words for the slot, e.g. `Carer slot, month 1 of 1 (2 carers needed)`. The same words as the offer text, without the `Care package: ` prefix and the visit-length and date tail |
| `month_index` | 1-based month of the term this slot covers |
| `term_months` | Months the whole package runs |
| `term_label` | `"1 month"`, `"6 months"` |
| `slots_needed` | How many providers of this kind the plan needs in a month |

It has **no money, no pay, no order id or code, no caregiver and no patient identity**, so it is safe on an offer the caregiver has not accepted. The money is where it was (`total_amount` / `service_fee` on the booking).

**Where it is, and the nesting traps** (the same object everywhere, at a different level):

| Payload | Where `package` is |
|---|---|
| `GET /booking/caregiver/notifications` | **inside** each item's `booking`, not on the notification itself |
| `GET /booking/caregiver/bookings` (any `status`, `new_requests` included) | top level of each booking |
| `POST /booking/caregiver/action/{booking_id}` (accept, decline, start, ...) | inside the response's `booking` |
| `GET /booking/booking/{booking_id}` (caregiver after accepting, the patient, an admin) | top level |
| `GET /caregiver/home` | on each item of `open_offers` (the offers not yet accepted) |
| `GET /caregiver/home` `today_visits` / `upcoming_visits` | on each item (the jobs the caregiver has accepted) |

The notification's booking:

<!-- capture: 006-caregiver-notifications.json response.body path=0.booking keys=id,package -->
```json
{
  "id": "37ea8560-3607-499b-a050-dcf0dd436cf0",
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

The home screen's open offers (trimmed to the first offer; the body also has the visits, wallet and so on):

<!-- capture: 027-caregiver-home-open-offers.json response.body path=open_offers first=1 -->
```json
[
  {
    "booking_id": "1c8bee0e-0864-4c6a-973a-2d11676628e4",
    "service_type": "caregiver",
    "scheduled_date": "2026-12-02T08:00:00",
    "scheduled_end_date": "2026-12-02T12:00:00",
    "duration_minutes": 240,
    "duration_hours": 4,
    "area": "Lagos",
    "state": "Lagos",
    "offered_at": "2026-12-01T19:28:43.288862",
    "recurrence": {
      "pattern": "weekdays",
      "start_date": "2026-12-02",
      "end_date": "2026-12-31",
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
    },
    "package": {
      "kind": "carer",
      "slot_label": "Carer slot, month 1 of 1 (2 carers needed)",
      "month_index": 1,
      "term_months": 1,
      "term_label": "1 month",
      "slots_needed": 2
    }
  }
]
```

The same home screen's accepted jobs: an accepted package job in `upcoming_visits` (or `today_visits` once its day is today) carries the same `package`. Trimmed to the first one:

<!-- capture: 027-caregiver-home-open-offers.json response.body path=upcoming_visits.0 keys=id,booking_code,service_type,status,scheduled_date,package -->
```json
{
  "id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9",
  "booking_code": "ZJ6ZT3XG",
  "service_type": "caregiver",
  "status": "accepted",
  "scheduled_date": "2026-12-02T08:00:00",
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

The accept action's booking (the response of accepting the first slot, capture 008):

<!-- capture: 008-caregiver-one-accepts-first-slot.json response.body path=booking keys=id,status,service_type,package -->
```json
{
  "id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9",
  "status": "accepted",
  "service_type": "caregiver",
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

The caregiver's own booking detail after accepting (same object; trimmed):

<!-- capture: 028-caregiver-accepted-booking-detail.json response.body keys=id,status,service_type,duration_minutes,service_fee,package -->
```json
{
  "id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9",
  "status": "accepted",
  "service_type": "caregiver",
  "duration_minutes": 240,
  "service_fee": 68000.0,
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

The patient reading the same child booking: the same `package`, and the amounts are `0.0` (the caregiver's share is never shown to the patient; what they paid is on the order). Trimmed:

<!-- capture: 029-patient-own-booking-detail.json response.body keys=id,status,service_type,total_amount,service_fee,platform_fee,package -->
```json
{
  "id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9",
  "status": "accepted",
  "service_type": "caregiver",
  "total_amount": 0.0,
  "service_fee": 0.0,
  "platform_fee": 0.0,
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

For an ordinary booking `package` is `null` on all of these (**not captured live**: tests only, `test_care_package_staffing.py::test_an_ordinary_booking_has_no_marker_on_any_payload_and_costs_no_query`; the capture script makes only package bookings). Show the badge only when `package` is not `null`.

### Accepting, and the one new refusal

Accept is the existing `POST /booking/caregiver/action/{booking_id}` with `{"action": "accept"}`. Wave 1 goes to every eligible caregiver for **both** positions, so one caregiver can be offered both. After they accept one, the other is refused. **The body is a plain string `detail`, not `{code, message}`** (the accept action's long-standing shape; the app already reads it):

<!-- capture: 010-error-same-caregiver-second-slot.json response.body -->
```json
{
  "detail": "You already hold another slot of this care package"
}
```

Status `403`. Show the text and remove the other offer from the list. A caregiver may hold slots of **different** orders, and the same caregiver may hold the same position in a later month (the monthly rollover pre-assigns them, see [the rollover guide](fe-integration-guide-patient-care-package-rollover.md)).

## 4. What the apps must surface

1. **A paid order with an empty `care_team` is not an error.** Between the payment and the first poll the team can be empty for a moment (the server staffs it in the same step, and a sweep retries every five minutes if that step failed). Show "Setting up your care team" and keep polling.
2. **`unfilled` is not a failure.** Keep saying "Finding your carer"; a person at Oakly assigns someone. Never show a refund or cancel option because of it (none exists yet).
3. **The first visit is never before tomorrow (Lagos)**, even if the patient paid late and the order's `starts_on` has passed. `ends_on` is not moved. The visit time of day is the same for every visit (a config value, 09:00 Lagos by default and not confirmed by the owner): do not promise a time to the patient yet.
4. **Do not show the child bookings as separate bookings in "My bookings".** They still appear in the patient's booking list like any booking, but with `total_amount`, `service_fee` and `platform_fee` set to `0.0` (the server hides the caregiver's share; what the patient paid is on the order). Hide or relabel those (they are the `booking_id`s in `care_team`) and never show their amounts. **Not captured live** (by `test_care_package_staffing.py::test_the_patient_never_sees_the_providers_share_as_a_price`).
5. **The caregiver's offer commits them to the month's weekdays.** Do not show it as a single visit.
6. **Badge a package offer and an accepted package job from `package`, never from the notification text.** `package` is `null` for an ordinary booking; when set, show `slot_label` and `term_label`. Do not show the order, its code or any patient identity next to it before the caregiver accepts (the marker carries none).

## 5. Admin console: the slots of an order

`GET /admin/packages/orders/{id}` (needs `bookings.read`) gains two fields next to the existing ones: `staffing` and `slots`. **Slots that still need someone (`open`, `unfilled`, `replacing`) come first**, then by month, kind and ordinal. A Support admin, trimmed to the new fields (a fully staffed order):

<!-- capture: 013-admin-order-detail.json response.body keys=staffing,slots -->
```json
{
  "staffing": "full",
  "slots": [
    {
      "id": "4f380f5e-d933-4dfd-942c-49e22dc11d14",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": "2026-12-01T19:28:40.991197",
      "booking_id": "8c9cb594-f7ed-40e0-863a-4f53d2f435a9",
      "booking_code": "ZJ6ZT3XG",
      "dispatch_state": "matched",
      "caregiver_id": "4fbaea09-ee0a-45b9-a840-33ef669dca27",
      "caregiver_name": "Placeholder O."
    },
    {
      "id": "5b093a12-1706-4fd6-b4b3-712a1108da26",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": "2026-12-01T19:28:41.076351",
      "booking_id": "37ea8560-3607-499b-a050-dcf0dd436cf0",
      "booking_code": "9EMAWJH0",
      "dispatch_state": "matched",
      "caregiver_id": "993236a0-a8be-4326-80d3-702726fc8fe2",
      "caregiver_name": "Placeholder T."
    }
  ]
}
```

The same view when nobody accepted (note `status: unfilled` and `dispatch_state: unmatched`):

<!-- capture: 017-admin-order-detail-unfilled.json response.body keys=staffing,slots -->
```json
{
  "staffing": "unstaffed",
  "slots": [
    {
      "id": "577e5b9b-3642-479e-b808-e78da57f96df",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "unfilled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": null,
      "booking_id": "9de844be-4f96-43e2-9dbe-133f53600f40",
      "booking_code": "5DH7XJ9C",
      "dispatch_state": "unmatched",
      "caregiver_id": null,
      "caregiver_name": null
    },
    {
      "id": "7de89b2b-c10c-40ed-9217-8f75df79c9ae",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "unfilled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": null,
      "booking_id": "42c1b479-ad72-4cc3-aeb8-5c62df0dc137",
      "booking_code": "PJOUNGPU",
      "dispatch_state": "unmatched",
      "caregiver_id": null,
      "caregiver_name": null
    }
  ]
}
```

Slot fields (`caregiver_name` is shortened, "Ada O.", unless the admin has `people.pii`, like the caregiver on an admin booking): `id`, `month_index`, `provider_kind`, `ordinal`, `status`, `provider_pay_kobo` (what the caregiver earns for the month, the snapshot taken when the order was sold), `visit_minutes`, `visit_days` (how many visit days the child has), `filled_at`, `booking_id` and `booking_code` (the child booking: open it in the existing booking screens), `dispatch_state` (`dispatching` | `matched` | `unmatched`), `caregiver_id`, `caregiver_name`. An `unfilled` slot's booking is already in the existing unmatched queue and is assigned with the existing assign action; the queue and the assign screen show the order code and the slot (section 6).

### The one new refusal

The existing admin assign and reassign refuse a caregiver who already holds another slot of the same order in the same month. **The body is a plain string `detail`** (the assign action's existing shape), status `409`:

<!-- capture: 014-error-admin-assign-second-slot.json response.body -->
```json
{
  "detail": "This caregiver already holds another slot of this care package"
}
```

## 6. Admin console: the staffing queue, order labels and assigning (slice 4b)

**The booking queues say which package a booking belongs to.** `GET /admin/bookings`, `GET /admin/bookings/unmatched` and `GET /admin/bookings/{id}` gain `package` (`null` for an ordinary booking): the order code and which slot it is. Trimmed to the first item of the unmatched queue and the keys that matter:

<!-- capture: 018-admin-unmatched-queue.json response.body path=items.0 keys=id,booking_code,service_type,dispatch_state,total_amount_kobo,queue_reason,package -->
```json
{
  "id": "42c1b479-ad72-4cc3-aeb8-5c62df0dc137",
  "booking_code": "PJOUNGPU",
  "service_type": "caregiver",
  "dispatch_state": "unmatched",
  "total_amount_kobo": 6800000,
  "queue_reason": "unmatched",
  "package": {
    "order_id": "8b7fe9ad-77c3-4cec-9013-d1c0b2de41a2",
    "order_code": "PKG-8H75WMBL",
    "slot_id": "7de89b2b-c10c-40ed-9217-8f75df79c9ae",
    "visit_id": null,
    "month_index": 1,
    "months_total": 1,
    "provider_kind": "carer",
    "ordinal": 2,
    "slot_status": "unfilled",
    "visit_status": null,
    "label": "PKG-8H75WMBL: Carer 2, month 1 of 1"
  }
}
```

`package.slot_status` is `open` | `filled` | `done` | `unfilled` | `replacing` | `void`. Show `package.label` ("PKG-H49MMUNT: Carer 2, month 1 of 1") on the queue row and link it to the order (`package.order_id`). `total_amount_kobo` of a child is the caregiver's pay for the month, not what the patient paid.

**The staffing queue**: `GET /admin/packages/staffing-queue` (needs `bookings.read`; query `status` = `unfilled` | `replacing` | `open`, `limit` 1 to 100 default 25, `offset`) lists every slot of a **paid, running** order that still needs a caregiver across orders: `unfilled` first (nobody took it), then `replacing` (a caregiver left), then `open` (still being offered; `waiting_minutes` says how long), soonest first visit first within each. Any other `status` is a plain FastAPI `422` (`detail` is a LIST). First item (trimmed to the first two items of the page):

<!-- capture: 019-admin-staffing-queue.json response.body path=items first=2 -->
```json
[
  {
    "slot_id": "577e5b9b-3642-479e-b808-e78da57f96df",
    "status": "unfilled",
    "month_index": 1,
    "months_total": 1,
    "provider_kind": "carer",
    "ordinal": 1,
    "required_skill": "caregiver",
    "provider_pay_kobo": 6800000,
    "order_id": "8b7fe9ad-77c3-4cec-9013-d1c0b2de41a2",
    "order_code": "PKG-8H75WMBL",
    "patient": {
      "id": "a6fe5166-5f6e-4527-a945-35e56ea0c0ac",
      "full_name": "Placeholder P.",
      "phone": "+234****6001",
      "masked": true
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": "9de844be-4f96-43e2-9dbe-133f53600f40",
    "booking_code": "5DH7XJ9C",
    "dispatch_state": "unmatched",
    "first_visit_at": "2026-12-02T08:00:00",
    "waiting_minutes": 0,
    "label": "PKG-8H75WMBL: Carer 1, month 1 of 1"
  },
  {
    "slot_id": "6f9f8ded-bb67-4af0-8e3d-196dffd2a8b0",
    "status": "unfilled",
    "month_index": 1,
    "months_total": 1,
    "provider_kind": "carer",
    "ordinal": 2,
    "required_skill": "caregiver",
    "provider_pay_kobo": 6800000,
    "order_id": "2373acf9-e2a2-425e-a4db-8f67c87785d7",
    "order_code": "PKG-NMK9G0RT",
    "patient": {
      "id": "a6fe5166-5f6e-4527-a945-35e56ea0c0ac",
      "full_name": "Placeholder P.",
      "phone": "+234****6001",
      "masked": true
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": "b556d3ba-f8ca-4fc4-8b31-264e9a419df1",
    "booking_code": "VASQUY85",
    "dispatch_state": "unmatched",
    "first_visit_at": "2026-12-02T08:00:00",
    "waiting_minutes": 0,
    "label": "PKG-NMK9G0RT: Carer 2, month 1 of 1"
  }
]
```

Envelope: `{items, total, limit, offset}`. `patient` is shortened (`masked: true`) unless the admin has `people.pii`. `required_skill` is the caregiver skill the slot needs (`caregiver` for a carer slot, `nurse` for a nurse slot). **To fill a slot, call the existing `POST /admin/bookings/{booking_id}/assign`** with the item's `booking_id`; use `GET /admin/bookings/{booking_id}/candidates` for who is eligible.

The same queue filtered with `status=unfilled` (envelope only):

<!-- capture: 020-admin-staffing-queue-unfilled.json response.body keys=total,limit,offset -->
```json
{
  "total": 3,
  "limit": 25,
  "offset": 0
}
```

The bad-status refusal:

<!-- capture: 021-error-admin-staffing-queue-bad-status.json response.body -->
```json
{
  "detail": [
    {
      "type": "string_pattern_mismatch",
      "loc": [
        "query",
        "status"
      ],
      "msg": "String should match pattern '^(unfilled|replacing|open)$'",
      "input": "done",
      "ctx": {
        "pattern": "^(unfilled|replacing|open)$"
      }
    }
  ]
}
```

**Assigning respects the slot.** The assign and reassign actions refuse (409, plain string `detail`, forced or not) a caregiver who lacks the slot's skill, and one who already holds another slot of the same order in the same month (section 5). A carer slot needs the `caregiver` skill, a nurse slot the `nurse` skill. An ordinary booking's assignment rules are unchanged.

<!-- capture: 022-error-admin-assign-wrong-skill.json response.body -->
```json
{
  "detail": "This caregiver does not hold the caregiver skill this care package slot needs"
}
```

A caregiver with the skill: the non-forced assign OFFERS the slot to them (`notified_caregivers: 1`) and they still accept (the offer text is the package text of section 3):

<!-- capture: 023-admin-assign-matching-skill.json response.body -->
```json
{
  "id": "9de844be-4f96-43e2-9dbe-133f53600f40",
  "booking_code": "5DH7XJ9C",
  "status": "pending",
  "payment_status": "paid",
  "dispatch_state": "unmatched",
  "caregiver_id": null,
  "needs_address_check": false,
  "refund_required": false,
  "refund_required_reason": null,
  "refund_amount_kobo": null,
  "no_show_flagged_at": null,
  "notified_caregivers": 1
}
```

**Order detail gains the refund warning.** After the caregiver accepted:

<!-- capture: 025-admin-order-detail-after-assign.json response.body keys=staffing,staffed_months,refund_needs_finance_review -->
```json
{
  "staffing": "partial",
  "staffed_months": [
    1
  ],
  "refund_needs_finance_review": true
}
```

`staffed_months` lists the months in which a caregiver took a position, and `refund_needs_finance_review` is true from then on. **The console must warn before any refund of such an order and route it to Finance**; a consumed month is not refunded pro rata (design section 11). There is no order refund endpoint yet (slice 8), so today this is information. A booking-level refund is already impossible for a package visit ([SOP](sop/2026-12-01-care-package-staffing.md)): the booking refund endpoints refuse it.

**A caregiver dropping out of a slot** needs no new screen: the slot goes `replacing`, shows in the staffing queue, and the replacement is offered by the normal waves; no refund is ever opened for the visit.

## 7. Explicit instructions

1. Read `staffing` and `care_team` from the **top level** of the order; they are `null` / `[]` before payment and never absent.
2. Treat `open`, `unfilled` and `replacing` all as "still finding someone" in the patient app.
3. Do not build patient-side cancel, refund, renewal or schedule screens for packages; none exists.
4. Do not show `provider_pay_kobo` or any pay figure to the patient; it is admin-only (the caregiver sees their own month's pay on their offer).
5. `caregiver_name` is the only caregiver detail the patient gets here. Use `booking_id` for anything else.

## 8. Verification

| Behaviour | Status |
|---|---|
| Unpaid order: `staffing: null`, `care_team: []` (capture 001) | verified live; **Paystack was a local fake** |
| A signed `charge.success` webhook pays the order and staffs it: two `open` positions with a `booking_id` each (captures 002, 003) | verified live (the webhook was sent by the capture script, signed like Paystack signs it) |
| A replayed webhook changes nothing (captures 004, 005, asserted identical) | verified live |
| The caregiver offer text, title and the recurring child booking inside it (captures 006, 007) | verified live; the **push** to a device is by test only (`test_care_package_staffing.py::test_the_push_names_the_package`, a fake Expo), never sent to a real device |
| `package` marker on the notification's booking, the new-requests list, the home `open_offers` and accepted visits, the accept action's booking, the caregiver's booking detail and the patient's own detail (captures 006, 007, 008, 027, 028, 029) | verified live (fake Paystack as above); the bytes are copied from the captures |
| `package` is `null` on an ordinary booking, on each of those payloads | **not captured live**: by tests (`test_care_package_staffing.py::test_an_ordinary_booking_has_no_marker_on_any_payload_and_costs_no_query`) |
| `package` on the home screen's `upcoming_visits` (capture 027); the `today_visits` list is the same item shape | `upcoming_visits` verified live; `today_visits` by test only (`test_care_package_staffing.py`, the accepted visit may land in either list) |
| A caregiver accepts; `partial` then `full` with names (captures 008 to 012) | verified live |
| The same caregiver cannot accept a second slot (capture 010); the admin cannot assign them (capture 014) | verified live; the two-simultaneous-accepts race and the database index are by tests only |
| Admin order detail with slots, unfilled first (captures 013, 017) | verified live |
| `unfilled` after dispatch ends with nobody (captures 015, 016, 017) | verified live for the state; **the clock was SIMULATED**: the real `dispatch_tick` was run in the script 31 minutes ahead (the worker runs it every minute) |
| The patient's booking list and detail show a child's amounts as `0.0`; the patient cannot cancel a child (`409 series_not_cancellable_by_patient`) | **not captured live**: by tests (`test_care_package_staffing.py`) |
| Order labels on the unmatched queue, the staffing queue (unfilled first, filters, masking), the wrong-skill refusal, an assign that offers the slot and an accept, `staffed_months` / `refund_needs_finance_review` (captures 018 to 026) | verified live (the `dispatch_tick` clock was simulated as above; the capture removed a skill in the database to set up the refusal) |
| `package` on `GET /admin/bookings` (the list) and on the booking detail | **not captured live**: by tests (`test_care_package_staffing_admin.py`); the shape is the same `package` object as the queue's |
| `replacing` (a caregiver drops out) and `done` (the month completes), the `void` state | **not captured live**: by tests (`test_care_package_staffing.py`); shapes are the same entry with a different `status` |
| Staffing recovered by the five-minute sweep after a failed first attempt | **not captured**: by tests only; the worker cron has not run in a real worker |
| A real Paystack payment, a real device push, staging, any app screen | **not verified** |
