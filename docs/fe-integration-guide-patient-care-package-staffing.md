# FE integration guide: care packages, staffing (patient app, caregiver app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-staffing`, migration `0044`, slice 4a of care packages; [design](plans/2026-11-30-care-packages.md) (sections 3.3, 4, 7, 8), [SOP](sop/2026-12-01-care-package-staffing.md). Selling and paying is [its own guide](fe-integration-guide-patient-care-package-orders.md) |
| **Audience** | `apps/patient` ("Your care team" on a paid package), the caregiver app (how a package offer reads), the admin console (the slots of an order) |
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

`staffing` describes the **current month**: the first month that is not wholly finished. Only month 1 exists today (later months arrive with the monthly rollover slice), so `care_team` has one entry per position of month 1.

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
      "booking_id": "3ef5a707-333e-43c0-b9e6-11db3d7a86e1"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "e79e46ee-23eb-4cfa-aeaf-2a56d278c1e7"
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
      "booking_id": "3ef5a707-333e-43c0-b9e6-11db3d7a86e1"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "e79e46ee-23eb-4cfa-aeaf-2a56d278c1e7"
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
      "booking_id": "3ef5a707-333e-43c0-b9e6-11db3d7a86e1"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "e79e46ee-23eb-4cfa-aeaf-2a56d278c1e7"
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
      "booking_id": "ff9101d7-374d-4f5b-8f8c-6a20a040ebae"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "unfilled",
      "caregiver_name": null,
      "booking_id": "96dae458-4e51-470e-b7bf-2fe02a223392"
    }
  ]
}
```

Entry fields: `month_index` (1-based), `provider_kind` (`carer` or `nurse`), `ordinal` (1-based **per kind**, so a Combo has carer 1, carer 2, nurse 1, nurse 2), `status`, `caregiver_name` (`null` until someone accepts and while a replacement is found), `booking_id`. `booking_id` is the child booking: open it with the existing booking endpoints (visit code, chat, tracking) like any booking. **There is no caregiver id, photo or pay in `care_team`.**

A replayed payment webhook changes nothing: capture 005 is identical to capture 003 (the script asserts it), so staffing is never doubled.

## 3. Caregiver app: how a package offer reads

A package offer is an ordinary new request with different text. It appears where any offer does (`GET /booking/caregiver/notifications`, `GET /booking/caregiver/bookings?status=new_requests`, the home screen, and the push). Trimmed to the notification fields:

<!-- capture: 006-caregiver-notifications.json response.body path=0 keys=booking_id,title,message,notification_type,response -->
```json
{
  "booking_id": "e79e46ee-23eb-4cfa-aeaf-2a56d278c1e7",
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

<!-- capture: 007-caregiver-new-requests.json response.body path=0 keys=id,booking_code,service_type,assistance_type,status,payment_status,duration_minutes,total_amount,dispatch_state,recurrence -->
```json
{
  "id": "e79e46ee-23eb-4cfa-aeaf-2a56d278c1e7",
  "booking_code": "PTFTBGVF",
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
  }
}
```

### Accepting, and the one new refusal

Accept is the existing `POST /booking/caregiver/action/{booking_id}` with `{"action": "accept"}`. Wave 1 goes to every eligible caregiver for **both** positions, so one caregiver can be offered both. After they accept one, the other is refused. **The body is a plain string `detail`, not `{code, message}`** (the accept action's long-standing shape; the app already reads it):

<!-- capture: 010-error-same-caregiver-second-slot.json response.body -->
```json
{
  "detail": "You already hold another slot of this care package"
}
```

Status `403`. Show the text and remove the other offer from the list. A caregiver may hold slots of **different** orders, and the same caregiver may hold the same position in a later month (rollover, a later slice).

## 4. What the apps must surface

1. **A paid order with an empty `care_team` is not an error.** Between the payment and the first poll the team can be empty for a moment (the server staffs it in the same step, and a sweep retries every five minutes if that step failed). Show "Setting up your care team" and keep polling.
2. **`unfilled` is not a failure.** Keep saying "Finding your carer"; a person at Oakly assigns someone. Never show a refund or cancel option because of it (none exists yet).
3. **The first visit is never before tomorrow (Lagos)**, even if the patient paid late and the order's `starts_on` has passed. `ends_on` is not moved. The visit time of day is the same for every visit (a config value, 09:00 Lagos by default and not confirmed by the owner): do not promise a time to the patient yet.
4. **Do not show the child bookings as separate bookings in "My bookings".** They still appear in the patient's booking list like any booking, but with `total_amount`, `service_fee` and `platform_fee` set to `0.0` (the server hides the caregiver's share; what the patient paid is on the order). Hide or relabel those (they are the `booking_id`s in `care_team`) and never show their amounts. **Not captured live** (by `test_care_package_staffing.py::test_the_patient_never_sees_the_providers_share_as_a_price`).
5. **The caregiver's offer commits them to the month's weekdays.** Do not show it as a single visit.

## 5. Admin console: the slots of an order

`GET /admin/packages/orders/{id}` (needs `bookings.read`) gains two fields next to the existing ones: `staffing` and `slots`. **Slots that still need someone (`open`, `unfilled`, `replacing`) come first**, then by month, kind and ordinal. A Support admin, trimmed to the new fields (a fully staffed order):

<!-- capture: 013-admin-order-detail.json response.body keys=staffing,slots -->
```json
{
  "staffing": "full",
  "slots": [
    {
      "id": "c45ac7e2-1bb6-4eeb-9725-72e79f0fd2d9",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": "2026-12-01T14:20:05.354168",
      "booking_id": "3ef5a707-333e-43c0-b9e6-11db3d7a86e1",
      "booking_code": "KNSPTKVQ",
      "dispatch_state": "matched",
      "caregiver_id": "a3ef16b0-80d4-41d6-a3ca-2ddea362a036",
      "caregiver_name": "Placeholder Carer One"
    },
    {
      "id": "00337ba8-8776-46e7-b90a-9ff67654c89d",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": "2026-12-01T14:20:05.613342",
      "booking_id": "e79e46ee-23eb-4cfa-aeaf-2a56d278c1e7",
      "booking_code": "PTFTBGVF",
      "dispatch_state": "matched",
      "caregiver_id": "a5afbc5d-95ae-4504-9557-9b401ec2f219",
      "caregiver_name": "Placeholder Carer Two"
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
      "id": "3be48c68-7a33-48fb-9665-2d1aa62609cb",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "unfilled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": null,
      "booking_id": "ff9101d7-374d-4f5b-8f8c-6a20a040ebae",
      "booking_code": "755EGFS4",
      "dispatch_state": "unmatched",
      "caregiver_id": null,
      "caregiver_name": null
    },
    {
      "id": "9aec3f8f-93e1-4169-9b0f-edd76ba61326",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "unfilled",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 22,
      "filled_at": null,
      "booking_id": "96dae458-4e51-470e-b7bf-2fe02a223392",
      "booking_code": "OAQQFCK9",
      "dispatch_state": "unmatched",
      "caregiver_id": null,
      "caregiver_name": null
    }
  ]
}
```

Slot fields: `id`, `month_index`, `provider_kind`, `ordinal`, `status`, `provider_pay_kobo` (what the caregiver earns for the month, the snapshot taken when the order was sold), `visit_minutes`, `visit_days` (how many visit days the child has), `filled_at`, `booking_id` and `booking_code` (the child booking: open it in the existing booking screens), `dispatch_state` (`dispatching` | `matched` | `unmatched`), `caregiver_id`, `caregiver_name`. An `unfilled` slot's booking is already in the existing unmatched queue and is assigned with the existing assign action; **the queue and the assign screen do not yet show the order code or the slot label (slice 4b).**

### The one new refusal

The existing admin assign and reassign refuse a caregiver who already holds another slot of the same order in the same month. **The body is a plain string `detail`** (the assign action's existing shape), status `409`:

<!-- capture: 014-error-admin-assign-second-slot.json response.body -->
```json
{
  "detail": "This caregiver already holds another slot of this care package"
}
```

## 6. Explicit instructions

1. Read `staffing` and `care_team` from the **top level** of the order; they are `null` / `[]` before payment and never absent.
2. Treat `open`, `unfilled` and `replacing` all as "still finding someone" in the patient app.
3. Do not build patient-side cancel, refund, renewal or schedule screens for packages; none exists.
4. Do not show `provider_pay_kobo` or any pay figure to the patient; it is admin-only (the caregiver sees their own month's pay on their offer).
5. `caregiver_name` is the only caregiver detail the patient gets here. Use `booking_id` for anything else.

## 7. Verification

| Behaviour | Status |
|---|---|
| Unpaid order: `staffing: null`, `care_team: []` (capture 001) | verified live; **Paystack was a local fake** |
| A signed `charge.success` webhook pays the order and staffs it: two `open` positions with a `booking_id` each (captures 002, 003) | verified live (the webhook was sent by the capture script, signed like Paystack signs it) |
| A replayed webhook changes nothing (captures 004, 005, asserted identical) | verified live |
| The caregiver offer text, title and the recurring child booking inside it (captures 006, 007) | verified live; the **push** to a device is by test only (`test_care_package_staffing.py::test_the_push_names_the_package`, a fake Expo), never sent to a real device |
| A caregiver accepts; `partial` then `full` with names (captures 008 to 012) | verified live |
| The same caregiver cannot accept a second slot (capture 010); the admin cannot assign them (capture 014) | verified live; the two-simultaneous-accepts race and the database index are by tests only |
| Admin order detail with slots, unfilled first (captures 013, 017) | verified live |
| `unfilled` after dispatch ends with nobody (captures 015, 016, 017) | verified live for the state; **the clock was SIMULATED**: the real `dispatch_tick` was run in the script 31 minutes ahead (the worker runs it every minute) |
| The patient's booking list and detail show a child's amounts as `0.0`; the patient cannot cancel a child (`409 series_not_cancellable_by_patient`) | **not captured live**: by tests (`test_care_package_staffing.py`) |
| `replacing` (a caregiver drops out) and `done` (the month completes), the `void` state | **not captured live**: by tests (`test_care_package_staffing.py`); shapes are the same entry with a different `status` |
| Staffing recovered by the five-minute sweep after a failed first attempt | **not captured**: by tests only; the worker cron has not run in a real worker |
| A real Paystack payment, a real device push, staging, any app screen | **not verified** |
