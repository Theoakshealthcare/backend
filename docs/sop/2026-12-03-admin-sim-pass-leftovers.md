# SOP: admin sim-pass leftovers, backend half (2026-12-03)

| | |
|---|---|
| **What shipped** | The backend half of the admin verification pass's remaining Low/Info items, approved by the owner in one batch on 2026-12-03 ("fix them na in one batch"). Branch `fix/admin-sim-pass-leftovers` (base `develop` `450f3e0`), one PR, **no migration**. Console half: monorepo branch `fix/admin-console-sim-pass-leftovers` (needs this PR merged first). |
| **Why** | The 2026-12-02 admin pass (`docs/sop/2026-12-02-verification-pass-admin.md` in the monorepo, "Open, ranked") found raw keys and ids on screen (ADM-13, ADM-14), a letter "N" for naira (ADM-15), a candidate list in no visible order (ADM-23) and a refund form that demanded the long id while every page shows the code (ADM-30). |
| **FE guide** | [`docs/fe-integration-guide-admin-sim-pass-leftovers.md`](../fe-integration-guide-admin-sim-pass-leftovers.md), every body rendered from `docs/fe-captures/admin-sim-pass-leftovers/` (live run). The catalogue guide was re-captured in the same run. |

## What changed, item by item

| ID | Change | Files |
|---|---|---|
| **ADM-13** | `GET /admin/bookings/{id}` `timeline[].title` is now a label ("Offered to a caregiver", "Notice queued: No caregiver found", "Offer withdrawn: booking cancelled"). New nullable `timeline[].code` carries the raw key for notices, offer responses and admin actions. | `app/services/admin_labels.py` (new: `EVENT_LABELS`, `OFFER_RESPONSE_LABELS`, `ACTION_LABELS`, fallbacks that turn an unknown key into words), `app/services/admin_bookings.py` (`_timeline`), `app/schemas/admin_booking.py` (`TimelineEntry.code`) |
| **ADM-14** | `GET /admin/caregivers/{id}` `audit_history[]` gains `action_label` and `admin_name` (outer join to `admin_users`, so a row whose admin is gone still lists, with `admin_name: null`). | `app/services/caregiver_approval.py` (`detail`), `app/schemas/admin_caregiver.py` (`AuditEntry`) |
| **ADM-15** | The catalogue admin's `naira()` writes "₦180,000" (was "N180,000"); affects the `price_order` and `discount_order` messages. The patient renewal e-mail's own "N" helper is left alone (patient-facing, not in this batch). | `app/services/care_package_catalogue_admin.py` |
| **ADM-23** | `GET /admin/bookings/{id}/candidates`: each item gains `skill_match` (`exact` / `partial` / `none`); the list is sorted by it, then `distance_km` ascending, then score. The specialization test the dispatcher already used is now one function (`specialization_match`) shared by the dispatcher's score and this sort, so they cannot drift. The dispatcher's own order (waves) is unchanged. | `app/services/booking.py` (`specialization_match`), `app/services/admin_bookings.py` (`candidates`), `app/schemas/admin_booking.py` (`CandidateOut.skill_match`) |
| **ADM-30** | `POST /admin/refunds` takes `booking_code` as an alternative to `booking_id` (exactly one, else 422). The code is normalised (spaces removed, a leading `#` dropped, upper case) and looked up under the same row lock as before; an unknown code is the existing 404 "Booking not found". | `app/schemas/admin_refunds.py` (`RefundRequestIn`), `app/services/refunds.py` (`request_refund`), `app/api/v1/endpoints/admin_refunds.py` |

**Not a backend change:** ADM-29 (the care plan fields were already returned; the console shows them now), ADM-25 (read-only
booking rules are intended: recorded as no change), and the console-only items (ADM-16 to 22, 24, 27, 28).

## Decisions (the lead's defaults; the owner can change them)

| Decision | Default taken | Alternative |
|---|---|---|
| Where the labels live (ADM-13/14) | In the API (one map, `admin_labels.py`), with the raw key kept beside the label; the console keeps a small fallback map | Console-only map (rejected: every future client would repeat it) |
| Candidate order (ADM-23) | Skill match first, then nearest | Nearest first regardless of specialization |
| Raise by code (ADM-30) | A second optional field, `booking_code`, beside `booking_id` | One field accepting either (rejected: it would change `booking_id`'s type from UUID to string) |
| Wording | "Notice queued / Notice sent: …", "Offer withdrawn: …", verbs in the past tense for admin actions | Owner's own wording, any time: it is one dict |

## Verification

| Check | Result |
|---|---|
| Touched test files (`test_admin_labels`, `test_admin_bookings`, `test_caregiver_approval`, `test_admin_refunds_api`, `test_refunds_create`, `test_care_package_catalogue_admin`, `test_response_shapes`, `test_dispatch`) | **374 passed** locally (scratch DB in `backend-db-1`). The full suite was left to CI (house rule). |
| Ruff (CI's selection), `render_fe_guide --check` (new guide and the catalogue guide) | clean |
| Live API (own uvicorn + scratch DB `leftovers_live` in `backend-db-1`, local fakes only) | `scripts/capture_admin_sim_pass_leftovers.py`: 9 captures, every status as expected; `scripts/capture_care_package_catalogue_admin.py` re-run (23 captures, "₦" in both messages) |
| Console in headless Chromium, 1440 and 820 | Every item seen working against this API (screenshots in the monorepo, `docs/captures/admin-leftovers/`) |
| Label coverage | A test scans the code for every `booking.*` / `caregiver.*` / `bank_account.*` audit action written and fails if one has no label; another checks every `BOOKING_EVENTS` key |

## Operate / roll back

No migration, no config. Roll back by reverting the squash commit; the console half reads the new fields defensively
(`code`, `action_label`, `admin_name` optional; it maps raw keys itself), so the console keeps working against an older API,
except that raising a refund by code needs this API.

## Follow-ups

- A new audit action or booking event needs a label in `app/services/admin_labels.py` (the tests say so).
- The patient renewal e-mail and push still write "N10,000" (`care_package_renewal._naira`): patient-facing, outside this batch.
- `specialization` is free text; a structured specialization (or ranking by sub-specialty) would make `skill_match` exact.
