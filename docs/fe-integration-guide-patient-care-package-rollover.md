# FE integration guide: care packages, monthly rollover and provider pay (patient app, caregiver app, admin console)

| | |
|---|---|
| **Backend work package** | branch `feature/care-package-rollover` (slice 6, no migration, stacked on slice 5) of care packages; [design](plans/2026-11-30-care-packages.md) (sections 7 step 5, 8, 11, 14), [SOP](sop/2026-12-01-care-package-rollover.md). Month 1 and its slots are [the staffing guide](fe-integration-guide-patient-care-package-staffing.md); visits are [the visits guide](fe-integration-guide-patient-care-package-visits.md) |
| **Audience** | `apps/patient` ("Your care team" on a multi-month package), the caregiver app (a position that continues), the admin console (the slots of later months) |
| **Base URL** | every path starts with `/api/v1`; patient, caregiver and admin tokens as in the other guides |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-care-package-rollover/`](fe-captures/patient-care-package-rollover/), written by `scripts/capture_care_package_rollover.py` against the running API and Postgres. **Paystack was a local fake.** **The passing of time was SIMULATED**: the real rollover job was run in the script with the clock set to the lead window of month 2 (seven days before it starts), because the real window is weeks away. `render_fe_guide --check` in CI fails if this file drifts from the captures. Long bodies are trimmed and say so. IDs, codes and dates change on every capture run; the personal data is placeholder |

## 1. What this is, in the app's terms

A package can run for up to 12 months. Month 1 is staffed when the order is paid. **About seven days before each later month starts, the server staffs it by itself** (nothing is sent by any app): for each carer or nurse position it creates that month's slot and booking. If the caregiver who held that **same position** last month is still approved, active and holds the skill, they **continue**: the new month's booking is created already accepted, with a fresh visit code, and nobody has to accept anything. Otherwise (the position was never filled, or the caregiver left, was suspended or lost the skill) the position is offered through the ordinary dispatch, exactly like month 1, and may be `open`, `unfilled` or `replacing` like any slot.

The patient app only **reads**, through the fields it already has: `care_team` on the order gains entries for the later months, and `staffing` keeps describing the **current month** (the first month that is not finished).

## 2. Patient app

Before the rollover, a three-month order that is fully staffed has two entries (month 1):

<!-- capture: 005-order-before-rollover.json response.body keys=staffing,care_team -->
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
      "booking_id": "5d2759bb-61d5-4b20-872f-c8d2a27091a8"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "31d40acf-97fe-4320-83fc-7757b4984c1a"
    }
  ]
}
```

After it, month 2's entries are there. A continuing caregiver shows `filled` with the same `caregiver_name` as month 1:

<!-- capture: 007-order-after-rollover.json response.body keys=staffing,care_team -->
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
      "booking_id": "5d2759bb-61d5-4b20-872f-c8d2a27091a8"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "31d40acf-97fe-4320-83fc-7757b4984c1a"
    },
    {
      "month_index": 2,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer One",
      "booking_id": "23378877-372f-4871-9392-3fa9627b4939"
    },
    {
      "month_index": 2,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Two",
      "booking_id": "f21ebc45-269a-4583-b285-4024d3134539"
    }
  ]
}
```

A position nobody held last month (or whose holder is no longer eligible) is `open`, and carer 1 below continues with the same person:

<!-- capture: 008-order-after-rollover-partly-filled.json response.body keys=staffing,care_team -->
```json
{
  "staffing": "partial",
  "care_team": [
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Three",
      "booking_id": "7822669f-77ab-41c9-9f0e-cd59c28c27c7"
    },
    {
      "month_index": 1,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "97aac112-ae4d-43ce-86dc-0f5aba4e209e"
    },
    {
      "month_index": 2,
      "provider_kind": "carer",
      "ordinal": 1,
      "status": "filled",
      "caregiver_name": "Placeholder Carer Three",
      "booking_id": "5dabd2e0-ba76-41d9-ad0c-939b93a001c5"
    },
    {
      "month_index": 2,
      "provider_kind": "carer",
      "ordinal": 2,
      "status": "open",
      "caregiver_name": null,
      "booking_id": "93e8b125-cf51-47a7-91ef-cd32c51e090d"
    }
  ]
}
```

**Rules for the patient app (explicit instructions):**

1. **Group `care_team` by `month_index`** and show the current month first; the list now has `provider count x months created so far` entries.
2. **`staffing` is about the current month only.** A `filled` month 2 does not change it while month 1 is current.
3. **A month appears about seven days before it starts, not at payment.** Do not show months that have no entries as "pending carers"; show "Next month's care team will appear a week before it starts" if you want a placeholder.
4. **A continuing caregiver has a new `booking_id` every month** (a new booking, a new visit code, a new chat thread). Read the booking through the entry of the month the patient is looking at.
5. `open` / `unfilled` / `replacing` mean the same as in the staffing guide: "Finding your carer", never a failure.

## 3. Caregiver app

A caregiver who **continues** gets one notice (they do not have to accept; there is no request): `title` is `Your care package continues`, `response` is `continued` (a non-null response keeps it out of the new-requests list), and a push. They can still leave through the usual cancel, which reopens the month for a replacement and never refunds anything. In the capture below the list is newest first and also holds ordinary offers (`New care package slot`, `response` null) from other orders; the continuing notice is the second item here:

<!-- capture: 009-carer-notifications.json response.body path=1 keys=title,message,notification_type,response -->
```json
{
  "title": "Your care package continues",
  "message": "Care package PKG-C0F27ELU: you continue as carer for month 2 of 3, visits from Mon 04 Jan. You can still leave through the usual cancel.",
  "notification_type": "new_booking",
  "response": "continued"
}
```

Positions that are not continued are offered like month 1 (`New care package slot`, `response` null: accept or decline as usual).

**Pay.** Each month's booking pays the position's share of the package price (the same figure every month, snapshotted when the order was sold). It is credited by the **existing** earnings machinery when the month's booking closes (the caregiver's `earning`, held for the usual hold window). Nothing is paid per day. If attendance was short (fewer than half the scheduled days worked) the credit is **held for Finance**. If a replacement closed the month the whole share is credited to them, also **held for Finance** (default: no pro-ration; Finance releases it). The one-visit "short visit" rule does not apply to a month of days.

## 4. Admin console

`GET /admin/packages/orders/{id}` lists every slot of every month (`slots`, those needing a caregiver first; `staffing` is the current month). Month 2 below: the same people as month 1.

<!-- capture: 010-admin-order-detail.json response.body path=slots -->
```json
[
  {
    "id": "f2de2d01-0c33-433e-b6b8-3868d397fd50",
    "month_index": 1,
    "provider_kind": "carer",
    "ordinal": 1,
    "status": "filled",
    "provider_pay_kobo": 6800000,
    "visit_minutes": 240,
    "visit_days": 22,
    "filled_at": "2026-12-01T18:35:00.174189",
    "booking_id": "5d2759bb-61d5-4b20-872f-c8d2a27091a8",
    "booking_code": "AYTMYHR6",
    "dispatch_state": "matched",
    "caregiver_id": "651cf875-5266-4f03-a190-aa309d57200e",
    "caregiver_name": "Placeholder O."
  },
  {
    "id": "ffe0e915-6845-4669-bded-5a5d470d7481",
    "month_index": 1,
    "provider_kind": "carer",
    "ordinal": 2,
    "status": "filled",
    "provider_pay_kobo": 6800000,
    "visit_minutes": 240,
    "visit_days": 22,
    "filled_at": "2026-12-01T18:35:00.317445",
    "booking_id": "31d40acf-97fe-4320-83fc-7757b4984c1a",
    "booking_code": "M5GKO0EG",
    "dispatch_state": "matched",
    "caregiver_id": "b6488bdc-2111-4c24-9bc9-393cc49a2ac4",
    "caregiver_name": "Placeholder T."
  },
  {
    "id": "d64f881f-d706-4186-ac32-04680552a844",
    "month_index": 2,
    "provider_kind": "carer",
    "ordinal": 1,
    "status": "filled",
    "provider_pay_kobo": 6800000,
    "visit_minutes": 240,
    "visit_days": 20,
    "filled_at": "2026-12-01T18:35:01.378825",
    "booking_id": "23378877-372f-4871-9392-3fa9627b4939",
    "booking_code": "GLGQ09SD",
    "dispatch_state": "matched",
    "caregiver_id": "651cf875-5266-4f03-a190-aa309d57200e",
    "caregiver_name": "Placeholder O."
  },
  {
    "id": "c809df75-109f-46fe-aa34-bb46ce2d84eb",
    "month_index": 2,
    "provider_kind": "carer",
    "ordinal": 2,
    "status": "filled",
    "provider_pay_kobo": 6800000,
    "visit_minutes": 240,
    "visit_days": 20,
    "filled_at": "2026-12-01T18:35:01.400792",
    "booking_id": "f21ebc45-269a-4583-b285-4024d3134539",
    "booking_code": "J2RTQ3QS",
    "dispatch_state": "matched",
    "caregiver_id": "b6488bdc-2111-4c24-9bc9-393cc49a2ac4",
    "caregiver_name": "Placeholder T."
  }
]
```

A month whose position nobody can fill appears in `GET /admin/packages/staffing-queue` like any slot; assign with the existing `POST /admin/bookings/{booking_id}/assign`.

## 5. The job (for support, not the apps)

The worker runs `rollover_package_orders_job` twice an hour. For each active, paid order of more than one month it creates the months that are due (inside the seven-day lead window and not yet over), in order. A month already over is never created. Running it again creates nothing; two workers at once create one set. Setting: `CARE_PACKAGE_ROLLOVER_LEAD_DAYS` (7).

<!-- capture: 006-rollover-job.json observed -->
```json
{
  "request": {
    "method": "IN-PROCESS",
    "path": "app.services.care_package_rollover.rollover_due_orders",
    "auth": null,
    "body": null
  },
  "response": {
    "status_code": null,
    "headers": {},
    "body": {
      "orders_rolled_a_day_before_the_window": 0,
      "orders_rolled_in_the_window": 2,
      "orders_rolled_on_a_second_run": 0
    }
  }
}
```

## 6. Verification table

| Behaviour | Verified |
|---|---|
| Month 2 created in the lead window, not before; second run creates nothing | verified live with a **simulated clock** (006) and by tests |
| Previous holder of the same position continues (same name in month 2) | verified live (007, 008, 010) and by tests (suspended, lost skill, closed account each fall back to dispatch) |
| A position nobody held is offered normally | verified live (008) |
| The continuing notice | verified live (009); the push only by tests (no push transport here) |
| Months created in order, a finished month never created, cron race | by tests only (two workers at once, a failure in one order) |
| Month-end term cap (no overlap of two months' visits) | by tests only |
| Crediting exactly the position's share once; short attendance held; replacement credited whole and held; no short-visit hold | by tests only (the ledger was not read in the capture) |
| A real Paystack payment, a real worker run, a push to a device, staging | **not verified** |
