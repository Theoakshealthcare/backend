# FE integration guide: admin sim-pass leftovers (2026-12-03)

| | |
|---|---|
| **Backend work package** | branch `fix/admin-sim-pass-leftovers` (no migration) |
| **Audience** | `apps/admin` (booking timeline, application history, assign candidates, raise a refund, catalogue messages) |
| **Base URL** | `http://127.0.0.1:8763` for the local run; every path starts with `/api/v1` |
| **Source of truth** | Every status and body below was **copied from a real response** captured by `scripts/capture_admin_sim_pass_leftovers.py` against the running API (files: [`docs/fe-captures/admin-sim-pass-leftovers/`](fe-captures/admin-sim-pass-leftovers/)), and re-rendered with `scripts/render_fe_guide.py`. The seed is labelled **ORM** where it is not an API call: the admin rows (as in every capture script), the patient, caregivers and paid bookings (the test factories, standing in for sign-up and payment, which other guides cover), the caregivers' fresh locations (standing in for the app's pings) and one `no_caregiver_found` notice (standing in for the dispatcher's escalation window). The catalogue message (ADM-15) is in the catalogue guide, re-captured in the same run. |

All data is placeholder ("Placeholder Admin", "Test Caregiver", `example.com`). Timestamps are **naive UTC with no `Z`**: append `Z` before parsing.

Nothing here removes or renames a field. Every change is additive (`code`, `action_label`, `admin_name`, `skill_match`,
`booking_code` on the raise body) or a change of **text** in fields that were already text (`timeline[].title`, a catalogue
`message`). Verify table at the end.

## 1. ADM-13: the booking timeline is in words

`GET /admin/bookings/{booking_id}` → `timeline[]`. **`title` is now the human label**; it used to carry raw keys
("Event queued: no_caregiver_found", "booking.assign", "Offer booking_cancelled"). A new field **`code`** carries the raw key
for the entries that have one:

| `kind` | `title` (example) | `code` |
|---|---|---|
| `admin_action` | "Offered to a caregiver", "Cancelled the booking" | the audit action, e.g. `booking.assign`, `booking.cancel` |
| `notification_queued` / `notification_delivered` | "Notice queued: No caregiver found" / "Notice sent: Payment received" | the event, e.g. `no_caregiver_found` |
| `offer_response` | "Offer declined", "Offer withdrawn: booking cancelled" | the response, e.g. `declined`, `booking_cancelled` |
| `booking_created`, `dispatch_started`, `wave_sent`, `visit_started`, `visit_completed` | unchanged | **`null`** (present, never absent) |

**FE rule:** show `title` as it comes. Use `code` only to filter or to map to your own wording. A key the backend has no label
for yet still arrives as words ("Some new event"), never as a dotted key.

Captured (`004-adm13-booking-detail.json`, `timeline` only):

<!-- capture: 004-adm13-booking-detail.json response.body path=timeline -->
```json
[
  {
    "at": "2026-12-03T10:33:05.349384",
    "kind": "booking_created",
    "title": "Booking created via app",
    "actor": "system",
    "detail": null,
    "code": null
  },
  {
    "at": "2026-12-03T10:33:06.463640",
    "kind": "admin_action",
    "title": "Offered to a caregiver",
    "actor": "admin: Placeholder Admin",
    "detail": "Placeholder: closest nurse",
    "code": "booking.assign"
  },
  {
    "at": "2026-12-03T10:33:06.472658",
    "kind": "notification_queued",
    "title": "Notice queued: No caregiver found",
    "actor": "system",
    "detail": null,
    "code": "no_caregiver_found"
  },
  {
    "at": "2026-12-03T10:33:06.500430",
    "kind": "notification_queued",
    "title": "Notice queued: Cancelled by Oakly",
    "actor": "system",
    "detail": null,
    "code": "booking_cancelled_by_admin"
  },
  {
    "at": "2026-12-03T10:33:06.504694",
    "kind": "offer_response",
    "title": "Offer withdrawn: booking cancelled",
    "actor": "caregiver: Test C.",
    "detail": null,
    "code": "booking_cancelled"
  },
  {
    "at": "2026-12-03T10:33:06.507771",
    "kind": "admin_action",
    "title": "Cancelled the booking",
    "actor": "admin: Placeholder Admin",
    "detail": "Placeholder: booked twice",
    "code": "booking.cancel"
  }
]
```

## 2. ADM-14: the application history names the admin

`GET /admin/caregivers/{caregiver_id}` → `audit_history[]` gains two fields:

| Field | Type | Meaning |
|---|---|---|
| `action_label` | string, always present | What the admin did, in words ("Viewed the application", "Approved", "Verified a document"). Show this, not `action`. |
| `admin_name` | string or **null** | The admin's full name. Null only if the admin row no longer exists: show "an admin no longer on record", not the id. |

`action` and `admin_user_id` are unchanged. Opening this page writes a `caregiver.view` row, so the **second** read lists the
first view (as here).

Captured (`005-adm14-caregiver-detail.json`, `audit_history` only):

<!-- capture: 005-adm14-caregiver-detail.json response.body path=audit_history -->
```json
[
  {
    "id": "589b400d-9685-4fc1-8d75-122124d403bf",
    "action": "caregiver.view",
    "action_label": "Viewed the application",
    "admin_user_id": "08beba31-8f82-451b-b120-b4e8501b9e75",
    "admin_name": "Placeholder Admin",
    "entity_type": "caregiver",
    "entity_id": "7b491e25-cb4d-412b-bb87-eecce093e14b",
    "reason": null,
    "created_at": "2026-12-03T10:33:06.826731"
  }
]
```

## 3. ADM-23: assign / reassign candidates in a stated order

`GET /admin/bookings/{booking_id}/candidates` → `items[]` gains **`skill_match`**: `"exact"`, `"partial"` or `"none"`, how
well the caregiver's free-text specialization fits the service (every candidate already holds the skill; this is only an
order). **The list is sorted by `skill_match` (exact first), then `distance_km` ascending.** It used to follow the dispatch
score, which made equal-skill neighbours look shuffled (0.22, 0.44, 0.22, 0.44 km).

**FE rule:** keep the server's order and say it in one line ("Best skill match first, then nearest first"). The dispatcher's
own waves are unchanged; only this admin list is re-sorted.

Captured (`001-adm23-candidates.json`; four caregivers, the nearest one has the weakest match):

<!-- capture: 001-adm23-candidates.json response.body -->
```json
{
  "items": [
    {
      "caregiver_id": "53a822c3-f7b2-4f58-908b-a4eea43af377",
      "full_name": "Test Caregiver",
      "specialization": "Nurse",
      "distance_km": 0.67,
      "estimated_arrival_minutes": 5,
      "match_score": 231.66,
      "skill_match": "exact"
    },
    {
      "caregiver_id": "eee1e86f-ebcb-4a1e-b13a-37abac1e3971",
      "full_name": "Test Caregiver",
      "specialization": "Registered nurse",
      "distance_km": 0.89,
      "estimated_arrival_minutes": 5,
      "match_score": 231.22,
      "skill_match": "exact"
    },
    {
      "caregiver_id": "cd1a8779-2ab7-4671-8799-605c955a57cb",
      "full_name": "Test Caregiver",
      "specialization": "General care",
      "distance_km": 0.44,
      "estimated_arrival_minutes": 5,
      "match_score": 222.12,
      "skill_match": "partial"
    },
    {
      "caregiver_id": "ba6cbf5d-3ea3-4b36-920c-cd19e5c08436",
      "full_name": "Test Caregiver",
      "specialization": "Physiotherapy",
      "distance_km": 0.22,
      "estimated_arrival_minutes": 5,
      "match_score": 212.56,
      "skill_match": "none"
    }
  ]
}
```

## 4. ADM-30: raise a refund with the booking code

`POST /admin/refunds` (permission `refunds.request`) now takes **either** `booking_id` (unchanged) **or** `booking_code`, the
8-character code every admin page shows. Exactly one of the two. The code is matched without regard to case, spaces or a
leading `#`, so send what the admin typed (the console normalises it anyway).

Request (`006-adm30-raise-by-code.json`):

<!-- capture: 006-adm30-raise-by-code.json request.body -->
```json
{
  "booking_code": "#84d4 4581",
  "amount_naira": 5000,
  "reason_code": "complaint",
  "note": "Placeholder complaint"
}
```

`201`, the refund (trimmed to the fields that show the booking was found by its code):

<!-- capture: 006-adm30-raise-by-code.json response.body keys=id,booking_id,booking_code,status,origin,suggested_amount_naira,reason_code -->
```json
{
  "id": "286efea2-0563-44e0-b284-e5f75fefffd9",
  "booking_id": "e69a3d5a-b57b-4440-8937-51151d044f6b",
  "booking_code": "84D44581",
  "status": "pending_approval",
  "origin": "staff",
  "suggested_amount_naira": 5000.0,
  "reason_code": "complaint"
}
```

Errors the form must show:

| Case | Status | Body |
|---|---|---|
| No booking with that code | `404` | below (`007`) |
| Both `booking_id` and `booking_code` | `422` | pydantic's own `detail` **list** (not `{code, message}`), below (`008`) |
| Neither | `422` | the same list and message (`009`) |

<!-- capture: 007-adm30-raise-unknown-code.json response.body -->
```json
{
  "detail": "Booking not found"
}
```

<!-- capture: 008-adm30-raise-both.json response.body -->
```json
{
  "detail": [
    {
      "type": "value_error",
      "loc": [
        "body"
      ],
      "msg": "Value error, send booking_id or booking_code (exactly one)"
    }
  ]
}
```

Every other refusal of this endpoint is unchanged (completed or cancelled visits only, one open refund per booking, the amount
at most what is left to refund): see the admin guide's Refunds section.

## 5. ADM-15: the catalogue uses the naira sign

`PUT /admin/packages/plans/{plan_id}` (tier order) and the discount edit (discount order) now write amounts as **"₦180,000"**,
not "N180,000", in `detail.message`. Same codes (`price_order`, `discount_order`), same shape. Captured in
[`fe-integration-guide-admin-care-package-catalogue.md`](fe-integration-guide-admin-care-package-catalogue.md) (re-captured in
this run: `006-error-price-order.json`, `013-error-discount-order.json`).

## 6. Not changed on purpose

- **ADM-29 care plan detail:** `GET /admin/care-plans/{id}` already returns `diagnosis`, `risk_level`, `start_date`,
  `duration_days`, `review_due_on`, `goals` and `tasks`; the console now shows them. No API change.
- **ADM-25 booking policy:** only the short-visit threshold is editable; the other rules stay read-only (intended).

## Verification

| Behaviour | Verified live | How |
|---|---|---|
| Timeline titles are labels; `code` carries the key; `null` for kinds without one | yes | `004`, and in the console (Chromium, 1440 and 820) |
| Offer responses read as words | yes | `004` ("Offer withdrawn: booking cancelled") |
| `audit_history[].action_label` and `admin_name` | yes | `005`, and in the console |
| Candidates sorted by `skill_match`, then distance; `skill_match` values | yes | `001` (exact 0.67, exact 0.89, partial 0.44, none 0.22 km), and in the console |
| Raise a refund by code (lower case, space, `#`) | yes | `006`, and in the console |
| Unknown code `404`; both / neither `422` | yes | `007`, `008`, `009` |
| Catalogue `₦` in `price_order` and `discount_order` messages | yes | catalogue captures `006`, `013`; and the console's catalogue editor |
| A timeline key with no label reads as words | unit test only | `app/tests/test_admin_labels.py` (no live key without a label exists) |
| `admin_name: null` for a deleted admin | **not exercised** | admin rows are never deleted in the app today; the query is an outer join, so such a row would still be listed with `admin_name: null` |
