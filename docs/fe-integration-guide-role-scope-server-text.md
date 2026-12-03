# FE integration guide: console role scope and server text (2026-12-03)

| | |
|---|---|
| **Backend work package** | branch `fix/console-role-scope-and-server-text`; migration `0054_pricing_read_permission` (data only) |
| **Audience** | `apps/admin` (Package catalogue and Provider pay weights pages, nav; the refund queue's note), `apps/caregiver` (the "Visit day moved" notice and push) |
| **Base URL** | `http://127.0.0.1:8072` for the local run; every path starts with `/api/v1` |
| **Source of truth** | Every status, field and error below was **copied from a real response** captured by `scripts/capture_role_scope_server_text.py` against the running API on a scratch database. Files: [`docs/fe-captures/role-scope-server-text/`](fe-captures/role-scope-server-text/). Two things are not API responses, labelled where they appear: the admin users are seeded (SQL, as in every capture script) and the push is what a **local fake Expo received** from the API. Paystack is a local fake. |

All data is placeholder ("Placeholder Client Adaeze", `example.com`). Timestamps are naive UTC with no `Z`.

## 1. ADM2-03: the package catalogue and pay weights need `pricing.read`

**What changed (owner decision 2026-12-03).** The package catalogue and the carer pay weights were readable by every role with
`bookings.read`. They now need the new **`pricing.read`**, held by **Super Admin, Operations and Finance**. Support, the Clinical
Reviewer and the Read-only Analyst are refused. **Support keeps the read-only Prices page**: its two reads stay on `bookings.read`.
`pricing.request` (Finance) is unchanged (ADM2-04: leave it).

| Endpoint | Permission | Super Admin, Operations, Finance | Support, Clinical Reviewer, Analyst |
|---|---|---|---|
| `GET /admin/packages/catalogue` | `pricing.read` | 200 | **403** |
| `POST /admin/packages/pay-weights/preview` | `pricing.read` | 200 | **403** |
| `GET /admin/service-catalog` (Prices) | `bookings.read` | 200 | 200 (Support), as before |
| `GET /booking-settings/` (Prices) | `bookings.read` | 200 | 200 (Support), as before |
| every catalogue and pay-weights `PUT` | `pricing.write` | Super Admin only | 403, as before |

**What the console does.** Show the **Package catalogue** and **Provider pay weights** nav items and pages only when
`GET /admin/me` `permissions` contains `pricing.read`; the Prices item stays on `bookings.read`. A role that opens the page by URL
gets the 403 below: show the console's "no access" state, not an error toast.

Support's `/admin/me` (`009`, no `pricing.read`) and Operations' (`010`, has it):

<!-- capture: 009-adm203-support-me.json response.body keys=roles,permissions -->
```json
{
  "roles": [
    "support"
  ],
  "permissions": [
    "bookings.cancel_request",
    "bookings.read",
    "caregivers.read",
    "dashboard.read",
    "people.read",
    "refunds.request",
    "support.inbox",
    "whatsapp.read"
  ]
}
```

<!-- capture: 010-adm203-operations-me.json response.body keys=roles,permissions -->
```json
{
  "roles": [
    "operations"
  ],
  "permissions": [
    "bookings.address",
    "bookings.assign",
    "bookings.cancel",
    "bookings.dispatch",
    "bookings.read",
    "caregivers.read",
    "caregivers.suspend",
    "dashboard.read",
    "people.pii",
    "people.read",
    "people.suspend",
    "pricing.read",
    "refunds.request",
    "settings.write",
    "support.inbox",
    "whatsapp.read"
  ]
}
```

Operations reads the catalogue (`001`, top-level keys only; Finance's `002` is the same):

<!-- capture: 001-adm203-operations-catalogue.json response.body keys=max_term_months,pay -->
```json
{
  "max_term_months": 12,
  "pay": {
    "version": "86173b81044b1e72",
    "weights": [
      {
        "kind": "carer",
        "label": "Carer",
        "weight": "1.000"
      },
      {
        "kind": "nurse",
        "label": "Nurse",
        "weight": "1.000"
      },
      {
        "kind": "nutritionist",
        "label": "Nutritionist / Dietitian",
        "weight": "1.000"
      },
      {
        "kind": "physiotherapist",
        "label": "Physiotherapist",
        "weight": "1.000"
      },
      {
        "kind": "doctor",
        "label": "Doctor",
        "weight": "1.000"
      }
    ],
    "cut_percent": 20,
    "plan_shares": [
      {
        "plan_id": "0b672bc6-69ee-42ca-bb87-8b121d140093",
        "display_name": "Carers Basic",
        "monthly_price_kobo": 17000000,
        "choice": null,
        "pool_kobo": 13600000,
        "platform_kobo": 3400000,
        "shares": [
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 6800000
          }
        ]
      },
      {
        "plan_id": "ecc31399-6bff-4e25-9c73-e3d838b3258d",
        "display_name": "Carers Gold",
        "monthly_price_kobo": 22000000,
        "choice": "Nutritionist / Dietitian",
        "pool_kobo": 17600000,
        "platform_kobo": 4400002,
        "shares": [
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 5866666
          },
          {
            "kind": "nutritionist",
            "label": "Nutritionist / Dietitian",
            "count": 1,
            "each_kobo": 5866666
          }
        ]
      },
      {
        "plan_id": "ecc31399-6bff-4e25-9c73-e3d838b3258d",
        "display_name": "Carers Gold",
        "monthly_price_kobo": 22000000,
        "choice": "Physiotherapist",
        "pool_kobo": 17600000,
        "platform_kobo": 4400002,
        "shares": [
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 5866666
          },
          {
            "kind": "physiotherapist",
            "label": "Physiotherapist",
            "count": 1,
            "each_kobo": 5866666
          }
        ]
      },
      {
        "plan_id": "1f7724d6-20f3-4a04-b1e9-6c97e6d67b2f",
        "display_name": "Carers Premium",
        "monthly_price_kobo": 27000000,
        "choice": null,
        "pool_kobo": 21600000,
        "platform_kobo": 5400000,
        "shares": [
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 5400000
          },
          {
            "kind": "nutritionist",
            "label": "Nutritionist / Dietitian",
            "count": 1,
            "each_kobo": 5400000
          },
          {
            "kind": "physiotherapist",
            "label": "Physiotherapist",
            "count": 1,
            "each_kobo": 5400000
          }
        ]
      },
      {
        "plan_id": "27b28e98-9d26-4516-b6d0-f9cb70994aeb",
        "display_name": "Nurses Basic",
        "monthly_price_kobo": 27000000,
        "choice": null,
        "pool_kobo": 21600000,
        "platform_kobo": 5400000,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 10800000
          }
        ]
      },
      {
        "plan_id": "0a61e8e6-b40f-4726-8551-2680b1e52653",
        "display_name": "Nurses Gold",
        "monthly_price_kobo": 29000000,
        "choice": "Nutritionist / Dietitian",
        "pool_kobo": 23200000,
        "platform_kobo": 5800001,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 7733333
          },
          {
            "kind": "nutritionist",
            "label": "Nutritionist / Dietitian",
            "count": 1,
            "each_kobo": 7733333
          }
        ]
      },
      {
        "plan_id": "0a61e8e6-b40f-4726-8551-2680b1e52653",
        "display_name": "Nurses Gold",
        "monthly_price_kobo": 29000000,
        "choice": "Physiotherapist",
        "pool_kobo": 23200000,
        "platform_kobo": 5800001,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 7733333
          },
          {
            "kind": "physiotherapist",
            "label": "Physiotherapist",
            "count": 1,
            "each_kobo": 7733333
          }
        ]
      },
      {
        "plan_id": "9f67d7fd-a682-4dce-b8c9-6b8d9a2576a6",
        "display_name": "Nurses Premium",
        "monthly_price_kobo": 37600000,
        "choice": null,
        "pool_kobo": 30080000,
        "platform_kobo": 7520000,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 7520000
          },
          {
            "kind": "nutritionist",
            "label": "Nutritionist / Dietitian",
            "count": 1,
            "each_kobo": 7520000
          },
          {
            "kind": "physiotherapist",
            "label": "Physiotherapist",
            "count": 1,
            "each_kobo": 7520000
          }
        ]
      },
      {
        "plan_id": "38c174c9-018c-4992-9dbd-508006465fa9",
        "display_name": "Combo Basic",
        "monthly_price_kobo": 39500000,
        "choice": null,
        "pool_kobo": 31600000,
        "platform_kobo": 7900000,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 7900000
          },
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 7900000
          }
        ]
      },
      {
        "plan_id": "4f3bbee5-bfe8-4a00-a1bf-503c33209be8",
        "display_name": "Combo Gold",
        "monthly_price_kobo": 43000000,
        "choice": null,
        "pool_kobo": 34400000,
        "platform_kobo": 8600000,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 6880000
          },
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 6880000
          },
          {
            "kind": "nutritionist",
            "label": "Nutritionist / Dietitian",
            "count": 1,
            "each_kobo": 6880000
          }
        ]
      },
      {
        "plan_id": "eb350379-96ea-470e-9916-3393994323d9",
        "display_name": "Combo Premium",
        "monthly_price_kobo": 48500000,
        "choice": null,
        "pool_kobo": 38800000,
        "platform_kobo": 9700000,
        "shares": [
          {
            "kind": "nurse",
            "label": "Nurse",
            "count": 2,
            "each_kobo": 4850000
          },
          {
            "kind": "carer",
            "label": "Carer",
            "count": 2,
            "each_kobo": 4850000
          },
          {
            "kind": "nutritionist",
            "label": "Nutritionist / Dietitian",
            "count": 2,
            "each_kobo": 4850000
          },
          {
            "kind": "physiotherapist",
            "label": "Physiotherapist",
            "count": 2,
            "each_kobo": 4850000
          }
        ]
      }
    ],
    "updated_at": "2026-12-03T17:31:29.108404",
    "updated_by_name": null
  }
}
```

Support, the Clinical Reviewer and the Analyst are refused (`003`-`005`, all three identical), and so is the preview (`006`):

<!-- capture: 003-adm203-support-catalogue-refused.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: pricing.read"
}
```

<!-- capture: 006-adm203-support-pay-weights-preview-refused.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: pricing.read"
}
```

Support still reads Prices (`007`, first item; `008` is an empty list on a fresh database):

<!-- capture: 007-adm203-support-prices-service-catalog.json response.body first=1 -->
```json
[
  {
    "service_type": "nurse",
    "enabled": true,
    "display_name": "Nurse visit",
    "mode": "home",
    "min_minutes": 60,
    "step_minutes": 30,
    "max_minutes": 1440,
    "sort_order": 10,
    "priced": false,
    "bookable": false,
    "updated_at": "2026-12-03T17:31:28.619385",
    "updated_by": null
  }
]
```

## 2. L-5: "Visit day moved" names the client and the new date

**What changed.** When the client moves one visit day of a series, the carer's in-app notice now names **the client**, the old and
new times (the series' own time zone) and the booking code. With two series she can tell which one moved. The **push** carries the
booking code and the new time, **never the client's name** (a lock screen is not private). `notification_type` (`booking_update`),
`response` (`"info"`), the title and the push `data` are unchanged.

The move (`011`, trimmed):

<!-- capture: 011-l5-patient-moves-visit-day-3.json response.body keys=booking_code,status,already_rescheduled,previous_starts_at,visit_day -->
```json
{
  "booking_code": "JMIEC9NK",
  "status": "accepted",
  "already_rescheduled": false,
  "previous_starts_at": "2026-12-10T08:00:00",
  "visit_day": {
    "id": "fe9b9119-dc10-485a-86af-566620bff740",
    "day_index": 3,
    "day_date": "2026-12-10",
    "starts_at": "2026-12-10T10:00:00",
    "ends_at": "2026-12-10T14:00:00",
    "status": "scheduled"
  }
}
```

The carer's notification (`012`, the notice):

<!-- capture: 012-l5-caregiver-notifications.json response.body path=0 keys=title,message,notification_type,response,booking_id -->
```json
{
  "title": "Visit day moved",
  "message": "Placeholder Client Adaeze's visit day of Thu 10 Dec, 09:00 was moved to Thu 10 Dec, 11:00 (booking JMIEC9NK). The rest of the series is unchanged.",
  "notification_type": "booking_update",
  "response": "info",
  "booking_id": "1b6316d9-1c84-417d-9ca9-6188a7080ac4"
}
```

The push the API sent (`013`, **what the local fake Expo received**, the device token left out):

<!-- capture: 013-l5-push-received-by-fake-expo.json response.body -->
```json
[
  {
    "title": "Visit day moved",
    "body": "A visit day of booking JMIEC9NK was moved to Thu 10 Dec, 11:00.",
    "data": {
      "type": "booking_visit_day_rescheduled",
      "booking_id": "1b6316d9-1c84-417d-9ca9-6188a7080ac4"
    }
  }
]
```

## 3. ADM2-08: refund notes in naira

**What changed.** The note a care package refund is opened with (what Finance reads in the refund queue) was in raw kobo. It is
now in naira (`₦170,000`, `₦505,000`). Same for the three notes: booker or admin cancel, "no carer ever filled any place", and one
unfilled place cancelled. Only the text changed: every amount field is still in kobo (`*_kobo`).

The client cancels a 3-month package (`014`), and Finance reads the refund (`016`, trimmed):

<!-- capture: 016-adm208-finance-refund-detail.json response.body keys=status,reason_code,suggested_amount_kobo,note -->
```json
{
  "status": "pending_approval",
  "reason_code": "cancelled_by_booker",
  "note": "Package PKG-PE7T6OBP cancelled; 0 of 3 months used. Unused 3 x ₦170,000 = ₦510,000, discount clawed back ₦0, suggested ₦505,000 (capped by what is left to refund)."
}
```

## 4. L-2: the payslip PDF prints each visit code once

Each earning row of `GET /caregiver/wallet/payslip?format=pdf` printed the booking code twice ("Visit ABC123" and "ABC123" beside
it): an earning's reference is its booking code. The second column is now empty for those rows. **Not captured here**: the body is
a PDF, not JSON. Verified by `app/tests/test_caregiver_earnings.py::test_the_pdf_payslip_lists_every_earning_by_status_with_payouts`
(the layer that builds the rows).

## 5. Verification table

| Behaviour | Verified live | Capture |
|---|---|---|
| Ops and Finance read the catalogue; `/admin/me` lists `pricing.read` for Ops, not Support | yes | 001, 002, 009, 010 |
| Support, Clinical Reviewer, Analyst refused on the catalogue; Support refused on the preview | yes | 003-006 |
| Support still reads Prices | yes | 007, 008 |
| Verification refused (never held the read) | no (pytest `test_catalogue_and_pay_weights_are_hidden_from_support_clinical_and_analyst`) | n/a |
| Migration `0054`: upgrade, downgrade, upgrade on a scratch database | yes (alembic round trip; rows for exactly the three roles) | n/a |
| Notice names the client, both times, the code | yes | 012 |
| Push has the code and new time, no name | yes (local fake Expo; a real device not seen) | 013 |
| Refund note in naira (booker cancel) | yes | 015, 016 |
| Refund notes in naira ("no carer" whole order, one unfilled place) | no (pytest `test_care_package_unfilled.py`, two tests) | n/a |
| Payslip PDF code printed once | no (not JSON; pytest) | n/a |
| Console hides the two pages for the three roles | **no**: console PR, simulator/browser check there | n/a |
