# FE integration guide: the "Live-in" length (patient booking)

| | |
|---|---|
| **Backend work package** | branch `feature/live-in-duration`, no migration; [SOP](sop/2026-11-29-live-in-duration.md) |
| **Audience** | `apps/patient` (booking step 1, Duration); `apps/caregiver` / `apps/admin` need nothing |
| **Source of truth** | Every body below is **rendered from a capture** in [`docs/fe-captures/live-in/`](fe-captures/live-in/) written by `app/tests/test_capture_live_in.py` against the real app and a real Postgres. Re-render: `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-patient-live-in.md docs/fe-captures/live-in` (`--check` fails when stale; CI runs it). The nurse's catalogue maximum was lowered to 480 minutes for the run, to show live-in accepted above it. Data is placeholder. |

## 1. What it is
A "Live-in" choice at the end of Duration: a 24-hour stay. It is **one more allowed length**, `live_in_minutes` (placeholder: 1440, set by the server, may change), priced exactly like any other length (hourly rate x 24, plus the platform fee). The app must not hard-code 1440.

## 2. `GET /api/v1/booking/services` (capture `01`, 200)
<!-- capture: 01-services-with-live-in.json response.body -->
```json
{
  "services": [
    {
      "service_type": "nurse",
      "display_name": "Nurse visit",
      "mode": "home",
      "min_minutes": 60,
      "step_minutes": 30,
      "max_minutes": 480,
      "live_in_minutes": 1440
    }
  ]
}
```

- **Nesting:** `live_in_minutes` is on **each service**, not at the top level. It is an integer, or `null` (switched off: show no Live-in option).
- It can be **above `max_minutes`** (here 1440 > 480): it is valid anyway. It can also equal a length already in the min/step/max list: show it **once**, as "Live-in".

## 3. Price and create
`POST /booking/preview` with `duration_minutes: 1440` (capture `02`, 200; base 10,000 per hour in the capture):

<!-- capture: 02-preview-live-in-1440.json response.body keys=duration_minutes,duration_hours,base_fee_per_hour,service_multiplier,service_fee,platform_fee,total_amount -->
```json
{
  "duration_minutes": 1440,
  "duration_hours": 24,
  "base_fee_per_hour": 10000.0,
  "service_multiplier": 1.0,
  "service_fee": 240000.0,
  "platform_fee": 24000.0,
  "total_amount": 264000.0
}
```

`POST /booking/create` with the same length (capture `05`, 200) stores it, ends the visit 24 hours after the start and charges the previewed total:

<!-- capture: 05-create-live-in-1440.json response.body keys=service_type,assistance_type,condition,duration_minutes,duration_hours,scheduled_date,scheduled_end_date,service_fee,platform_fee,total_amount -->
```json
{
  "service_type": "nurse",
  "assistance_type": "Personal care, Medication assistance",
  "condition": "Diabetes, Hypertension",
  "duration_minutes": 1440,
  "duration_hours": 24,
  "scheduled_date": "2030-01-01T10:00:00",
  "scheduled_end_date": "2030-01-02T10:00:00",
  "service_fee": 240000.0,
  "platform_fee": 24000.0,
  "total_amount": 264000.0
}
```

## 4. Errors
`POST /booking/preview` with `1380` (capture `04`, 422): `allowed_minutes` is the ordinary list **plus `1440` at the end**. When live-in is off, a 1440 request gets the same 422 without the extra value (tested, not captured).

<!-- capture: 04-preview-1380-refused.json response.body -->
```json
{
  "detail": {
    "code": "invalid_duration",
    "message": "Choose a length between 60 and 480 minutes, in steps of 30 minutes.",
    "min_minutes": 60,
    "step_minutes": 30,
    "max_minutes": 480,
    "allowed_minutes": [
      60,
      90,
      120,
      150,
      180,
      210,
      240,
      270,
      300,
      330,
      360,
      390,
      420,
      450,
      480,
      1440
    ]
  }
}
```

## 5. UX the app must surface
- Show Live-in last in Duration, with its length ("Live-in (24 hours)"); the summary Total is the server's `total_amount` for that length: it is large, so it is shown as-is, never computed.
- Surge, discount and peak-hours notes apply as for any length.

## 6. Verification table
| Behaviour | Verified |
|---|---|
| `live_in_minutes` on each service, above `max_minutes` | live (capture 01) |
| Preview and create at 1440 above the maximum, price and end time | live (captures 02, 05) |
| 1380 refused, `allowed_minutes` ends with 1440 | live (capture 04) |
| Switched off (`LIVE_IN_MINUTES=0`): `null` and 422 | test only (`test_live_in_duration.py`), not captured |
| Staging / a real Paystack checkout for a live-in booking | **not run** |
