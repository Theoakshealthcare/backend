# FE integration guide: care packages, renewal (patient app, caregiver app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-renewal` (slice 7, migration `0050_care_package_renewal`) of care packages; [design](plans/2026-11-30-care-packages.md) (sections 6 "Renewal", 7 step 5, 11), [SOP](sop/2026-12-01-care-package-renewal.md). Buying and paying is [the orders guide](fe-integration-guide-patient-care-package-orders.md); the team is [the staffing guide](fe-integration-guide-patient-care-package-staffing.md) |
| **Audience** | `apps/patient` ("Renew" on My package, the renewal notice), the caregiver app (a position that continues into the next term), the admin console (renewals in the orders list) |
| **Base URL** | every path starts with `/api/v1`; patient, caregiver and admin tokens as in the other guides |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-package-renewal/`](fe-captures/patient-care-package-renewal/), written by `scripts/capture_care_package_renewal.py` against the running API and Postgres. **Paystack was a local fake.** **The passing of time was SIMULATED**: the real renewal job and the real expiry sweep were run in the script with a clock set to the lead window and to the moment the old term ends, because the real dates are weeks away. **The e-mail was not delivered** (no mail provider is configured): its words are recorded from the function that composes them. `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed and say so. IDs, codes and dates change on every capture run; the personal data is placeholder |

## 1. What this is, in the app's terms

A package ends with its last day. **A week before that day the server makes the patient's renewal by itself**: a new order for the same package (same tier, term, add-ons, tasks, picks and address) **priced at today's catalogue**, with a payment link, and tells the patient (push, in-app notice, and an e-mail when their address is verified). **Nothing is ever charged without the patient paying that link.** If they do not pay, the renewal expires at the moment the old term ends and the package simply ends with its last month: there is nothing to cancel.

* **A renewal is an ordinary order** (`GET /packages/orders/{id}`, the payment link, `verify-payment`, the care team: everything in the other guides), with three extras: `renews_order_id`, `renewal_of` and a start date that is **the day after the old package ends** (no gap, no overlap, however early the patient pays).
* **The same carers are offered the next term first, if the care is at the same place.** When a renewal is paid, each carer or nurse position goes to the person who held it last term, if they are still approved, active and skilled and the renewal's address is the same (same city and state, within about 200 m: a carer is not committed to a new place unasked, so a renewal at another address is offered through the normal dispatch); they are told and nothing has to be accepted. Otherwise the position is offered through the normal dispatch. The patient reads this in `care_team` exactly as for any package.
* **The patient may change the tier or the term** by renewing through the normal checkout with `renews_order_id` (section 3). That replaces the renewal made automatically, if it is not paid yet.

## 2. Patient app: reading renewals

The running order carries its own renewal state. Before the window, `renewal` is null and `renewal_opens_on` says when it can first exist (seven days before `ends_on`):

<!-- capture: 003-order-before-the-window.json response.body keys=status,starts_on,ends_on,renews_order_id,renewal_of,renewal,renewal_opens_on -->
```json
{
  "status": "active",
  "starts_on": "2026-12-02",
  "ends_on": "2027-01-01",
  "renews_order_id": null,
  "renewal_of": null,
  "renewal": null,
  "renewal_opens_on": "2026-12-25"
}
```

After the job has run, `renewal` is the order's most recent renewal, **whatever its status** (`pending_payment`, `active`, `expired`, `cancelled`). `payment_url` is there only while it can still be paid. `payment_expires_at` is a UTC time: `23:00` is midnight in Lagos, the moment the old term ends.

<!-- capture: 006-order-with-its-renewal.json response.body keys=status,ends_on,renewal -->
```json
{
  "status": "active",
  "ends_on": "2027-01-01",
  "renewal": {
    "id": "ae26e646-1327-4a21-b4a4-c04b9a6e374c",
    "order_code": "PKG-223UCW62",
    "status": "pending_payment",
    "payment_status": "pending",
    "term_months": 1,
    "starts_on": "2027-01-02",
    "ends_on": "2027-02-01",
    "total_kobo": 18000000,
    "payment_expires_at": "2027-01-01T23:00:00",
    "payment_url": "https://checkout.paystack.com/ac_a59b3970ad26"
  }
}
```

The renewal itself is a full order. `renews_order_id` and `renewal_of` are set; **`renewal_of` is how the app shows a price change BEFORE the patient pays** (here the owner raised the monthly price by N10,000: `monthly_change_kobo` is 1000000, `price_changed` true; when nothing moved it is `0` and `false`). Compare the monthly totals, not the order totals, because the term can differ:

<!-- capture: 007-renewal-order.json response.body keys=id,order_code,status,payment_status,tier,term_months,starts_on,ends_on,price,renews_order_id,renewal_of,payment_url,payment_expires_at,care_team -->
```json
{
  "id": "ae26e646-1327-4a21-b4a4-c04b9a6e374c",
  "order_code": "PKG-223UCW62",
  "status": "pending_payment",
  "payment_status": "pending",
  "tier": "basic",
  "term_months": 1,
  "starts_on": "2027-01-02",
  "ends_on": "2027-02-01",
  "price": {
    "monthly_package_kobo": 18000000,
    "monthly_addons_kobo": 0,
    "subtotal_kobo": 18000000,
    "discount_kobo": 0,
    "total_kobo": 18000000
  },
  "renews_order_id": "de85c390-dde5-43ed-9880-28cab2231505",
  "renewal_of": {
    "order_id": "de85c390-dde5-43ed-9880-28cab2231505",
    "order_code": "PKG-T5TMA7AA",
    "previous_term_months": 1,
    "previous_monthly_total_kobo": 17000000,
    "monthly_total_kobo": 18000000,
    "monthly_change_kobo": 1000000,
    "price_changed": true,
    "previous_total_kobo": 17000000,
    "total_kobo": 18000000
  },
  "payment_url": "https://checkout.paystack.com/ac_a59b3970ad26",
  "payment_expires_at": "2027-01-01T23:00:00",
  "care_team": []
}
```

### What the patient is told

A push, an in-app notice and an e-mail, **once** (never again for the same renewal, and only after a payment link exists). The notice is in the feed (`GET /patient/notifications`) with `type` `package_renewal`; **its `data.target` is `package_order`: open the order whose id is `data.order_id`.** This is a new `target` value (the other notices use `booking_detail`): the app must handle it, and must not crash on an unknown one.

<!-- capture: 008-notifications.json response.body path=items.0 -->
```json
{
  "id": "e5305194-135e-4614-8ec3-f6ab88672a0f",
  "type": "package_renewal",
  "title": "Time to renew your care package",
  "body": "Your care package ends on 01 Jan. Renew now to keep your care going without a gap.",
  "data": {
    "target": "package_order",
    "order_id": "ae26e646-1327-4a21-b4a4-c04b9a6e374c"
  },
  "read_at": null,
  "created_at": "2026-12-25T09:00:00"
}
```

The push is lock-screen safe (no amount, no address). The e-mail carries the price, how it moved, and the link:

<!-- capture: 005-renewal-notice-words.json response.body -->
```json
{
  "push": {
    "title": "Time to renew your care package",
    "body": "Your care package ends on 01 Jan. Renew now to keep your care going without a gap.",
    "data": {
      "type": "package_renewal",
      "order_id": "ae26e646-1327-4a21-b4a4-c04b9a6e374c"
    }
  },
  "email": {
    "subject": "Oakly - Renew your care package",
    "heading": "Renew your care package",
    "paragraphs": [
      "Your care package PKG-T5TMA7AA ends on Fri 01 Jan 2027. Renew it to carry on from Sat 02 Jan 2027 with no gap, and your carers will be offered the next term first.",
      "1 month, Carers Basic: N180,000. The monthly price has gone up by N10,000 since you last paid.",
      "Nothing is charged unless you pay the link. If you do not, your package simply ends on its last day.",
      "Pay here: <the Paystack checkout link>"
    ],
    "facts": [
      [
        "Renewal",
        "PKG-223UCW62"
      ],
      [
        "Term",
        "1 month(s), from 02 Jan 2027 to 01 Feb 2027"
      ],
      [
        "Total",
        "N180,000"
      ],
      [
        "Previous total",
        "N170,000"
      ],
      [
        "Pay by",
        "01 Jan 2027"
      ]
    ],
    "sent_to_a_verified_address": true
  }
}
```

### UX consequences the app must surface

1. **Show the new price and the change before the patient pays** (`renewal_of`). A renewal can cost more or less than the order it continues.
2. **Say what happens if they do nothing**: the package ends on its last day (`ends_on`), nothing is charged.
3. **Say the new term starts the day after the old one ends** (`starts_on`), even if they pay today.
4. A renewal that expires unpaid is **never made again by the server**; `renewal.status` `expired` is the cue to offer "Renew" through the checkout (section 3), which is allowed until the last day.
5. A plan that is no longer sold means **no renewal is made**: the app sees `renewal: null` inside the window and should let the patient start a new order. (Today a person at Oakly is not alerted: follow-up in the SOP.)

### The renewal is paid

The same payment as any order (webhook or `verify-payment`). **Paid before the old term ends, it is `active` at once and starts when the old one ends.** Its first month is staffed on payment, and the carers who held the positions last term are pre-assigned:

<!-- capture: 011-renewal-paid.json response.body keys=status,payment_status,starts_on,ends_on,renews_order_id,care_team -->
```json
{
  "status": "active",
  "payment_status": "paid",
  "starts_on": "2027-01-02",
  "ends_on": "2027-02-01",
  "renews_order_id": "de85c390-dde5-43ed-9880-28cab2231505",
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer One",
      "booking_id": "195e4630-499a-44ce-a31e-d61a56eed649"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "ff82edd7-d6f3-4740-965d-7c0d33fc82d1"
    }
  ]
}
```

A payment that arrives after the renewal expired is recorded and flagged for support (`refund_required` true, `paid_after_expiry`); the order is **not** reinstated (backend tests; see the table at the end).

## 3. Patient app: renew with another tier or term

`POST /packages/orders` with the normal checkout body plus `renews_order_id`. The body sets tier, term, tasks and add-ons (send the old order's values to keep them). `starts_on` must be left out. Everything else is the order creation of the orders guide (idempotency key, `expected_total_kobo`, `payment_url`).

<!-- capture: 018-checkout-renewal.json request.body -->
```json
{
  "idempotency_key": "8b29f6e3ae32401ba8fc2747c9a038d2",
  "task_codes": [
    "laundry"
  ],
  "condition_codes": [],
  "term_months": 3,
  "tier": "gold",
  "addon_codes": [],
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
  "patient_latitude": 6.4474,
  "patient_longitude": 3.4723,
  "patient_city": "Lagos",
  "patient_state": "Lagos",
  "booking_for": "Myself",
  "renews_order_id": "e02819f3-2d5a-494d-9aa7-bbc85e2fe991"
}
```

The answer is `201` with the renewal order (trimmed):

<!-- capture: 018-checkout-renewal.json response.body keys=id,order_code,status,tier,term_months,starts_on,ends_on,price,renews_order_id,renewal_of,payment_url,payment_expires_at -->
```json
{
  "id": "4faaf925-60e9-4fbd-a5be-8cb48164833a",
  "order_code": "PKG-RW57T5RU",
  "status": "pending_payment",
  "tier": "gold",
  "term_months": 3,
  "starts_on": "2026-12-05",
  "ends_on": "2027-03-04",
  "price": {
    "monthly_package_kobo": 22000000,
    "monthly_addons_kobo": 0,
    "subtotal_kobo": 66000000,
    "discount_kobo": 500000,
    "total_kobo": 65500000
  },
  "renews_order_id": "e02819f3-2d5a-494d-9aa7-bbc85e2fe991",
  "renewal_of": {
    "order_id": "e02819f3-2d5a-494d-9aa7-bbc85e2fe991",
    "order_code": "PKG-DMLBIATB",
    "previous_term_months": 1,
    "previous_monthly_total_kobo": 17000000,
    "monthly_total_kobo": 22000000,
    "monthly_change_kobo": 5000000,
    "price_changed": true,
    "previous_total_kobo": 17000000,
    "total_kobo": 65500000
  },
  "payment_url": "https://checkout.paystack.com/ac_cc59e8826c9a",
  "payment_expires_at": "2026-12-04T23:00:00"
}
```

The same key and body again is `200` with the same order, never a second:

<!-- capture: 019-checkout-renewal-replay.json response.body keys=id,order_code,status,renews_order_id -->
```json
{
  "id": "4faaf925-60e9-4fbd-a5be-8cb48164833a",
  "order_code": "PKG-RW57T5RU",
  "status": "pending_payment",
  "renews_order_id": "e02819f3-2d5a-494d-9aa7-bbc85e2fe991"
}
```

**Rules and their errors** (every error is `detail: {code, message, ...}`):

| Situation | Status | `detail` |
|---|---|---|
| The renewal window is not open yet | `409` | `renewal_not_open`, with `opens_on` |
| The order is not paid and running (or its last day has passed) | `409` | `order_not_renewable` |
| Someone else's order | `404` | `order_not_found` |
| `starts_on` sent and it is not the day after the old term | `422` | `invalid_start_date`, with `starts_on` (the right day) |
| The renewal is already paid | `409` | `already_renewed`, with `renewal_order_id` |
| A plan or add-on that is no longer sold | `422` | the quote's codes (`tier_unavailable`, `package_unavailable`, ...) |
| Replacing an unpaid renewal while Paystack cannot be asked whether it was paid | `503` | `payment_check_unavailable`: nothing changed, retry |
| An idempotency key that starts with `renewal-` | `422` | `invalid_idempotency_key` (use a random id) |

<!-- capture: 017-checkout-renewal-too-early.json response.body -->
```json
{
  "detail": {
    "code": "renewal_not_open",
    "message": "You can renew from 25 Dec 2026.",
    "opens_on": "2026-12-25"
  }
}
```

<!-- capture: 015-checkout-renewal-wrong-start.json response.body -->
```json
{
  "detail": {
    "code": "invalid_start_date",
    "message": "A renewal starts the day after your current package ends.",
    "starts_on": "2026-12-05"
  }
}
```

<!-- capture: 016-checkout-renewal-other-patient.json response.body -->
```json
{
  "detail": {
    "code": "order_not_found",
    "message": "We could not find that order."
  }
}
```

<!-- capture: 020-checkout-renewal-already-renewed.json response.body -->
```json
{
  "detail": {
    "code": "already_renewed",
    "message": "This package has already been renewed.",
    "renewal_order_id": "4faaf925-60e9-4fbd-a5be-8cb48164833a"
  }
}
```

**A renewal that is not paid yet is replaced** by this call: the earlier one (the one made by the job) becomes `expired`, and a payment made on its old link afterwards is recorded and flagged for support, not applied. So the app must always use the `payment_url` of the **newest** renewal, never a stored one.

## 4. When nobody pays

At the moment the old term ends the ordinary expiry sweep expires the unpaid renewal. Nothing was charged; the old order is untouched:

<!-- capture: 013-expiry-sweep.json response.body -->
```json
{
  "renewal_status_after": "expired",
  "paid_kobo": null,
  "old_order_status": "active"
}
```

<!-- capture: 014-order-with-its-expired-renewal.json response.body keys=status,ends_on,renewal -->
```json
{
  "status": "active",
  "ends_on": "2027-01-01",
  "renewal": {
    "id": "a71746bf-ceac-4970-afbc-a170bcab280e",
    "order_code": "PKG-WJXG3G9O",
    "status": "expired",
    "payment_status": "pending",
    "term_months": 1,
    "starts_on": "2027-01-02",
    "ends_on": "2027-02-01",
    "total_kobo": 18000000,
    "payment_expires_at": "2027-01-01T23:00:00",
    "payment_url": null
  }
}
```

## 5. Caregiver app

A carer who continues gets one notice and a booking that is already theirs. It is **not a new request**: `response` is `continued`, there is nothing to accept, and they can still leave through the usual cancel. The booking's `package.term_label` and `slot_label` read as for any package child.

<!-- capture: 012-carer-notifications.json response.body path=0 keys=title,message,notification_type,response -->
```json
{
  "title": "Your care package continues",
  "message": "Care package PKG-223UCW62: you continue as carer for month 1 of 1, visits from Mon 04 Jan. You can still leave through the usual cancel.",
  "notification_type": "new_booking",
  "response": "continued"
}
```

## 6. Admin console

The orders list (`GET /admin/packages/orders`, permission `bookings.read`) gains `renews_order_id` and `ends_on` on every row, and two filters: `is_renewal=true|false` and `ends_within_days=N` (running orders whose last day is within N days: the "ending in 7 days" list).

<!-- capture: 009-admin-renewals.json response.body path=items first=1 -->
```json
[
  {
    "id": "a71746bf-ceac-4970-afbc-a170bcab280e",
    "order_code": "PKG-WJXG3G9O",
    "patient_id": "5dbfd5b8-e8d3-4982-a9e8-2de11445289f",
    "patient_name": "Placeholder P.",
    "patient_masked": true,
    "family": "carer",
    "tier": "basic",
    "term_months": 1,
    "total_kobo": 18000000,
    "status": "pending_payment",
    "payment_status": "pending",
    "paid_at": null,
    "refund_required": false,
    "created_at": "2026-12-01T22:34:34.378270",
    "ends_on": "2027-02-01",
    "renews_order_id": "760c8469-628c-44a6-8a68-e9b74c832b46"
  }
]
```

## 7. State and polling

| State | App behaviour |
|---|---|
| order `active`, `renewal: null`, today before `renewal_opens_on` | nothing to show |
| `renewal.status: pending_payment`, `payment_url` set | show "Renew", the new price and the change, the last day to pay (`payment_expires_at`) |
| `renewal.status: pending_payment`, `payment_url: null` | the link is not ready (Paystack was down): the job retries every 30 minutes; the app may call `POST /packages/orders/{renewal id}/payment-link` |
| `renewal.status: active` | "Renewed": show the new term and `care_team` of the renewal order |
| `renewal.status: expired` | offer to renew through the checkout (section 3) until `ends_on` |

No polling is needed beyond the order read the screen already makes; the push and the feed tell the patient when the renewal appears.

## 8. Verification table

| Behaviour | Status |
|---|---|
| The job makes the renewal in the window, not before, and a second run makes nothing | verified live (004: simulated clock, real job) |
| Same package, re-priced at the new catalogue price, `renewal_of` shows the change | verified live (007; the price was raised through the real admin endpoint) |
| Payment link on the renewal; `renewal.payment_url` on the old order | verified live (006, 007) |
| In-app notice (`package_renewal`, `target` `package_order`) | verified live (008) |
| Push (Expo) and the e-mail actually delivered | **NOT verified**: no device and no mail provider here. The push payload and the e-mail words are from the composing function (005) and the tests |
| Expiry at the old term's end, nothing charged, never recreated | verified live (013, 014: simulated clock, real sweep); never recreated: backend tests |
| Paid renewal: active, starts the day after the old term, same carers pre-assigned | verified live (010, 011, 012) |
| Checkout renewal: 201, replay 200, `renewal_not_open`, `invalid_start_date`, 404, `already_renewed` | verified live (015 to 020) |
| `order_not_renewable`, a quote error on a withdrawn plan, a payment after expiry, `payment_check_unavailable`, `invalid_idempotency_key`, a renewal at another address not pre-assigned | backend tests only, not captured |
| An unpaid automatic renewal replaced by the patient's own | backend tests only, not captured |
| Three workers running the job at once make one renewal and one notice | backend test only |
| A real Paystack payment, a real worker run, any app or console screen | **NOT verified** |
