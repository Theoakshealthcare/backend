# FE integration guide: care packages, a carer place nobody fills (patient app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-unfilled-slot` (migration `0052_care_package_unfilled_slot`, on top of the cancel slice) of care packages; [design](plans/2026-11-30-care-packages.md) (section 11 "A slot is never filled", section 14 question 6), [SOP](sop/2026-12-02-care-package-unfilled-slot.md). Cancelling a whole package the usual way is [the cancel guide](fe-integration-guide-patient-care-package-cancel.md); the staffing queue is [the staffing guide](fe-integration-guide-patient-care-package-staffing.md) |
| **Audience** | `apps/patient` (My package: "we are still finding your carer", the longer end date, "cancel this place"), the admin console (staffing queue, order page, cancel a place for a patient) |
| **Base URL** | every path starts with `/api/v1`; patient and admin tokens as in the other guides |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/care-package-unfilled-slot/`](fe-captures/care-package-unfilled-slot/), written by `scripts/capture_care_package_unfilled.py` against the running API and Postgres. **Paystack was a local fake.** **The passing of time was SIMULATED**: each order's term, its child bookings' visit days and the carer's acceptance were moved back by whole weeks in the database, then the real sweep the worker runs (`care_package_unfilled.sweep`) was run in the script. **The admin e-mail was not sent in the capture run** (no mail provider, and the capture process could not reach the e-mail's recipient lookup); the e-mail is proven by a unit test instead (`test_the_admin_mail_names_the_order_code_only_and_goes_to_the_admins_who_assign`). `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed and say so. IDs, codes and dates change on every capture run; the personal data is placeholder |

## 1. What this is, in the app's terms

A care package has carer (or nurse) **places**: Carers Basic has two. Each place is offered to carers when the package is paid. Sometimes nobody takes a place. The backend now does three things on its own, in this order:

1. **Day `grace_days` (3) after the place's first visit day, still nobody:** Oakly's admins are e-mailed and the patient gets an in-app notice ("We are still finding your carer").
2. **Every day the place waits, the package runs one day longer, at no cost.** `ends_on` moves; `extension_days` says by how much. The place that waited gets those days back at the end of the package (its last month's carer works them). Nothing is charged or refunded for this.
3. **Day `refund_after_days` (14), a place nobody EVER took may be cancelled by the patient** (`cancel_opens_on`), for a refund of its share of the price for the whole package. If **every** place is still empty, the patient may cancel the **whole package** instead.

**Nothing is refunded by a cancel itself.** It creates a refund *request* that a person at Oakly approves (and may approve less), exactly like the [package cancel](fe-integration-guide-patient-care-package-cancel.md). Say "we will review your refund", never "you have been refunded", until the refund's `status` is `succeeded`.

### UX the app must surface (do not hide these)

* **The end date changes by itself.** When `extension_days` is above 0, show the new `ends_on` and say why ("Your package now ends on 1 Mar because a carer place waited 20 days. No extra charge."). Never show only the old date: the patient would think days were lost.
* **The refund amount is a suggestion.** Show `refund_kobo` as "up to N, once Oakly approves it".
* **A cancelled place does not come back.** Later months are made without it. Say so on the confirm screen.
* **The extension can shrink.** Cancelling a place removes the days that place was owed, so `ends_on` can move back (to the term as bought when no other place waited). Re-read the order after a cancel.
* **Only one refund request can be open per package.** A second cancel while one is being reviewed is refused (`refund_in_progress`): tell the patient to wait for the first.

## 2. Patient app

### 2.1 The order shows the extension: `GET /packages/orders/{id}`

`extension_days` is new on every order read (0 normally). `ends_on` is already the moved date. Trimmed to the relevant fields:

<!-- capture: 002-patient-order-extended.json response.body keys=order_code,status,term_months,starts_on,ends_on,extension_days,staffing -->
```json
{
  "order_code": "PKG-RX2CO2WS",
  "status": "active",
  "term_months": 3,
  "starts_on": "2026-11-12",
  "ends_on": "2027-03-01",
  "extension_days": 20,
  "staffing": "partial"
}
```

### 2.2 The places: `GET /packages/orders/{id}/unfilled-slots`

Read-only. One entry per carer/nurse place of month 1, with what cancelling it would refund. Show this on "My package" whenever `extension_days > 0` or any `positions[].never_filled` is true. Here place 1 was taken on day one, place 2 has waited 20 days (a 3-month Carers Basic: 50,500,000 paid):

<!-- capture: 003-patient-unfilled-slots.json response.body -->
```json
{
  "order_id": "4391be11-2a15-46a0-afbb-4cc1f6502a09",
  "ends_on": "2027-03-01",
  "sold_ends_on": "2027-02-09",
  "extension_days": 20,
  "grace_days": 3,
  "refund_after_days": 14,
  "positions": [
    {
      "slot_id": "1ac21f33-e386-4464-95e0-79957493febd",
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "never_filled": false,
      "first_visit_on": "2026-11-12",
      "unstaffed_days": 0,
      "alerted_at": null,
      "cancel_opens_on": "2026-11-26",
      "position_cancelled_at": null,
      "can_cancel": false,
      "blocked_code": "slot_filled",
      "refund_kobo": null
    },
    {
      "slot_id": "f0bee334-f3b4-4f81-8006-bbca527af561",
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "never_filled": true,
      "first_visit_on": "2026-11-12",
      "unstaffed_days": 20,
      "alerted_at": "2026-12-02T10:07:04.638876",
      "cancel_opens_on": "2026-11-26",
      "position_cancelled_at": null,
      "can_cancel": true,
      "blocked_code": null,
      "refund_kobo": 25500000
    }
  ],
  "whole_order": {
    "can_cancel": false,
    "blocked_code": "slot_filled",
    "months_used": null,
    "effective_on": null,
    "monthly_list_kobo": null,
    "already_refunded_kobo": null,
    "refund_kobo": null
  }
}
```

| Field | Meaning |
|---|---|
| `unstaffed_days` | whole days the place went by with nobody, up to yesterday (today may still be filled) |
| `alerted_at` | Oakly was alerted (null before `grace_days`) |
| `cancel_opens_on` | from this day the patient may cancel the place, if nobody has taken it |
| `can_cancel` / `blocked_code` | `slot_filled` (someone took it), `option_not_open` (too early), `last_position` (every place is empty: use the whole-order cancel), `refund_in_progress`, `already_cancelled`, `order_cancelled`, `order_not_running` |
| `refund_kobo` | only when `can_cancel`: the suggested refund for this place for the whole package (Oakly approves it) |
| `whole_order` | cancelling the whole package because nobody ever took any place; blocked with `slot_filled` as soon as one place was taken |

One week in, the option is not open yet (a one-month package; each place has waited 6 days):

<!-- capture: 018-patient-unfilled-first-week.json response.body keys=ends_on,sold_ends_on,extension_days,positions -->
```json
{
  "ends_on": "2027-01-01",
  "sold_ends_on": "2026-12-26",
  "extension_days": 6,
  "positions": [
    {
      "slot_id": "d168e96e-ef54-45b5-837a-05303128240e",
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "open",
      "never_filled": true,
      "first_visit_on": "2026-11-26",
      "unstaffed_days": 6,
      "alerted_at": "2026-12-02T10:07:06.186810",
      "cancel_opens_on": "2026-12-10",
      "position_cancelled_at": null,
      "can_cancel": false,
      "blocked_code": "option_not_open",
      "refund_kobo": null
    },
    {
      "slot_id": "a2e2d53a-501b-4bac-bc70-4102b4d8cde4",
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "never_filled": true,
      "first_visit_on": "2026-11-26",
      "unstaffed_days": 6,
      "alerted_at": "2026-12-02T10:07:06.186810",
      "cancel_opens_on": "2026-12-10",
      "position_cancelled_at": null,
      "can_cancel": false,
      "blocked_code": "option_not_open",
      "refund_kobo": null
    }
  ]
}
```

### 2.3 Cancel one place: `POST /packages/orders/{id}/slots/{slot_id}/cancel`

`slot_id` is `positions[].slot_id`. Body optional (`reason`, up to 500 characters). The answer carries the refreshed `unfilled` view; `extension_days` is back to 0 here because the place that waited is gone and place 1 lost no day:

<!-- capture: 010-cancel-place.json request.body -->
```json
{
  "reason": "Waited too long"
}
```

<!-- capture: 010-cancel-place.json response.body -->
```json
{
  "outcome": "cancelled",
  "refund_id": "7a2b8370-3219-4474-a942-91562be5d503",
  "suggested_refund_kobo": 25500000,
  "unfilled": {
    "order_id": "4391be11-2a15-46a0-afbb-4cc1f6502a09",
    "ends_on": "2027-02-09",
    "sold_ends_on": "2027-02-09",
    "extension_days": 0,
    "grace_days": 3,
    "refund_after_days": 14,
    "positions": [
      {
        "slot_id": "1ac21f33-e386-4464-95e0-79957493febd",
        "provider_kind": "carer",
        "ordinal": 1,
        "status": "filled",
        "never_filled": false,
        "first_visit_on": "2026-11-12",
        "unstaffed_days": 0,
        "alerted_at": null,
        "cancel_opens_on": "2026-11-26",
        "position_cancelled_at": null,
        "can_cancel": false,
        "blocked_code": "slot_filled",
        "refund_kobo": null
      },
      {
        "slot_id": "f0bee334-f3b4-4f81-8006-bbca527af561",
        "provider_kind": "carer",
        "ordinal": 2,
        "status": "void",
        "never_filled": true,
        "first_visit_on": "2026-11-12",
        "unstaffed_days": 20,
        "alerted_at": "2026-12-02T10:07:04.638876",
        "cancel_opens_on": "2026-11-26",
        "position_cancelled_at": "2026-12-02T10:07:05.165082",
        "can_cancel": false,
        "blocked_code": "already_cancelled",
        "refund_kobo": null
      }
    ],
    "whole_order": {
      "can_cancel": false,
      "blocked_code": "slot_filled",
      "months_used": null,
      "effective_on": null,
      "monthly_list_kobo": null,
      "already_refunded_kobo": null,
      "refund_kobo": null
    }
  }
}
```

Again: nothing changes (`already_cancelled`, `refund_id` null):

<!-- capture: 011-cancel-place-again.json response.body keys=outcome,refund_id,suggested_refund_kobo -->
```json
{
  "outcome": "already_cancelled",
  "refund_id": null,
  "suggested_refund_kobo": 0
}
```

Errors (`detail.code`):

<!-- capture: 008-cancel-filled-place.json response.body -->
```json
{
  "detail": {
    "code": "slot_filled",
    "message": "A carer has taken this place, so it cannot be cancelled this way."
  }
}
```

<!-- capture: 019-cancel-place-too-early.json response.body -->
```json
{
  "detail": {
    "code": "option_not_open",
    "message": "You can cancel this place from 10 Dec if it is still unfilled.",
    "opens_on": "2026-12-10"
  }
}
```

<!-- capture: 009-cancel-other-patient.json response.body -->
```json
{
  "detail": {
    "code": "order_not_found",
    "message": "We could not find that order."
  }
}
```

`last_position` (409) when this is the only place left: use 2.4. `refund_in_progress` (409) while another refund of this package is open. `try_again` (409, rare) when the package changed during the call: retry.

### 2.4 Cancel the whole package because nobody came: `POST /packages/orders/{id}/cancel-unfilled`

Offered only when `whole_order.can_cancel` is true (every place never filled, each past `cancel_opens_on`). A one-month Carers Basic where nobody ever came:

<!-- capture: 014-patient-unfilled-every-place.json response.body keys=extension_days,whole_order -->
```json
{
  "extension_days": 20,
  "whole_order": {
    "can_cancel": true,
    "blocked_code": null,
    "months_used": 1,
    "effective_on": "2027-01-01",
    "monthly_list_kobo": 0,
    "already_refunded_kobo": 0,
    "refund_kobo": 17000000
  }
}
```

<!-- capture: 015-cancel-whole-order.json response.body path=order keys=status,ends_on,extension_days,cancellation -->
```json
{
  "status": "cancelled",
  "ends_on": "2027-01-01",
  "extension_days": 20,
  "cancellation": {
    "cancelled_at": "2026-12-02T10:07:05.750215",
    "effective_on": "2027-01-01",
    "months_used": 1,
    "reason": "Nobody came",
    "cancelled_by": "patient",
    "refund": {
      "status": "pending_approval",
      "suggested_kobo": 17000000,
      "approved_kobo": null,
      "refunded_kobo": 0,
      "requested_at": "2026-12-02T10:07:05.865921",
      "processed_at": null
    }
  }
}
```

The refund is what was paid, less the started months at the price **without** the carer places (their specialist visits and add-ons were there to use), less anything already refunded. A carers-only package gets everything back, and `effective_on` is today because nothing continues; a package with a specialist visit keeps that visit (and `effective_on` is the month's end as bought: the extension was owed to the carer places, so it is removed and `ends_on` moves back). Repeating the call answers `already_cancelled`. Too early:

<!-- capture: 020-cancel-whole-too-early.json response.body -->
```json
{
  "detail": {
    "code": "option_not_open",
    "message": "This option opens once the carer places have been unfilled for 14 days."
  }
}
```

### 2.5 The notices

Type `package_staffing`, `data.target` `package_order` (open the order). Newest first: the refund option, then the alert. The cancel itself adds a `package_cancelled` notice.

<!-- capture: 004-patient-notices.json response.body path=items first=2 -->
```json
[
  {
    "id": "b0004add-86b7-519a-b572-cfd55e8a5b5e",
    "type": "package_staffing",
    "title": "You can cancel the unfilled carer place",
    "body": "Carer place 2 of your care package is still unfilled. You can keep waiting (your package keeps running longer) or cancel that place and get its share of the price back.",
    "data": {
      "target": "package_order",
      "order_id": "4391be11-2a15-46a0-afbb-4cc1f6502a09"
    },
    "read_at": null,
    "created_at": "2026-12-02T10:07:04.804317"
  },
  {
    "id": "eb04cdf1-496f-547d-ba70-53f23b219550",
    "type": "package_staffing",
    "title": "We are still finding your carer",
    "body": "Nobody has taken carer place 2 of your care package yet. We are on it, and your package will run longer by every day it waits, at no cost to you.",
    "data": {
      "target": "package_order",
      "order_id": "4391be11-2a15-46a0-afbb-4cc1f6502a09"
    },
    "read_at": null,
    "created_at": "2026-12-02T10:07:04.798771"
  }
]
```

## 3. Admin console

### 3.1 Staffing queue: `GET /admin/packages/staffing-queue?overdue=true`

`bookings.read`. New on every item: `unstaffed_days`, `overdue` (the alert fired: nobody took it within the grace days) and `refund_option_open`. Overdue places are listed first; `overdue=true` lists only them (`false`: only the others). Assign as before with `POST /admin/bookings/{booking_id}/assign`.

<!-- capture: 005-admin-queue-overdue.json response.body path=items first=1 -->
```json
[
  {
    "slot_id": "f0bee334-f3b4-4f81-8006-bbca527af561",
    "status": "open",
    "month_index": 1,
    "months_total": 3,
    "provider_kind": "carer",
    "ordinal": 2,
    "required_skill": "caregiver",
    "provider_pay_kobo": 6800000,
    "order_id": "4391be11-2a15-46a0-afbb-4cc1f6502a09",
    "order_code": "PKG-RX2CO2WS",
    "patient": {
      "id": "28abe680-e3af-4645-9a36-11f144b182db",
      "full_name": "Placeholder Patient",
      "phone": "+2340000606001",
      "masked": false
    },
    "city": "Lagos",
    "state": "Lagos",
    "booking_id": "113b4721-372f-4d66-8880-2f7f826032b0",
    "booking_code": "3RC849ZV",
    "dispatch_state": "dispatching",
    "first_visit_at": "2026-11-12T08:00:00",
    "waiting_minutes": 0,
    "label": "PKG-RX2CO2WS: Carer 2, month 1 of 3",
    "unstaffed_days": 20,
    "overdue": true,
    "refund_option_open": true
  }
]
```

### 3.2 Order page: `GET /admin/packages/orders/{id}`

New: `extension_days` on the order, and on every slot `first_filled_at` (null = never taken), `unstaffed_days`, `unstaffed_alerted_at`, `makeup_days` / `makeup_pay_kobo` (last month: the make-up care added to that slot's child, and the pay added for it; a one-month package carries its make-up on the very child that waited, so no pay is added), `position_cancelled_at`. Trimmed to the slots of a one-month package one week in:

<!-- capture: 021-admin-order-detail-makeup.json response.body keys=order_code,ends_on,extension_days,slots -->
```json
{
  "order_code": "PKG-JIC2CW2M",
  "ends_on": "2027-01-01",
  "extension_days": 6,
  "slots": [
    {
      "id": "d168e96e-ef54-45b5-837a-05303128240e",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "open",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 26,
      "filled_at": null,
      "first_filled_at": null,
      "unstaffed_days": 6,
      "unstaffed_alerted_at": "2026-12-02T10:07:06.186810",
      "makeup_days": 6,
      "makeup_pay_kobo": 0,
      "position_cancelled_at": null,
      "booking_id": "2eeae7ea-e037-41db-92c7-ccce4fd7e011",
      "booking_code": "ZS86AVUF",
      "dispatch_state": "dispatching",
      "caregiver_id": null,
      "caregiver_name": null
    },
    {
      "id": "a2e2d53a-501b-4bac-bc70-4102b4d8cde4",
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "provider_pay_kobo": 6800000,
      "visit_minutes": 240,
      "visit_days": 26,
      "filled_at": null,
      "first_filled_at": null,
      "unstaffed_days": 6,
      "unstaffed_alerted_at": "2026-12-02T10:07:06.186810",
      "makeup_days": 6,
      "makeup_pay_kobo": 0,
      "position_cancelled_at": null,
      "booking_id": "4844c4ef-9e23-45ac-a4ec-e6490d7ce19b",
      "booking_code": "0KO72RP2",
      "dispatch_state": "dispatching",
      "caregiver_id": null,
      "caregiver_name": null
    }
  ]
}
```

`GET /admin/packages/orders/{id}/unfilled-slots` (`bookings.read`) returns the same body as the patient's 2.2.

### 3.3 Cancel a place, or the package, for the patient

`POST /admin/packages/orders/{id}/slots/{slot_id}/cancel` and `POST /admin/packages/orders/{id}/cancel-unfilled`, both `bookings.cancel`, both need a `reason` (audited as `package_order.cancel_unfilled_slot` / `package_order.cancel`). Same rules as the patient's. The refund request is raised as **staff**, so a different admin must approve it (RF-D11).

<!-- capture: 025-admin-cancel-place.json request.body -->
```json
{
  "reason": "Patient phoned to cancel the place"
}
```

<!-- capture: 025-admin-cancel-place.json response.body keys=outcome,refund_id,suggested_refund_kobo -->
```json
{
  "outcome": "cancelled",
  "refund_id": "5432380d-e761-4867-9285-2955159852cb",
  "suggested_refund_kobo": 25500000
}
```

<!-- capture: 023-admin-cancel-place-without-permission.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: bookings.cancel"
}
```

<!-- capture: 024-admin-cancel-place-needs-a-reason.json response.body -->
```json
{
  "detail": [
    {
      "type": "missing",
      "loc": [
        "body",
        "reason"
      ],
      "msg": "Field required",
      "input": {}
    }
  ]
}
```

### 3.4 The refund request

It is in the existing refund queue (`GET /admin/refunds?order_id=...`), keyed to the order, reason `no_caregiver_found`, approved through the existing approve flow (Finance limit, separation of duties). Trimmed:

<!-- capture: 012-admin-refund-queue.json response.body path=items first=1 -->
```json
[
  {
    "id": "7a2b8370-3219-4474-a942-91562be5d503",
    "booking_id": null,
    "order_id": "4391be11-2a15-46a0-afbb-4cc1f6502a09",
    "order_code": "PKG-RX2CO2WS",
    "booking_code": null,
    "status": "pending_approval",
    "reason_code": "no_caregiver_found",
    "origin": "system",
    "suggested_amount_naira": 255000.0,
    "amount_naira": null,
    "destination": null,
    "take_back_from_caregiver": false,
    "take_back_naira": 0.0,
    "failure_reason": null,
    "note": "Package PKG-RX2CO2WS: carer 2 never filled, cancelled for the rest of the term. Position value 8500000 kobo a month x 3 months, re-priced: suggested 25500000 kobo.",
    "rejected_reason": null,
    "requested_by": null,
    "approved_by": null,
    "review_flagged_at": null,
    "review_reason": null,
    "created_at": "2026-12-02T10:07:05.214794",
    "approved_at": null,
    "processed_at": null,
    "max_approvable_naira": 505000.0,
    "available_actions": [
      "approve",
      "reject"
    ]
  }
]
```

## 4. Polling

Nothing to poll fast. The backend recounts twice an hour (minutes 18 and 48); a place's count changes once a day. Re-read `GET .../unfilled-slots` when the patient opens My package and after any cancel.

## 5. Verification

| Behaviour | How | Status |
|---|---|---|
| Order read shows `extension_days` and the moved `ends_on` | capture 002 | verified live |
| Unfilled view: counts, alert, option dates, suggested refunds, blocked codes | captures 003, 007, 014, 018 | verified live (time simulated) |
| Cancel a place: refund request, place void, extension shrinks, repeat changes nothing | captures 010, 011, 012 | verified live (time simulated) |
| Refused: filled place, too early, another patient's order | captures 008, 019, 009 | verified live |
| Whole-order cancel (Carers Basic), repeat | captures 015, 016 | verified live (time simulated) |
| Whole-order cancel keeps a specialist visit's share (Carers Gold) | unit test | not captured |
| Admin queue `overdue` flag and filter, order page fields, make-up days on a one-month child | captures 005, 006, 021 | verified live (time simulated) |
| Admin cancel as staff, 403 without `bookings.cancel`, 422 without a reason | captures 023, 024, 025 | verified live |
| Patient in-app notices | capture 004 | verified live; **push not verified** (no device token in the run) |
| Admin e-mail | unit test with a fake mail provider | **not captured live** (see Source of truth) |
| Make-up on a last month of a longer package, with its top-up; an unpaid renewal moved with the end date; a paid renewal freezes it | unit tests | not captured (needs months of simulated time) |
| Races: a carer accepting while the patient cancels, the sweep during a cancel, two sweeps at once | unit tests | not captured |
