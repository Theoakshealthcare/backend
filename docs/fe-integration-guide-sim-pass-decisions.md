# FE integration guide: simulator-pass decisions (2026-12-02)

| | |
|---|---|
| **Backend work package** | branch `fix/sim-pass-decisions-backend`, migration `0053_sim_pass_data_fixes` (data only: the analyst's reads, one condition label) |
| **Audience** | `apps/admin` (pending offer, analyst role), `apps/caregiver` (KYC state, New Request list, PDF payslip, clinician score), `apps/patient` (no-caregiver cancel, condition label) |
| **Base URL** | `http://127.0.0.1:8051` for the local run; every path starts with `/api/v1` |
| **Source of truth** | Every status, header, field and error below was **copied from a real response** captured by `scripts/capture_sim_pass_decisions.py` against the running API, seeded by the caregiver sim-pass driver (accounts, bookings, payments, offers all through the real endpoints; the fake Paystack and Expo are local). Files: [`docs/fe-captures/sim-pass-decisions/`](fe-captures/sim-pass-decisions/). Two steps are SQL, labelled where they appear: the admin rows (as in every capture script) and setting a booking's `dispatch_state` to `unmatched` (the real dispatcher does that after its 30-minute window). |

All data is placeholder (`example.com`, "Placeholder Admin", fake phones). Timestamps are **naive UTC with no `Z`**: append `Z` before parsing.

## 1. ADM-12: an offer made by hand is shown as pending

**What it is.** In the console, "Offer to caregiver" (`POST /admin/bookings/{id}/assign` with `force: false`) offers a paid,
unassigned booking (or a care package slot's booking) to one caregiver, who still has to accept. Until now nothing showed that
an offer was waiting, so a second admin could offer it again. Three reads now carry **`pending_offer`**:

| Endpoint | Where |
|---|---|
| `GET /admin/packages/staffing-queue` | each `items[]` |
| `GET /admin/packages/orders/{order_id}` | each `slots[]` |
| `GET /admin/bookings/unmatched` | each `items[]` |

`pending_offer` is **`null`** when there is no offer by hand waiting: none was made, the caregiver answered it (accept or
decline), someone else took the booking, or a force assignment was made. It is never absent.

Captured (`011-adm12-staffing-queue.json`, one item trimmed to the fields that matter):

```json
{
  "booking_code": "E7GLI67W",
  "status": "open",
  "dispatch_state": "unmatched",
  "label": "PKG-P5VAWUNO: Carer 2, month 1 of 1",
  "pending_offer": {
    "caregiver_id": "5e44c2fc-0ab7-4b45-ba74-0906226c8ffa",
    "caregiver_name": "Chidi Eze",
    "offered_at": "2026-12-02T10:36:10.064800",
    "offered_by": "Placeholder Admin"
  }
}
```

The same offer, read by a **Support** admin (no `people.pii`): the caregiver's name is shortened (`012-…-support-masked.json`):

```json
{"caregiver_id": "5e44c2fc-0ab7-4b45-ba74-0906226c8ffa", "caregiver_name": "Chidi E.", "offered_at": "2026-12-02T10:36:10.064800", "offered_by": "Placeholder Admin"}
```

Order detail slots (`013-adm12-order-detail.json`, `slots[]` trimmed): the filled slot has `pending_offer: null`.

```json
[
  {"status": "open", "booking_code": "E7GLI67W", "caregiver_name": null,
   "pending_offer": {"caregiver_id": "5e44c2fc-0ab7-4b45-ba74-0906226c8ffa", "caregiver_name": "Chidi Eze", "offered_at": "2026-12-02T10:36:10.064800", "offered_by": "Placeholder Admin"}},
  {"status": "filled", "booking_code": "15HANV9X", "caregiver_name": "Grace Adeyemi", "pending_offer": null}
]
```

Unmatched queue before and after Chidi declined (`014`, `015`):

```json
[{"booking_code": "E7GLI67W", "queue_reason": "unmatched", "pending_offer": {"caregiver_id": "5e44c2fc-0ab7-4b45-ba74-0906226c8ffa", "caregiver_name": "Chidi Eze", "offered_at": "2026-12-02T10:36:10.064800", "offered_by": "Placeholder Admin"}}]
[{"booking_code": "E7GLI67W", "queue_reason": "unmatched", "pending_offer": null}]
```

**FE must:** show "Offered to {caregiver_name} by {offered_by}, {offered_at in WAT}. Waiting for their answer." in place of the
slot hint ("Dispatch found nobody…") and under the unmatched reason. Keep the Assign/Offer buttons enabled (an admin may still
offer someone else; the latest offer is the one shown), but the note is the warning.

**Field trap:** `offered_at` is when the **admin** made the offer (the audit row), not the caregiver notification's
`created_at` (a re-offer reuses an older notification row).

## 2. ADM-11: the Read-only Analyst now reads bookings

`GET /admin/me` for an analyst (`001`): `permissions` is now `["bookings.read", "dashboard.read", "people.read"]` (it was
`["dashboard.read"]`). The console's nav follows it: Bookings, Package orders, staffing, catalogue, pay weights, Prices and
Booking policy open, read-only. Names and phones are shortened (no `people.pii`), clinical text is withheld.

**Not granted on purpose:** `payments.read` and `caregivers.read`. Those endpoints show full names, bank-holder names and
contact details with no `people.pii` masking today, so the analyst would see personal data. Captured refusals (`003`, `004`):

```json
403 {"detail": "Access denied. Missing permission: caregivers.read"}
403 {"detail": "Access denied. Missing permission: payments.read"}
```

(`004` is the same shape for `GET /admin/payouts`.) **Owner decision pending** on whether to add masking to those endpoints so
the analyst can have them.

## 3. CG-AB: `provider_available` now includes the Dojah widget settings

`GET /caregiver/identity-verification` with no Dojah widget configured on the server (`006`):

```json
{"provider_available": false, "can_start": false, "status": "verified"}
```

Before, it said `true` while `POST …/sessions` answered 503, so the app showed "temporarily unavailable" and could not offer
"Continue without for now". **FE:** no change needed; the existing `provider_available: false` path now triggers on a
misconfigured server too.

## 4. CG-N: a held package slot drops its sibling from `open_offers`

`GET /caregiver/home` for Grace before (`007`) and after (`009`) she accepted one slot of a two-carer package
(`008`, `POST /booking/caregiver/action/{id}` `{"action": "accept"}` → 200). `open_offers[]` trimmed to id and slot label:

```json
[{"booking_id": "1fca8be5-…", "package": "Carer slot, month 1 of 1 (2 carers needed)"},
 {"booking_id": "2ad95640-…", "package": "Carer slot, month 1 of 1 (2 carers needed)"},
 {"booking_id": "fbf99918-…", "package": null}, {"booking_id": "586cb782-…", "package": null}, {"booking_id": "14f955e3-…", "package": null}]

[{"booking_id": "fbf99918-…", "package": null}, {"booking_id": "586cb782-…", "package": null}, {"booking_id": "14f955e3-…", "package": null}]
```

(The `package` value shown is `package.slot_label`.) The accepted slot leaves because it is now her job; the sibling leaves
because she may not hold two slots of one package. Other caregivers still see the sibling. **FE:** nothing to change.

## 5. SP-09: a paid booking nobody was found for cancels with a full refund

The patient's booking detail (`016`): `{"status": "pending", "payment_status": "paid", "dispatch_state": "unmatched"}`.

`GET /booking/{id}/cancel-terms` (`017`, trimmed):

```json
{"can_cancel": true, "fee_tier": "none", "fee_amount_kobo": 0, "refundable_amount_kobo": 1100000, "paid_amount": 11000.0,
 "refundable_amount": 11000.0, "refund_will_be_queued": true, "refund_needs_approval": true}
```

`POST /booking/{id}/cancel` with `{"accepted_fee_kobo": 0}` (`018`, trimmed):

```json
{"status": "cancelled", "fee_tier": "none", "fee_amount_kobo": 0, "refundable_amount_kobo": 1100000,
 "refund": {"status": "under_review", "amount": 11000.0}, "refund_queued": true}
```

Every naira paid is refunded (no fee tier applies while nobody is assigned). **UX the FE must surface:** the refund is queued
for Finance to approve (`refund_needs_approval: true`), so say "Your full refund is on its way" (not "refunded") and show the
`refund.status` the booking detail returns afterwards.

The patient app's detail shows, for `status == "pending" && payment_status == "paid" && dispatch_state == "unmatched"`:
"We couldn't find a caregiver for this time. Your money is safe." with **Contact support** and **Cancel for a full refund**.

## 6. SP-07: the clinician's review carries the score

`GET /fallguard/clinician/patients/{patient_id}/latest` (`019`, trimmed): a new field **`score`**.

```json
{"original_tier": "LOW", "shown_tier": "LOW", "score": 2, "provisional": false}
```

`score` is the server's stored Part B score; **null** when the result carries none (an under-60 result, a retired v1 check).
Never compute it on the phone. **The patient app shows no score** (FallGuard v2: level and sentence only). There is no admin
FallGuard result page yet; when one is built it shows `score` the same way.

## 7. CG-X: the payslip as a PDF

`GET /caregiver/wallet/payslip?month=2026-12&format=pdf` (`020`; the PDF itself is `cgx-payslip.pdf` beside the captures):

```json
{"status_code": 200, "headers": {"content-type": "application/pdf", "content-disposition": "attachment; filename=\"payslip_2026-12.pdf\"", "cache-control": "no-store"},
 "body_first_bytes": "%PDF-1.4", "body_bytes": 19875}
```

- `format` defaults to `csv` (the old CSV, unchanged). A bad value is 422 (`021`):
  `{"detail": [{"type": "string_pattern_mismatch", "loc": ["query", "format"], "msg": "String should match pattern '^(csv|pdf)$'", "input": "doc", "ctx": {"pattern": "^(csv|pdf)$"}}]}`
- The PDF lists every earning of the calendar month (UTC, like the CSV) under Available / Pending / Under review / Cancelled,
  then "Money out" (payouts with their state, take-backs as negatives), each with a total. A month with nothing is still a
  one-page PDF saying so.
- **Read it as bytes** (`parseAs: "arrayBuffer"`), write it to a `.pdf` file, open the share sheet with
  `mimeType: "application/pdf"`. **UX:** iOS does not say whether the person saved it, so never say "Downloaded"; say it is
  ready and how to get it again.

## 8. SP-18: the condition label

`GET /packages/catalogue` (`005`): `{"code": "urtis", "label": "Upper respiratory tract infections"}` (was "URTIs"). The code
is unchanged; only the label moved (migration `0053`).

## 9. OpenAPI name change

The care package cancel body is now **`PackageCancelIn`** (it was a second schema named `CancelIn`, which made the generator
rename the admin booking cancel body to `app__schemas__admin_booking__CancelIn`). Admin's `CancelIn` keeps its name. Fields
unchanged.

## 10. Verification table

| Behaviour | Verified live | Capture |
|---|---|---|
| `pending_offer` on staffing queue, order slots, unmatched; masked without `people.pii`; null after decline | yes | 010-015 |
| `pending_offer` null after an accept or a force assignment | no (pytest `test_an_offer_by_hand_shows_as_pending_on_all_three_admin_reads_until_the_caregiver_answers`) | n/a |
| Analyst permissions and refusals | yes | 001-004 |
| `provider_available: false` with no Dojah widget settings | yes | 006 |
| Sibling slot leaves `open_offers` | yes | 007-009 |
| Unmatched paid booking: free cancel, full refund queued | yes | 016-018 |
| Clinician `score` | yes | 019 |
| PDF payslip, headers, 422 | yes | 020-021 |
| Condition label | yes | 005 |
| Real Paystack refund of the cancel, real push | **no**: fake Paystack and Expo (the refund waits for Finance in any case) | n/a |
