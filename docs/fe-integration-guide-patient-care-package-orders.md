# FE integration guide: care packages, orders and payment (patient app)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-orders`, migration `0043`, slice 3 of care packages; [design](plans/2026-11-30-care-packages.md) (sections 3.2, 4, 6, 8, 12), [SOP](sop/2026-11-30-care-package-orders.md). Slice 1 (catalogue, quote) is [its own guide](fe-integration-guide-patient-care-packages.md) |
| **Audience** | `apps/patient` (checkout, "My packages"). The admin console reads orders (section 8); the caregiver app is not touched |
| **Base URL** | every path starts with `/api/v1`; every call needs `Authorization: Bearer <access token>` of a signed-in **patient** (a caregiver token is `403`) |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-package-orders/`](fe-captures/patient-care-package-orders/), written by `scripts/capture_care_package_orders.py` against the running API and Postgres. **Paystack was a local fake** (see the verification table). `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed with `first=` / `keys=` and say so. IDs, codes and the start date change on every capture run; the personal data is placeholder |

> **Update (slice 7, renewal).** Every order response (create, read, list, payment link, verify-payment) now also carries four fields: `renews_order_id` (string or null), `renewal_of` (object or null), `renewal` (object or null) and `renewal_opens_on` (date or null). The bodies captured below were recorded before they existed, so they do not show them; their real shape, live-captured, is in [the renewal guide](fe-integration-guide-patient-care-package-renewal.md) (sections 2 and 3). `POST /packages/orders` also accepts an optional `renews_order_id`. The admin orders list gains `renews_order_id` and `ends_on` per row and the filters `is_renewal` and `ends_within_days`.

## 1. What this is, in the app's terms

Checkout for a care package. The patient has finished the questionnaire and seen the quote (`POST /packages/quote`); now they pay. **The patient sends what they chose, never a price**: the server prices the selection again with the live catalogue, saves a snapshot (price, term, discount, add-ons, tasks, conditions, either/or picks, address), and starts a Paystack payment for exactly that total. The order then waits for the payment.

**This guide covers selling and paying.** Once an order is paid its first month is staffed: the server creates the carer/nurse positions and offers them to caregivers. That is [its own guide](fe-integration-guide-patient-care-package-staffing.md). Two fields describe it on EVERY order response (create, get, list items, payment-link, `verify-payment`'s `order`): `staffing` (`null` until paid) and `care_team` (an empty list until paid); both are explained there. There is still no cancel, refund, renewal or visit schedule: do not promise any of them ("Your package is confirmed and paid; Oakly is finding your carers" is the honest text).

| Call | Use it for |
|---|---|
| `POST /packages/orders` | The "Pay" button. Creates the order and returns the Paystack checkout link (`payment_url`) |
| `GET /packages/orders` / `GET /packages/orders/{id}` | "My packages", and the status after the patient returns from the checkout page |
| `POST /packages/orders/{id}/payment-link` | The "Pay now" link of an unpaid order after an app restart |
| `POST /packages/orders/{id}/verify-payment` | The reconcile call: when the patient returns from the checkout page, ask the server to check with Paystack |

### Order states (what the app does in each)

| `status` | `payment_status` | Meaning | App |
|---|---|---|---|
| `pending_payment` | `pending` | Created, waiting for the payment until `payment_expires_at` (24 hours by default) | Show "Pay now" with `payment_url`; a countdown to `payment_expires_at` |
| `active` | `paid` | Paid and staffing started | Show it as a paid package with its `starts_on` / `ends_on` and the care team (see the [staffing guide](fe-integration-guide-patient-care-package-staffing.md)) |
| `expired` | `pending` | The window closed unpaid | Show "expired", offer to start a new order (a new `idempotency_key`) |
| `pending_payment` or `expired` | `pending` | **`refund_required` is `true`**: a charge arrived that matched nothing (wrong amount or currency). The order is NOT paid and its link is gone (`payment_url` is `null`) | Show "We received a payment we could not match to this order. Oakly support will contact you." Do not offer to pay again |
| `expired` | `paid` | Money arrived AFTER it expired; `refund_required` is `true` | Show "We received your payment after this order expired; Oakly support will contact you". Never offer to pay again |
| `completed`, `cancelled` | | Defined, but nothing sets them yet | Do not build for them yet |

## 2. `POST /packages/orders`

Request fields (anything not listed is refused with a FastAPI `422`; there is **no** price, patient, plan or status field):

| Field | Required | Notes |
|---|---|---|
| `idempotency_key` | yes | 16 to 64 characters, letters, digits, `-` or `_`. **Make one random id per checkout screen** (a UUID) and reuse it for every retry of that checkout; a new checkout gets a new key |
| `task_codes`, `condition_codes`, `term_months`, `addon_codes` | tasks yes | exactly as in the quote |
| `tier` | **yes** | `basic` / `gold` / `premium` (optional on the quote, required here) |
| `specialist_choices` | when the quote said so | one `{kinds, kind}` per entry of the quote's `choices_required`: `kinds` copied from it, `kind` the patient's pick |
| `starts_on` | no | `YYYY-MM-DD`, from today up to 60 days ahead; left out it is **tomorrow** (Lagos time) |
| `expected_total_kobo` | recommended | the total the patient was shown. **Never used as the price**; if it no longer matches the server's total, nothing is created (`409 price_changed`) |
| `patient_address`, `patient_latitude`, `patient_longitude`, `patient_city`, `patient_state`, `booking_for` | yes | where the care happens, as on a normal booking |
| `channels` | no | `["card"]`, `["bank_transfer"]` or both: which methods Paystack's checkout shows |

A new order: **201**. Carers Basic, one month (request and response):

<!-- capture: 001-create-carers-basic.json request.body -->
```json
{
  "idempotency_key": "029f22a22f374fb8aa915b9baec83b51",
  "task_codes": [
    "bathing_grooming",
    "laundry"
  ],
  "condition_codes": [],
  "term_months": 1,
  "tier": "basic",
  "addon_codes": [],
  "specialist_choices": [],
  "patient_address": "12 Placeholder Street, Ikeja",
  "patient_latitude": 6.6018,
  "patient_longitude": 3.3515,
  "patient_city": "Lagos",
  "patient_state": "Lagos",
  "booking_for": "Myself",
  "expected_total_kobo": 17000000
}
```

<!-- capture: 001-create-carers-basic.json response.body -->
```json
{
  "id": "8ab55e39-fb23-4bc9-a811-3e788af0ce0d",
  "order_code": "PKG-05MS70XW",
  "status": "pending_payment",
  "payment_status": "pending",
  "family": "carer",
  "tier": "basic",
  "plan": {
    "display_name": "Carers Basic",
    "provider_slots": [
      {
        "kind": "carer",
        "count": 2
      }
    ],
    "monthly_visits": []
  },
  "term_months": 1,
  "starts_on": "2026-12-02",
  "ends_on": "2027-01-01",
  "price": {
    "monthly_package_kobo": 17000000,
    "monthly_addons_kobo": 0,
    "subtotal_kobo": 17000000,
    "discount_kobo": 0,
    "total_kobo": 17000000
  },
  "addons": [],
  "task_codes": [
    "bathing_grooming",
    "laundry"
  ],
  "condition_codes": [],
  "specialist_choices": [],
  "patient_address": "12 Placeholder Street, Ikeja",
  "patient_latitude": 6.6018,
  "patient_longitude": 3.3515,
  "patient_city": "Lagos",
  "patient_state": "Lagos",
  "booking_for": "Myself",
  "paystack_reference": "PKG_05MS70XW_bb54caeb",
  "payment_url": "https://checkout.paystack.com/ac_bdbdc45b5e25",
  "payment_access_code": "ac_bdbdc45b5e25",
  "payment_expires_at": "2026-12-02T15:25:19.157282",
  "paid_at": null,
  "paid_kobo": null,
  "refund_required": false,
  "created_at": "2026-12-01T15:25:19.167926",
  "staffing": null,
  "care_team": [],
  "payment_error": null
}
```

Money is integer kobo everywhere; `price.total_kobo` is what Paystack is asked to charge. The `plan` is a snapshot of what was sold. `payment_error` is only on this create response.

A bigger order: Carers Gold, six months, the doctor add-on, the either/or visit chosen, a start date, bank transfer only. Only the parts that differ are shown:

<!-- capture: 005-create-gold-six-months-addon.json request.body -->
```json
{
  "idempotency_key": "1a962de30593479f87f38a9e6e4667e8",
  "task_codes": [
    "bathing_grooming",
    "laundry"
  ],
  "condition_codes": [
    "diabetes"
  ],
  "term_months": 6,
  "tier": "gold",
  "addon_codes": [
    "doctor_visit"
  ],
  "specialist_choices": [
    {
      "kinds": [
        "nutritionist",
        "physiotherapist"
      ],
      "kind": "physiotherapist"
    }
  ],
  "patient_address": "12 Placeholder Street, Ikeja",
  "patient_latitude": 6.6018,
  "patient_longitude": 3.3515,
  "patient_city": "Lagos",
  "patient_state": "Lagos",
  "booking_for": "Myself",
  "starts_on": "2026-12-08",
  "channels": [
    "bank_transfer"
  ],
  "expected_total_kobo": 161000000
}
```

<!-- capture: 005-create-gold-six-months-addon.json response.body keys=price,addons,specialist_choices,condition_codes,starts_on,ends_on,term_months -->
```json
{
  "price": {
    "monthly_package_kobo": 22000000,
    "monthly_addons_kobo": 5000000,
    "subtotal_kobo": 162000000,
    "discount_kobo": 1000000,
    "total_kobo": 161000000
  },
  "addons": [
    {
      "code": "doctor_visit",
      "display_name": "Monthly doctor visit",
      "visit_kind": "doctor",
      "monthly_price_kobo": 5000000
    }
  ],
  "specialist_choices": [
    {
      "kind": "physiotherapist",
      "kinds": [
        "nutritionist",
        "physiotherapist"
      ]
    }
  ],
  "condition_codes": [
    "diabetes"
  ],
  "starts_on": "2026-12-08",
  "ends_on": "2027-06-07",
  "term_months": 6
}
```

### Retrying: the same `idempotency_key` never makes a second order

Sending the same key and the same request again (a timeout, a double tap, a retry after the app was killed) returns **200** and the **same** order, with the same `payment_url`. Compare `id`: it is the same.

<!-- capture: 002-create-replay-same-key.json response.body keys=id,order_code,status,payment_url -->
```json
{
  "id": "8ab55e39-fb23-4bc9-a811-3e788af0ce0d",
  "order_code": "PKG-05MS70XW",
  "status": "pending_payment",
  "payment_url": "https://checkout.paystack.com/ac_bdbdc45b5e25"
}
```

The same key with a different request is refused:

<!-- capture: 003-error-key-reused.json response.body -->
```json
{
  "detail": {
    "code": "idempotency_key_reused",
    "message": "That idempotency key was already used for a different order. Make a new key for a new checkout."
  }
}
```

### Errors on create

| Status | `detail` | When | App |
|---|---|---|---|
| 409 | `code: price_changed`, `current_total_kobo`, `expected_total_kobo` | `expected_total_kobo` is not the server's total | **Show the new total and ask the patient to confirm; then send again with `expected_total_kobo` set to `current_total_kobo` and a NEW `idempotency_key`.** Never silently charge a different amount |
| 409 | `code: idempotency_key_reused` | the key was used for a different request | a programming error in the app: make a new key per checkout |
| 422 | `code: choice_required`, `kinds` | a Gold package's either/or visit has no pick | ask the patient to choose |
| 422 | `code: invalid_choice`, `choice_not_needed` | the pick is not one of the kinds, or a pick was sent that is not needed | programming error |
| 422 | `code: invalid_start_date` | before today or more than 60 days ahead | |
| 422 | the quote's codes: `no_tasks_selected`, `unknown_task`, `unknown_condition`, `unknown_addon`, `addon_not_available`, `tier_unavailable`, `package_unavailable`, `invalid_term` | the catalogue changed since the quote | go back to the quote |
| 422 | a **list**: `[{type, loc, msg, input}]` | a field is missing, mistyped or not allowed | programming error |
| 403 / 401 | `Access denied. Patient account required.` / `Not authenticated` | wrong or no token | |
| 503 | `code: pay_terms_unavailable` | the provider pay terms are not configured (a server setup problem) | "try again later" |

<!-- capture: 004-error-price-changed.json response.body -->
```json
{
  "detail": {
    "code": "price_changed",
    "message": "The price changed since you last saw it. Please review the new total.",
    "current_total_kobo": 17000000,
    "expected_total_kobo": 16000000
  }
}
```

<!-- capture: 006-error-choice-required.json response.body -->
```json
{
  "detail": {
    "code": "choice_required",
    "message": "Choose one of: nutritionist or physiotherapist.",
    "kinds": [
      "nutritionist",
      "physiotherapist"
    ]
  }
}
```

<!-- capture: 007-error-unknown-task.json response.body -->
```json
{
  "detail": {
    "code": "unknown_task",
    "message": "Unknown task: wizardry"
  }
}
```

<!-- capture: 008-error-start-date.json response.body -->
```json
{
  "detail": {
    "code": "invalid_start_date",
    "message": "The start date must be between today and 60 days from today."
  }
}
```

**Field-nesting trap:** a `422` from the quote's own validation or the business rules is an **object** (`detail.code`); a malformed body is a **list** (`detail[0].msg`). Handle both.

<!-- capture: 009-error-extra-field.json response.body -->
```json
{
  "detail": [
    {
      "type": "extra_forbidden",
      "loc": [
        "body",
        "total_kobo"
      ],
      "msg": "Extra inputs are not permitted",
      "input": 1
    }
  ]
}
```

### When Paystack will not start the payment

The order is still created (and counted: do not create another). `payment_url` is `null` and `payment_error` has Paystack's reason. The same is true of any order you read later that is `pending_payment` with `payment_url` `null` (for example the app was killed between the two steps and the retry returned the existing order). Show "We could not start your payment" with a **Try again** button that calls `POST /packages/orders/{id}/payment-link`. (Simulated in this capture: the fake Paystack was told to refuse.)

<!-- capture: 034-create-paystack-refuses.json response.body keys=id,status,payment_url,payment_error -->
```json
{
  "id": "2b456906-b306-4279-b8d4-c96e32303554",
  "status": "pending_payment",
  "payment_url": null,
  "payment_error": "Paystack is unavailable"
}
```

## 3. Reading orders

`GET /packages/orders/{id}` returns the same order object as create (without `payment_error`). `payment_url` and `payment_access_code` are present only while the order can still be paid (`pending_payment` and before `payment_expires_at`), otherwise `null`. `condition_codes` are the patient's own and only they can read them.

<!-- capture: 012-get-order.json response.body keys=id,order_code,status,payment_status,term_months,starts_on,ends_on,payment_url,payment_expires_at,paid_at,paid_kobo,refund_required -->
```json
{
  "id": "8ab55e39-fb23-4bc9-a811-3e788af0ce0d",
  "order_code": "PKG-05MS70XW",
  "status": "pending_payment",
  "payment_status": "pending",
  "term_months": 1,
  "starts_on": "2026-12-02",
  "ends_on": "2027-01-01",
  "payment_url": "https://checkout.paystack.com/ac_bdbdc45b5e25",
  "payment_expires_at": "2026-12-02T15:25:19.157282",
  "paid_at": null,
  "paid_kobo": null,
  "refund_required": false
}
```

`GET /packages/orders?limit=20&offset=0` is newest first: `{items, total, limit, offset}` (`limit` 1 to 100, default 20). Trimmed to the first item:

<!-- capture: 013-list-orders.json response.body path=items first=1 keys=id,order_code,status,payment_status,tier,term_months,price -->
```json
[
  {
    "id": "f81ef4ea-ff46-442d-82a9-54b31f56da42",
    "order_code": "PKG-GE5FBO6F",
    "status": "pending_payment",
    "payment_status": "pending",
    "family": "carer",
    "tier": "gold",
    "plan": {
      "display_name": "Carers Gold",
      "provider_slots": [
        {
          "kind": "carer",
          "count": 2
        }
      ],
      "monthly_visits": [
        {
          "count": 1,
          "kinds": [
            "nutritionist",
            "physiotherapist"
          ]
        }
      ]
    },
    "term_months": 6,
    "starts_on": "2026-12-08",
    "ends_on": "2027-06-07",
    "price": {
      "monthly_package_kobo": 22000000,
      "monthly_addons_kobo": 5000000,
      "subtotal_kobo": 162000000,
      "discount_kobo": 1000000,
      "total_kobo": 161000000
    },
    "addons": [
      {
        "code": "doctor_visit",
        "display_name": "Monthly doctor visit",
        "visit_kind": "doctor",
        "monthly_price_kobo": 5000000
      }
    ],
    "task_codes": [
      "bathing_grooming",
      "laundry"
    ],
    "condition_codes": [
      "diabetes"
    ],
    "specialist_choices": [
      {
        "kind": "physiotherapist",
        "kinds": [
          "nutritionist",
          "physiotherapist"
        ]
      }
    ],
    "patient_address": "12 Placeholder Street, Ikeja",
    "patient_latitude": 6.6018,
    "patient_longitude": 3.3515,
    "patient_city": "Lagos",
    "patient_state": "Lagos",
    "booking_for": "Myself",
    "paystack_reference": "PKG_GE5FBO6F_bb54caeb",
    "payment_url": "https://checkout.paystack.com/ac_2b2e8a3d3fd7",
    "payment_access_code": "ac_2b2e8a3d3fd7",
    "payment_expires_at": "2026-12-02T15:25:19.208850",
    "paid_at": null,
    "paid_kobo": null,
    "refund_required": false,
    "created_at": "2026-12-01T15:25:19.219105",
    "staffing": null,
    "care_team": []
  }
]
```

Another patient's order (or an id that does not exist) is the same `404`; the app never learns that an order exists.

<!-- capture: 014-error-other-patient-order.json response.body -->
```json
{
  "detail": {
    "code": "order_not_found",
    "message": "We could not find that order."
  }
}
```

## 4. Paying

1. Open `payment_url` in the in-app browser (as for a booking).
2. When the patient returns (the app's `oaklypatient://payment-complete` deep link, or they close the page), call **`POST /packages/orders/{id}/verify-payment`**. The server asks Paystack and settles the order if it was paid. The Paystack webhook usually gets there first; calling verify afterwards, or twice, changes nothing.
3. Poll `GET /packages/orders/{id}` or call verify again (every 3 seconds for up to about 30 seconds) while `payment_status` is `pending`.

`verify-payment` answers `{outcome, order}`:

| `outcome` | Meaning |
|---|---|
| `paid` | Settled by this call |
| `already_paid` | Already paid (webhook first, or a repeat call) |
| `pending` | Paystack says it is not paid (yet) |
| `amount_mismatch` | Paystack reports a different amount: the order is NOT paid; support reviews it |
| `paid_after_expiry` | Money arrived after the order expired (`refund_required` is `true`) |

<!-- capture: 016-verify-payment-pending.json response.body keys=outcome -->
```json
{
  "outcome": "pending"
}
```

<!-- capture: 026-verify-payment-settles.json response.body keys=outcome -->
```json
{
  "outcome": "paid"
}
```

<!-- capture: 024-verify-payment-already-paid.json response.body keys=outcome -->
```json
{
  "outcome": "already_paid"
}
```

The order after the signed webhook marked it paid (status `active`, `payment_status` `paid`, `paid_kobo` the total, no `payment_url`):

<!-- capture: 021-get-order-paid.json response.body keys=status,payment_status,payment_url,paid_at,paid_kobo,refund_required -->
```json
{
  "status": "active",
  "payment_status": "paid",
  "payment_url": null,
  "paid_at": "2026-12-01T15:25:19.473778",
  "paid_kobo": 17000000,
  "refund_required": false
}
```

**A replayed webhook changes nothing.** The order below was read again after the same `charge.success` was delivered a second time: identical (the capture script asserts it).

<!-- capture: 023-get-order-after-replay.json response.body keys=status,payment_status,paid_at,paid_kobo -->
```json
{
  "status": "active",
  "payment_status": "paid",
  "paid_at": "2026-12-01T15:25:19.473778",
  "paid_kobo": 17000000
}
```

**A payment of the wrong amount or in the wrong currency does not pay the order.** Capture 017 sent a charge 1 kobo short (capture 019 the right number in USD). The order stays unpaid, but it is flagged `refund_required: true` (money is at Paystack that matches nothing) and `payment_url` is `null`, because its Paystack reference was already charged. **Show the "we could not match your payment, support will contact you" message**; do not offer another pay button. The flag stays even after the order expires:

<!-- capture: 018-get-order-after-wrong-amount.json response.body keys=status,payment_status,payment_url,paid_at,paid_kobo,refund_required -->
```json
{
  "status": "pending_payment",
  "payment_status": "pending",
  "payment_url": null,
  "paid_at": null,
  "paid_kobo": null,
  "refund_required": true
}
```

### The Pay-now link after a restart: `POST /packages/orders/{id}/payment-link`

Optional body `{"channels": [...]}` (only used if the server has to make a new link; an order keeps its first link). Returns the order object (read `payment_url`). Paystack is asked first whether it was already paid.

<!-- capture: 015-payment-link.json response.body keys=id,status,payment_url,payment_access_code,payment_expires_at -->
```json
{
  "id": "8ab55e39-fb23-4bc9-a811-3e788af0ce0d",
  "status": "pending_payment",
  "payment_url": "https://checkout.paystack.com/ac_bdbdc45b5e25",
  "payment_access_code": "ac_bdbdc45b5e25",
  "payment_expires_at": "2026-12-02T15:25:19.157282"
}
```

<!-- capture: 036-payment-link-after-recovery.json response.body keys=status,payment_url -->
```json
{
  "status": "pending_payment",
  "payment_url": "https://checkout.paystack.com/ac_0863b21492ee"
}
```

| Status | `detail.code` | When | App |
|---|---|---|---|
| 409 | `order_already_paid` (`payment_status`) | paid, or Paystack says it was and it was just settled | go to the paid screen; do not offer another link |
| 409 | `payment_window_expired` | past `payment_expires_at`, before the sweep marked it expired | "expired", start a new order |
| 409 | `order_not_payable` | status is not `pending_payment` (expired, cancelled) | "expired", start a new order |
| 409 | `payment_link_in_progress` | another request for this order's link is running | retry in a second or two |
| 409 | `payment_under_review` | a charge for a different amount or currency already came in on this order's reference | "contact support" |
| 503 | `payment_check_unavailable` | Paystack could not be asked | retry later; never treat as "unpaid" |
| 503 | `payment_link_unavailable` | Paystack would not start a link | retry later; nothing changed |
| 404 | `order_not_found` | not yours or no such order | |

<!-- capture: 025-error-payment-link-already-paid.json response.body -->
```json
{
  "detail": {
    "code": "order_already_paid",
    "message": "This order is already paid.",
    "payment_status": "paid"
  }
}
```

<!-- capture: 027-error-payment-link-window-expired.json response.body -->
```json
{
  "detail": {
    "code": "payment_window_expired",
    "message": "The time to pay for this order has run out. Please make a new order."
  }
}
```

<!-- capture: 030-error-payment-link-expired.json response.body -->
```json
{
  "detail": {
    "code": "order_not_payable",
    "message": "This order can no longer be paid. Please make a new order."
  }
}
```

<!-- capture: 035-error-payment-link-unavailable.json response.body -->
```json
{
  "detail": {
    "code": "payment_link_unavailable",
    "message": "We could not prepare your payment link right now. Please try again in a moment."
  }
}
```

<!-- capture: 037-error-verify-paystack-unreachable.json response.body -->
```json
{
  "detail": {
    "code": "payment_check_unavailable",
    "message": "We could not check your payment with our payment provider. Please try again in a moment."
  }
}
```

## 5. Expiry and a payment that comes too late

An unpaid order expires `CARE_PACKAGE_PAYMENT_WINDOW_HOURS` (24) hours after it was made; a background job marks it `expired` within about five minutes (so for a few minutes after `payment_expires_at` the status can still say `pending_payment`; trust `payment_expires_at` and the `payment_window_expired` answer).

If the patient pays on an old checkout page after the order expired, **the money is accepted by Paystack and recorded; the order does NOT come back to life and nothing is refunded or credited automatically.** The order shows `status: expired`, `payment_status: paid`, `refund_required: true`:

<!-- capture: 032-get-order-paid-after-expiry.json response.body keys=status,payment_status,payment_url,paid_at,paid_kobo,refund_required -->
```json
{
  "status": "expired",
  "payment_status": "paid",
  "payment_url": null,
  "paid_at": "2026-12-01T15:25:20.693866",
  "paid_kobo": 17000000,
  "refund_required": true
}
```

**Surface this.** Show: "We received your payment after your order expired. Oakly support will contact you." Do not show a pay button and do not tell the patient they will be refunded automatically: a person decides (a later slice builds the refund).

## 6. Explicit instructions for the app

1. **Never send, compute or display a price you did not get from the server.** Show `price` from the order or quote; send `expected_total_kobo` so a price change is caught, and show the new total on `409 price_changed` before charging anything.
2. **One `idempotency_key` per checkout, reused on every retry.** Never reuse a key for a different cart.
3. **Do not create a second order because the first call timed out.** Retry with the same key; you get the same order back.
4. **The start date is fixed when the order is created.** The default is tomorrow; if the patient may pay later than that day, ask them for a `starts_on` instead of relying on the default.
5. **`refund_required: true` means support must act**, whatever the `status` (an unmatched payment, or money after expiry). Show "support will contact you" and no pay button (sections 1, 4 and 5).
6. **After payment only the staffing exists** (the [staffing guide](fe-integration-guide-patient-care-package-staffing.md)). There is still no visit schedule for specialists, no cancel, no refund and no renewal: do not show buttons for them.
7. **Conditions and the address are the patient's health and location data**: show them only to the patient who owns the order.

## 7. Specialist picks, add-ons, discounts (what the order stores)

The order keeps the quote's numbers as they were when it was made: a later price edit changes nothing about an order already created. The either/or pick comes back as `specialist_choices: [{kinds, kind}]`, the add-ons as `addons: [{code, display_name, visit_kind, monthly_price_kobo}]`, the term discount as `price.discount_kobo` (flat, once per order, see the quote guide).

## 8. Admin console read (for the console team)

`GET /admin/packages/orders` (filters `status`, `payment_status`, `refund_required`, `patient_id`, `q` = start of an order code, `limit` 1 to 100 default 25, `offset`) and `GET /admin/packages/orders/{id}`. Needs an admin token with `bookings.read` (Operations, Finance, Support, Clinical Reviewer, Super Admin). The detail adds `pay_terms` (the platform cut, the weights, and each provider unit's computed monthly pay), `paystack_fee_kobo`, `payment_failure_reason`, `refund_required_reason` and the `idempotency_key`; it does **not** include the patient's conditions. Trimmed to the first item: **The detail also carries `staffing` and `slots` since the staffing slice** (capture 040; explained in the [staffing guide](fe-integration-guide-patient-care-package-staffing.md), section 5). **Patient privacy follows the admin booking endpoints:** `patient_name` is shortened ("Ada O.", `patient_masked: true`) unless the admin has `people.pii`, and `patient_address` is `null` (`address_visible: false`) unless they have `bookings.address`; the city and state are always shown. The captures below are from a Support admin, so they show the masked form; a Super Admin gets the full name and address (by test only, not captured).

<!-- capture: 038-admin-list.json response.body path=items first=1 -->
```json
[
  {
    "id": "2b456906-b306-4279-b8d4-c96e32303554",
    "order_code": "PKG-6JR97UTZ",
    "patient_id": "bb54caeb-016d-49e5-9190-841fd08a636e",
    "patient_name": "Placeholder A.",
    "patient_masked": true,
    "family": "carer",
    "tier": "basic",
    "term_months": 1,
    "total_kobo": 17000000,
    "status": "pending_payment",
    "payment_status": "pending",
    "paid_at": null,
    "refund_required": false,
    "created_at": "2026-12-01T15:25:20.714933"
  }
]
```

<!-- capture: 039-admin-list-refund-required.json response.body keys=total,limit,offset -->
```json
{
  "total": 7,
  "limit": 25,
  "offset": 0
}
```

An order whose charge arrived for the wrong amount (still `pending`, flagged `refund_required` with reason `payment_amount_mismatch`, and the Paystack figures in `payment_failure_reason`):

<!-- capture: 041-admin-detail-amount-mismatch.json response.body keys=status,payment_status,payment_failure_reason,paid_kobo,refund_required,refund_required_reason -->
```json
{
  "status": "pending_payment",
  "payment_status": "pending",
  "payment_failure_reason": "Amount mismatch: expected 17000000 kobo NGN, paystack reported 100 NGN",
  "paid_kobo": null,
  "refund_required": true,
  "refund_required_reason": "payment_amount_mismatch"
}
```

The pay terms of the Carers Basic order (provider pay is a share of the package price: pool = price x (1 - cut), split equally by default, floored; capture 040):

<!-- capture: 040-admin-detail.json response.body path=pay_terms -->
```json
{
  "monthly": {
    "units": [
      {
        "kind": "carer",
        "unit": "slot",
        "weight": "1.000",
        "ordinal": 1,
        "provider_pay_kobo": 6800000
      },
      {
        "kind": "carer",
        "unit": "slot",
        "weight": "1.000",
        "ordinal": 2,
        "provider_pay_kobo": 6800000
      }
    ],
    "pool_kobo": 13600000,
    "package_kobo": 17000000,
    "platform_kobo": 3400000
  },
  "weights": {
    "carer": "1.000",
    "nurse": "1.000",
    "doctor": "1.000",
    "nutritionist": "1.000",
    "physiotherapist": "1.000"
  },
  "cut_percent": 20,
  "addon_visits": []
}
```

<!-- capture: 042-error-admin-forbidden.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: bookings.read"
}
```

A patient (app) token on an admin route is a `401` (`Could not validate credentials`, capture 043), no token is `401` (`Not authenticated`, capture 044).

## 9. Verification

| Behaviour | Status |
|---|---|
| Create (201), replay with the same key (200, same order), reused key (409), `price_changed`, `choice_required`, unknown task, start date, extra field (list-shaped 422), caregiver token 403, no token 401 | verified live (captures 001 to 011), **Paystack was a local fake** |
| The created order's price equals the quote's; the amount sent to Paystack equals `total_kobo` | verified live (capture 001) and by tests (`test_care_package_orders.py`) |
| Reads: get, list, another patient's order is 404 | verified live (captures 012 to 014) |
| Pay-link (stored link, after Paystack refused, 409 paid / window expired / not payable, 503 unavailable and unreachable) | verified live against the fake (captures 015, 025, 027, 030, 034 to 037) |
| Webhook marks paid; replay changes nothing; wrong amount does not pay; paid after expiry is flagged | verified live with signed events sent by the capture script (captures 017 to 023, 031 to 033) |
| Verify (pending, settles a payment whose webhook never came, already paid) | verified live against the fake (captures 016, 024, 026) |
| Expiry sweep | verified live: the real sweep function run in the capture script (capture 028); the worker cron that calls it is verified by `test_worker.py` only |
| Admin read, 403 without `bookings.read`, 401 without a token | verified live (captures 038 to 044; in capture 040 the paid order shows `staffing: unstaffed` and two `open` slots because no caregiver exists in that stack; accepted slots are in the staffing guide's captures) |
| Wrong currency (capture 019 shows USD live); a refunded-flag surviving expiry, an unmatched payment hiding the link and refusing `payment-link` with `payment_under_review` | the USD webhook is live; the rest by tests (`test_care_package_payment.py`) |
| Double and simultaneous callbacks, the row lock, `payment_link_in_progress`, `payment_under_review`, amounts of every wrong kind, `choice_not_needed` / `invalid_choice`, `pay_terms_unavailable`, the `paid_after_expiry` outcome of verify | **not captured live**: verified by tests (`test_care_package_payment.py`, `test_care_package_orders.py`); the error messages for those are copied from the code |
| **A real Paystack payment** (test or live keys, the real checkout page, a real webhook signature from Paystack) | **not verified**: the fake stands in for Paystack; the real service code paths (initialize, verify, webhook parsing) are the ones the bookings already use |
| The in-app browser return page and deep link | not exercised here (the same `PAYMENT_CALLBACK_URL` page the bookings use) |
