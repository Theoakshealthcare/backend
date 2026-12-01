# FE integration guide: care packages, cancel and refund (patient app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-cancel` (slice 8, migration `0051_care_package_cancel`, stacked on the renewal slice) of care packages; [design](plans/2026-11-30-care-packages.md) (sections 4, 11, 14 question 5), [SOP](sop/2026-12-01-care-package-cancel.md). Buying is [the orders guide](fe-integration-guide-patient-care-package-orders.md), renewing is [the renewal guide](fe-integration-guide-patient-care-package-renewal.md); the refund queue is [the admin guide](fe-integration-guide-admin.md) section 12.12 |
| **Audience** | `apps/patient` ("Cancel package", the refund status on My package), the admin console (cancel for a patient, package refunds in the existing queue) |
| **Base URL** | every path starts with `/api/v1`; patient and admin tokens as in the other guides |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-package-cancel/`](fe-captures/patient-care-package-cancel/), written by `scripts/capture_care_package_cancel.py` against the running API and Postgres. **Paystack was a local fake**, including the refund's `refund.processed` webhook. **The passing of time was SIMULATED**: an order's term was moved back in the database so that "today" falls in month 2 of 3, and the real rollover job and the real refund send job were run in the script. `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed and say so. IDs, codes and dates change on every capture run; the personal data is placeholder |

## 1. What this is, in the app's terms

The patient cancels a package in the app. **Care does not stop that day: it ends with the month that has already started** (`effective_on` is the last day of care). Months that have started are used and are never refunded. Every later month is cancelled: its carers are released and told, its visits are cancelled, and nothing more is ever created for it. **The unused months are refunded at the monthly price, less the upfront term discount that no longer applies.**

**Nothing is refunded by the cancel itself.** It creates a refund *request*; a person at Oakly approves it (and may approve less), then it is sent to the card the patient paid with through the same refund flow as every other refund. So the app must say "we will review your refund", never "you have been refunded", until `refund.status` is `succeeded`.

* **Before the term starts** nothing is used, so **the whole payment** is the suggested refund (the discount is not taken back).
* **An unpaid order** is simply closed (an unpaid renewal is expired): no refund, no charge.
* **A package in its last month** cannot be cancelled (`nothing_to_cancel`): there is nothing left to cancel.
* **A package with a paid renewal** cannot be cancelled until the renewal is cancelled (`renewal_paid`); an unpaid renewal is closed with it.

## 2. Patient app

### 2.1 Before the confirm button: `GET /packages/orders/{id}/cancellation-preview`

Read-only. Show these numbers on the confirmation screen. Before the term starts (nothing used):

<!-- capture: 003-preview-before-the-start.json response.body -->
```json
{
  "can_cancel": true,
  "blocked_code": null,
  "blocked_message": null,
  "kind": "paid",
  "effective_on": "2026-12-02",
  "months_used": 0,
  "months_unused": 3,
  "monthly_list_kobo": 22000000,
  "paid_kobo": 65500000,
  "unused_value_kobo": 66000000,
  "discount_clawed_back_kobo": 0,
  "refund_kobo": 65500000,
  "already_refunded_kobo": 0,
  "needs_approval": true,
  "voids": {
    "slots": 2,
    "visits": 3
  },
  "message": "Nothing has started yet, so the whole package is cancelled and the whole payment is refunded once Oakly approves it."
}
```

In month 2 of 3 (two months have started; one is unused). The refund is `unused_value_kobo` (22,000,000) minus `discount_clawed_back_kobo` (500,000):

<!-- capture: 012-preview-in-month-two.json response.body -->
```json
{
  "can_cancel": true,
  "blocked_code": null,
  "blocked_message": null,
  "kind": "paid",
  "effective_on": "2026-12-06",
  "months_used": 2,
  "months_unused": 1,
  "monthly_list_kobo": 22000000,
  "paid_kobo": 65500000,
  "unused_value_kobo": 22000000,
  "discount_clawed_back_kobo": 500000,
  "refund_kobo": 21500000,
  "already_refunded_kobo": 0,
  "needs_approval": true,
  "voids": {
    "slots": 2,
    "visits": 1
  },
  "message": "Your care continues until the end of the month that has started. The months after it are cancelled."
}
```

`refund_kobo` is **a suggestion**: a person approves it and may approve less, never more than what is left to refund (`already_refunded_kobo` is what earlier refunds of this order already took). `voids` is how many later slots and visits will be cancelled. `can_cancel: false` carries `blocked_code` (`already_cancelled`, `nothing_to_cancel`, `order_not_cancellable`) and a message to show. Another patient's order is `404 order_not_found`.

<!-- capture: 007-preview-of-a-cancelled-order.json response.body keys=can_cancel,blocked_code,blocked_message -->
```json
{
  "can_cancel": false,
  "blocked_code": "already_cancelled",
  "blocked_message": "This order is already cancelled."
}
```

### 2.2 The confirm button: `POST /packages/orders/{id}/cancel`

Body `{"reason": "..."}` (optional, at most 500 characters; send `{}` or no body). Cancelling before the term starts:

<!-- capture: 005-cancel-before-the-start.json request.body -->
```json
{
  "reason": "Changed my mind"
}
```

<!-- capture: 005-cancel-before-the-start.json response.body keys=outcome -->
```json
{
  "outcome": "cancelled"
}
```

The response is the whole order (`order`, the same shape as every order read) with `status: "cancelled"` and the new `cancellation` object. Cancelling in month 2 of 3 (`order` trimmed to the parts that changed):

<!-- capture: 013-cancel-in-month-two.json response.body path=order keys=status,cancellation -->
```json
{
  "status": "cancelled",
  "cancellation": {
    "cancelled_at": "2026-12-01T23:12:30.789504",
    "effective_on": "2026-12-06",
    "months_used": 2,
    "reason": "Moving abroad",
    "cancelled_by": "patient",
    "refund": {
      "status": "pending_approval",
      "suggested_kobo": 21500000,
      "approved_kobo": null,
      "refunded_kobo": 0,
      "requested_at": "2026-12-01T23:12:30.809289",
      "processed_at": null
    }
  }
}
```

**The call is idempotent**: repeating it returns `200` with `outcome: "already_cancelled"`, nothing changes, the first request's reason stands and there is still one refund request.

<!-- capture: 006-cancel-again.json response.body keys=outcome -->
```json
{
  "outcome": "already_cancelled"
}
```

Errors (every error is `detail: {code, message, ...}`):

| Situation | Status | `detail.code` |
|---|---|---|
| Someone else's order | `404` | `order_not_found` |
| The package is in its last month | `409` | `nothing_to_cancel` |
| The order is expired, or in a state that cannot be cancelled | `409` | `order_not_cancellable` |
| The package has a paid renewal | `409` | `renewal_paid`, with `renewal_order_id`: cancel that first |
| An unpaid order and Paystack cannot be asked whether it was paid | `503` | `payment_check_unavailable`: nothing changed, retry |

<!-- capture: 004-cancel-other-patient.json response.body -->
```json
{
  "detail": {
    "code": "order_not_found",
    "message": "We could not find that order."
  }
}
```

<!-- capture: 024-cancel-last-month.json response.body -->
```json
{
  "detail": {
    "code": "nothing_to_cancel",
    "message": "This package is in its last month, so there is nothing left to cancel."
  }
}
```

### 2.3 After the cancel: reading the order

`status` is `cancelled` straight away, but **the care continues until `cancellation.effective_on`**: show the care team of the months that have started as normal. The later months' positions are `void` and their visits `skipped`:

<!-- capture: 014-order-after-cancel.json response.body keys=status,cancellation,care_team -->
```json
{
  "status": "cancelled",
  "cancellation": {
    "cancelled_at": "2026-12-01T23:12:30.789504",
    "effective_on": "2026-12-06",
    "months_used": 2,
    "reason": "Moving abroad",
    "cancelled_by": "patient",
    "refund": {
      "status": "pending_approval",
      "suggested_kobo": 21500000,
      "approved_kobo": null,
      "refunded_kobo": 0,
      "requested_at": "2026-12-01T23:12:30.809289",
      "processed_at": null
    }
  },
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer One",
      "booking_id": "94baa406-7959-463c-a25d-3514f09ac7b0"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "849d0c5c-a885-46be-94bd-23a3cdac54e9"
    },
    {
      "month_index": 2,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer One",
      "booking_id": "986109aa-d7af-48a8-a77a-6b4acf7a01ea"
    },
    {
      "month_index": 2,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "bcb1877c-a6fc-4827-8b0c-2dfd1567348e"
    },
    {
      "month_index": 3,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "void",
      "caregiver_name": null,
      "booking_id": "0d7a72a0-8d47-4b11-8dea-ce1a3ac4269b"
    },
    {
      "month_index": 3,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "void",
      "caregiver_name": null,
      "booking_id": "154d48cb-46d0-42bf-a016-9580b4a4763f"
    }
  ]
}
```

<!-- capture: 015-visits-after-cancel.json response.body path=visits keys=month_index,kind,status,scheduled_for -->
```json
[
  {
    "id": "ae9c554f-6dc8-40ec-991e-e88cfcf3e606",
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
    "id": "58e4153e-152a-44d0-b91e-c46afc396698",
    "month_index": 2,
    "kind": "physiotherapist",
    "kind_label": "Physiotherapist",
    "source": "plan",
    "status": "pending_schedule",
    "scheduled_for": null,
    "provider_name": null,
    "booking_id": null
  },
  {
    "id": "9ff3c15a-9870-4104-9ce5-bd10e54aa8d2",
    "month_index": 3,
    "kind": "physiotherapist",
    "kind_label": "Physiotherapist",
    "source": "plan",
    "status": "skipped",
    "scheduled_for": null,
    "provider_name": null,
    "booking_id": null
  }
]
```

`cancellation.refund` is null when nothing was refundable. Its `status` is the refund's: `pending_approval` (we are reviewing it), `approved`, `processing` (sent to the bank, may take days), `needs_attention` (Oakly will contact the patient for bank details), `succeeded`, `rejected`, `failed`, `closed` or `needs_review` (a person is checking). `suggested_kobo` is what the rule worked out, `approved_kobo` what Oakly agreed (null until approved), `refunded_kobo` what has really been sent back. Once sent:

<!-- capture: 021-order-refunded.json response.body keys=status,cancellation -->
```json
{
  "status": "cancelled",
  "cancellation": {
    "cancelled_at": "2026-12-01T23:12:30.789504",
    "effective_on": "2026-12-06",
    "months_used": 2,
    "reason": "Moving abroad",
    "cancelled_by": "patient",
    "refund": {
      "status": "succeeded",
      "suggested_kobo": 21500000,
      "approved_kobo": 21500000,
      "refunded_kobo": 21500000,
      "requested_at": "2026-12-01T23:12:30.809289",
      "processed_at": "2026-12-01T23:12:30.944853"
    }
  }
}
```

An unpaid order that is cancelled is closed with no refund (`status` `cancelled`; an unpaid renewal becomes `expired`) and its `payment_url` is gone:

<!-- capture: 023-cancel-unpaid.json response.body path=order keys=status,payment_url,cancellation -->
```json
{
  "status": "cancelled",
  "payment_url": null,
  "cancellation": {
    "cancelled_at": "2026-12-01T23:12:31.073215",
    "effective_on": "2026-12-02",
    "months_used": 0,
    "reason": null,
    "cancelled_by": "patient",
    "refund": {
      "status": "pending_approval",
      "suggested_kobo": 17000000,
      "approved_kobo": null,
      "refunded_kobo": 0,
      "requested_at": "2026-12-01T23:12:31.094895",
      "processed_at": null
    }
  }
}
```

### 2.4 What the patient is told

In-app notices in the feed (`GET /patient/notifications`): `package_cancelled` ("your care continues until D"), `refund_started`, `refund_completed` and, if Paystack needs the bank account, `refund_needs_bank_details`. Every one has `data.target` `package_order` and `data.order_id`: open that order. (There is no push or e-mail for these yet: follow-up.)

<!-- capture: 022-notifications.json response.body path=items keys=type,title,body,data first=4 -->
```json
[
  {
    "id": "cb53e86b-e2a7-5a67-aa55-8342b1875ddf",
    "type": "refund_completed",
    "title": "Refund complete",
    "body": "Your refund has been sent.",
    "data": {
      "target": "package_order",
      "order_id": "118f435d-7611-48e6-95f6-297abf156906"
    },
    "read_at": null,
    "created_at": "2026-12-01T23:12:30.954904"
  },
  {
    "id": "d082a1e6-c748-59a6-a58e-3d4f8c5943df",
    "type": "refund_started",
    "title": "Refund started",
    "body": "We've started your refund.",
    "data": {
      "target": "package_order",
      "order_id": "118f435d-7611-48e6-95f6-297abf156906"
    },
    "read_at": null,
    "created_at": "2026-12-01T23:12:30.933355"
  },
  {
    "id": "35cd0926-cb80-507c-851a-7916094e8407",
    "type": "package_cancelled",
    "title": "Your care package is cancelled",
    "body": "Your care continues until 06 Dec. We'll review your refund and tell you when it is sent.",
    "data": {
      "target": "package_order",
      "order_id": "118f435d-7611-48e6-95f6-297abf156906"
    },
    "read_at": null,
    "created_at": "2026-12-01T23:12:30.811213"
  },
  {
    "id": "7bdfff76-58b3-51df-a3bc-67095a89bd92",
    "type": "package_cancelled",
    "title": "Your care package is cancelled",
    "body": "Your care continues until 02 Dec. We'll review your refund and tell you when it is sent.",
    "data": {
      "target": "package_order",
      "order_id": "70501d15-2421-46aa-876c-a43f318d2ea9"
    },
    "read_at": null,
    "created_at": "2026-12-01T23:12:29.605176"
  }
]
```

### UX consequences the app must surface

1. **Say when care ends** (`effective_on`) and that the month that has started is not refunded.
2. **Show the refund as a suggestion that Oakly approves**, with the breakdown: unused months, the term discount that no longer applies, the refund. Never promise the amount or say "refunded" before `succeeded`.
3. **The refund goes back to the card the patient paid with** and a bank can take several days to show it.
4. A package with a paid renewal must be handled in order: cancel the renewal first (`renewal_paid`).
5. After the cancel the app must **not offer to renew** the order (a cancelled order is never renewed by the server).

## 3. Admin console

### 3.1 Cancel for the patient: `POST /admin/packages/orders/{id}/cancel`

Permission `bookings.cancel`. The reason is **required** and is audited (`package_order.cancel`). Same rules as the patient's cancel. The answer is `{outcome, order}` with the admin order detail (which now has `cancellation`, `refund_kobo` and `cancelled_by_admin_id`). `GET /admin/packages/orders/{id}/cancellation-preview` (`bookings.read`) is the same preview the patient sees.

<!-- capture: 025-admin-cancel-without-permission.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: bookings.cancel"
}
```

<!-- capture: 026-admin-cancel-needs-a-reason.json response.body -->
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

<!-- capture: 027-admin-cancel.json response.body path=order keys=status,cancellation,cancelled_by_admin_id,refund_kobo -->
```json
{
  "status": "cancelled",
  "cancellation": {
    "cancelled_at": "2026-12-01T23:12:31.312569",
    "effective_on": "2026-12-02",
    "months_used": 0,
    "reason": "Patient phoned to cancel",
    "cancelled_by": "admin",
    "refund": {
      "status": "pending_approval",
      "suggested_kobo": 65500000,
      "approved_kobo": null,
      "refunded_kobo": 0,
      "requested_at": "2026-12-01T23:12:31.338391",
      "processed_at": null
    }
  },
  "cancelled_by_admin_id": "f69292aa-310e-46ae-8e62-95e7e27df427",
  "refund_kobo": 0
}
```

**The refund request is raised as STAFF**: the admin who cancelled cannot approve it (RF-D11), another admin must:

<!-- capture: 028-admin-approve-own-request.json response.body -->
```json
{
  "detail": "You raised this refund, so someone else must approve it."
}
```

### 3.2 The refund in the existing queue

`GET /admin/refunds` and `GET /admin/refunds/{id}` list a package refund like any other, with **`booking_id` null and `order_id`, `order_code` set** (new nullable fields; the list also filters by `order_id`). In the detail, **`order` replaces `booking`** (`booking` is null): what the order paid, the months used, what is refundable, and `staffed_months` (the months a carer actually worked, among the months that ran). There is no caregiver take-back and no wallet for a package refund (`422`). Everything else (approve, reject, retry, bank details, close, resolve, the Finance limit, the separation of duties) is the existing flow, unchanged.

<!-- capture: 016-admin-refund-queue.json response.body path=items first=1 keys=id,booking_id,order_id,order_code,status,reason_code,origin,suggested_amount_naira,amount_naira,available_actions -->
```json
[
  {
    "id": "d3cfb56e-99a5-47b7-90b6-0859d554a1c9",
    "booking_id": null,
    "order_id": "118f435d-7611-48e6-95f6-297abf156906",
    "order_code": "PKG-NENTBD7G",
    "booking_code": null,
    "status": "pending_approval",
    "reason_code": "cancelled_by_booker",
    "origin": "system",
    "suggested_amount_naira": 215000.0,
    "amount_naira": null,
    "destination": null,
    "take_back_from_caregiver": false,
    "take_back_naira": 0.0,
    "failure_reason": null,
    "note": "Package PKG-NENTBD7G cancelled; 2 of 3 months used. Unused 1 x 22000000 = 22000000 kobo, discount clawed back 500000, suggested 21500000 kobo (capped by what is left to refund).",
    "rejected_reason": null,
    "requested_by": null,
    "approved_by": null,
    "review_flagged_at": null,
    "review_reason": null,
    "created_at": "2026-12-01T23:12:30.809289",
    "approved_at": null,
    "processed_at": null,
    "max_approvable_naira": 655000.0,
    "available_actions": [
      "approve",
      "reject"
    ]
  }
]
```

<!-- capture: 017-admin-refund-detail.json response.body keys=status,booking,order,suggestion_why,needs_super_admin,take_back_preview_naira,note -->
```json
{
  "status": "pending_approval",
  "booking": null,
  "order": {
    "code": "PKG-NENTBD7G",
    "plan": "Carers Gold",
    "status": "cancelled",
    "term_months": 3,
    "months_used": 2,
    "cancel_effective_on": "2026-12-06",
    "cancelled_by": "patient",
    "cancel_reason": "Moving abroad",
    "total_naira": 655000.0,
    "paystack_fee_naira": 250.0,
    "refunded_naira": 0.0,
    "refundable_naira": 655000.0,
    "staffed_months": [
      1,
      2
    ]
  },
  "suggestion_why": "The unused months of the cancelled package at the monthly price, less the upfront term discount that no longer applies; months that had started are not refunded. The note has the working.",
  "needs_super_admin": false,
  "take_back_preview_naira": null,
  "note": "Package PKG-NENTBD7G cancelled; 2 of 3 months used. Unused 1 x 22000000 = 22000000 kobo, discount clawed back 500000, suggested 21500000 kobo (capped by what is left to refund)."
}
```

<!-- capture: 018-admin-approve.json response.body keys=status,amount_naira,destination,approved_at -->
```json
{
  "status": "approved",
  "amount_naira": 215000.0,
  "destination": "original_method",
  "approved_at": "2026-12-01T23:12:30.881139"
}
```

Sent by the same job as every refund, confirmed by Paystack's webhook:

<!-- capture: 019-send-job.json response.body -->
```json
{
  "refunds_sent_to_paystack": 1,
  "refunds_on_the_fake_paystack": 1
}
```

<!-- capture: 029-admin-approve-by-another.json response.body keys=status,amount_naira,origin -->
```json
{
  "status": "approved",
  "amount_naira": 600000.0,
  "origin": "staff"
}
```

**A payment that arrived after the order expired or was cancelled** (`refund_required: true` on the admin order) is raised by hand: `POST /admin/packages/orders/{id}/refund-request` (`refunds.request`) with `{"amount_kobo": 17000000, "reason_code": "paid_after_cancellation", "note": "..."}` answers `201 {refund_id, status, suggested_kobo}`; `422 refund_invalid` (a running order, no payment, an amount above what is left), `409 refund_in_progress`, `404 order_not_found`. It waits in the queue for a different admin to approve (not live-captured: backend tests only).

**Limits**: a package refund is large, so under the existing rule (Finance up to the policy limit, above it a Super Admin) it will almost always need a Super Admin. That is the unchanged `finance_refund_limit_naira` setting.

## 4. State and polling

| State | App behaviour |
|---|---|
| `status: active` | "Cancel package" is offered (read the preview first) |
| `status: cancelled`, `cancellation.effective_on` in the future | "Cancelled, care until D"; the started months still run |
| `cancellation.refund.status: pending_approval` | "We are reviewing your refund" |
| `approved` / `processing` | "Your refund is on its way" |
| `needs_attention` | "We need your bank details: our team will contact you" |
| `succeeded` | "Refunded" with `refunded_kobo` |
| `rejected` / `closed` | "Contact support" (a person decided not to, or gave up) |

No polling is needed beyond the order read the screen already makes; the feed notices tell the patient when the refund moves.

## 5. Verification table

| Behaviour | Status |
|---|---|
| Preview before the start (whole payment) and in month 2 of 3 (discount clawed back) | verified live (003, 012) |
| Cancel before the start, in month 2, repeat (idempotent), another patient's order, last month, unpaid | verified live (004 to 006, 013, 023, 024) |
| Later month's positions `void` and visits `skipped`, used months untouched | verified live (014, 015) |
| The refund request in the existing queue, approve, send (real job), Paystack processed webhook, order records it | verified live (016 to 021; Paystack, the send job's clock and the webhook are SIMULATED) |
| Patient notices (cancelled, refund started, refund complete) | verified live (022) |
| Admin cancel, 403 without `bookings.cancel`, 422 without a reason, approver separation | verified live (025 to 029) |
| The refund formula at terms 1, 2, 3, 5, 6, 8, 9, 12 for every number of months used | backend tests only (a pure function) |
| `renewal_paid`, `payment_check_unavailable`, an unpaid order that Paystack had in fact been paid, never more than paid, three cancels at once | backend tests only, not captured |
| `POST /admin/packages/orders/{id}/refund-request` (the way back for a payment after expiry or cancellation) | backend tests only, not captured |
| A real Paystack refund, a real card receiving it, push or e-mail for the notices, any app or console screen | **NOT verified** |
