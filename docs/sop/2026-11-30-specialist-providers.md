# SOP: specialist providers (doctor, physiotherapist, nutritionist / dietitian, carer, nurse) end to end

| | |
|---|---|
| **What shipped** | Role-specific licence rules and documents, an owner-editable licence requirement per role, approval that checks the licence of every **granted** role, admin filters and a per-specialty summary, role-aware caregiver endpoints (`roles` on home, `GET /caregiver/documents`, licence wording on form options), and catalogue rows so a care package can create doctor, physiotherapist and nutritionist visits. Backend: PR on `feature/specialist-providers` (migration **`0040_specialist_providers`** on `0039_care_notes_append_only`; the lead re-points the chain at merge). Backend PR #98. Apps: monorepo PR `Theoakshealthcare/oaklycare-caregiver-mobile#84` on `feature/specialist-providers-app` (caregiver app and admin console; merge the backend first). |
| **Owner decisions applied** | "Dietitian" and "nutritionist" are ONE type: `nutritionist`, label **"Nutritionist / Dietitian"** (label only, no new DB value). Specialists must be real platform providers. Care plan authoring stays nurse-only by design. Identity KYC (Dojah) unchanged. Standalone prices stay unset; the specialist rows are NOT offered for hourly booking (`OFFERED_SERVICES` in the patient app unchanged). |

## Why
The data model already knew five roles (skills, "I apply as", catalogue rows, dispatch matching by skill), but the path was nurse-shaped: one blanket "a verified licence" for everyone, an upload that did not say which role it was for, no way for the admin to see or filter by role, and a caregiver app that never learned which role it was working as. This SOP records the audit of the whole path and what was fixed.

## The audit (code and tests, per role)
Legend: ✅ works for this role; 🔧 gap, fixed here; ⚠️ gap, **not** fixed (see "Gaps left"); — not applicable.

| Step | Nurse | Doctor | Physiotherapist | Nutritionist / Dietitian | Carer |
|---|---|---|---|---|---|
| "I apply as" choice (`form-options` roles, step 2) | ✅ | ✅ | ✅ | 🔧 label was "Nutritionist" | ✅ |
| Specialization / service-area lists (step 2, required) | ✅ | ⚠️ G1 | ⚠️ G1 | ⚠️ G1 | ✅ |
| Licence document: asked, named, tied to a role | 🔧 | 🔧 | 🔧 | 🔧 | 🔧 optional by default |
| Issuing body and licence number captured | 🔧 | 🔧 | 🔧 | 🔧 | 🔧 |
| Documents list and status visible to the caregiver | 🔧 `GET /caregiver/documents` | 🔧 | 🔧 | 🔧 | 🔧 |
| Identity KYC (Dojah) | ✅ unchanged | ✅ | ✅ | ✅ | ✅ |
| Background check (admin decision) | ✅ | ✅ | ✅ | ✅ | ✅ |
| Approval rule ("licence verified") | 🔧 per granted role | 🔧 | 🔧 | 🔧 | 🔧 none by default (owner can require one) |
| Skill granting (`PUT /skills`) | ✅ | 🔧 licensed role needs its verified licence once approved | 🔧 | 🔧 | ✅ |
| Admin: requested roles shown | ✅ (existing) | ✅ | ✅ | ✅ | ✅ |
| Admin: licence checklist per role | 🔧 | 🔧 | 🔧 | 🔧 | 🔧 |
| Admin: filter by role, approved list per specialty | 🔧 | 🔧 | 🔧 | 🔧 | 🔧 |
| Availability / online switch (approved only; needs a fresh location) | ✅ role-agnostic | ✅ | ✅ | ✅ | ✅ |
| Dispatch offers filtered by skill (`LocationService`) | ✅ | ✅ | ✅ | ✅ | ✅ |
| A standalone patient booking for the role | ✅ hourly | — not offered, no price | — | — | — (priced rows are an owner call) |
| Accept an offer / decline | ✅ role-agnostic | ✅ | ✅ | ✅ | ✅ |
| Visit flow: on my way, arrived, start, code, complete | ✅ role-agnostic | ✅ | ✅ | ✅ | ✅ |
| Visit documentation (private notes) | ✅ any caregiver on the visit | ✅ | ✅ | ✅ | ✅ |
| Care plan authoring and post-visit care-plan note | ✅ nurse-only by design | ✅ read only, by design | ✅ read only | ✅ read only | ✅ read only |
| Earnings and payouts | ✅ role-agnostic (per booking) | ✅ | ✅ | ✅ | ✅ |
| Chat | ✅ role-agnostic | ✅ | ✅ | ✅ | ✅ |
| Ratings | ⚠️ none exist for any role (G4) | ⚠️ | ⚠️ | ⚠️ | ⚠️ |
| Caregiver app: role label (home, offers, chats, notifications) | ✅ | 🔧 app PR | 🔧 | 🔧 | 🔧 |
| Caregiver app: onboarding carousel copy | ⚠️ patient-style copy ("Book a Nurse Instantly") → 🔧 app PR | 🔧 | 🔧 | 🔧 | 🔧 |
| Reschedule / price quote of a specialist child booking | ✅ | ⚠️ G2 | ⚠️ G2 | ⚠️ G2 | — |

## How (decisions)
| Decision | Why / alternative rejected |
|---|---|
| **Defaults in code, overrides in a table.** `app/services/provider_roles.py` holds the default rule per role; `provider_role_rules` has a row only after the owner changes a role. The table is empty after migration | Nothing to seed, no test-harness changes, and "no row" means "defaults". Rejected: seeding a reference table (every TRUNCATE-based test would need to restore it) |
| **The licence document keeps `document_type = 'license'`; only the wording is per role** (a generic label such as "Physiotherapy practising licence") | No regulator names invented; the owner edits labels via `PUT /admin/provider-roles/{role}`. A new document type per role was rejected: every old row and the app's upload would need migrating |
| **A licence belongs to a role through `caregiver_documents.service_type`.** NULL = unspecified = counts for every granted role | Nobody already approved (nurses with one legacy licence) loses anything. An older app build that sends no role gets the caregiver's single `applying_as` role, else NULL |
| **Approval checks the roles GRANTED (skills).** While nothing is granted yet the requested roles are shown so the admin sees the checklist; with neither, the old rule (one verified licence) applies | A request grants nothing (existing rule). Keeps every existing approval test and the error codes (`LICENSE_NOT_VERIFIED`, `LICENSE_PENDING`) unchanged; only the messages name the role |
| **A carer needs no licence by default** (`licence_required: false`; an optional certificate may be uploaded); the owner can switch it on | A carer is not a licensed profession. Identity and the background check still apply. **Owner to confirm** |
| **Granting a licensed role to an already-approved provider needs its verified licence** (`422` string detail); before approval the same rule is enforced by `approve` | An approved provider is matched at once; without this an approved nurse could be made a "doctor" by one click |
| **No new admin permission.** Reads use `caregivers.read`, rule changes use `caregivers.approve` (audited) | Per the brief |
| **Catalogue rows**: doctor and physiotherapist from 60 min in 30-minute steps, nutritionist from **30** (keeps the 30-minute shortest booking the owner set in `0027`, which the lead's "min 60" did not know about), none enabled, no price | They exist so a care package can create child bookings. `service_type` is unique in the catalogue, so the "nurse visit" is the existing nurse row (60 min fits it: min 60, step 30); it is the hourly service and is untouched. **The maximum stays 1440** (a first version capped it at 120; that capped the WhatsApp Flow's durations as soon as a test priced and enabled physiotherapy, so no cap the owner never chose is set; `care-packages` validates its own visit length) |
| **Unpriced = not bookable on its own** is the EXISTING rule (`enabled AND priced`): preview and create answer `422 service_unavailable`, the patient list omits it, enabling it is `422 service_has_no_price`, reschedule is `409 service_unavailable`. Never a zero price, never a crash | Verified by tests for all three specialist types (`test_specialist_providers.py`) |

## What's involved
| Path | Change |
|---|---|
| `app/alembic/versions/0040_specialist_providers.py` | `caregiver_documents.service_type/issuing_body/reference_number` (+ check), `provider_role_rules`, specialist catalogue rows (upsert) |
| `app/db/models/caregiver.py`, `app/db/models/provider_role.py` | document columns; nutritionist label; `ProviderRoleRule` |
| `app/services/provider_roles.py` (new) | defaults, rules, checklist, unmet licences, rule update |
| `app/services/caregiver_approval.py` | per-role licence rule in `unmet_for_approval`; skill-grant guard; list filters; `specialties()`; detail `licence_checklist` |
| `app/api/v1/endpoints/admin_caregivers.py`, `admin_provider_roles.py`, `api.py`, `app/schemas/admin_caregiver.py` | `requested_role` / `skill` filters, `GET /admin/caregivers/specialties`, `GET`/`PUT /admin/provider-roles` |
| `app/api/v1/endpoints/caregiver.py`, `app/services/caregiver.py`, `app/schemas/caregiver.py` | upload fields, `GET /caregiver/documents`, role licence wording on `form-options` |
| `app/services/caregiver_home.py`, `app/schemas/caregiver_app.py` | `roles` on `GET /caregiver/home` |
| `app/channels/whatsapp/booking_rules.py` | label "Nutritionist / Dietitian" |
| `app/tests/test_specialist_providers.py` (26), `test_specialist_providers_migration.py`, `test_capture_specialist_providers.py`; golden `response_shapes.json` regenerated; four older tests updated for the new seed and `roles` | |
| `docs/fe-integration-guide-specialist-providers.md`, `docs/fe-captures/specialist-providers/` | guide rendered from live captures |

## Verification
Fast checks only (the full suite runs in CI): `ruff --select E9,F63,F7,F82`; `test_specialist_providers.py`, `test_specialist_providers_migration.py`, `test_service_catalogue.py`, `test_caregiver_approval.py`, `test_caregiver_applying_as.py`, `test_caregiver_home.py`, `test_booking_minutes*.py`, `test_response_shapes.py`, `test_migrations.py`: all green on a real Postgres. Captures written by running the journey against the real app (physiotherapist from upload to approved, a carer approved with no licence, filters, role rules, unpriced refusals).

## Operate / roll back
Migration `0040` upgrades and downgrades cleanly (round-trip test). Downgrade drops the three document columns and `provider_role_rules` (owner overrides are lost) and puts the three catalogue rows back as `0026`/`0027` left them. Behaviour to know on deploy: approvals now ask the licence **per granted role**; a carer-only applicant no longer needs a licence (set `licence_required` back with `PUT /admin/provider-roles/caregiver`).

## Gaps left (found, not fixed)
| # | Gap | Who decides / next |
|---|---|---|
| G1 | The step-2 "specialization" and "service areas" lists are carer/nurse-centred ("Elderly Care", "Physical Therapy Assistance", "Personal Care") and both are required, so a doctor or dietitian must pick something that does not describe them | Owner supplies per-role lists; a small follow-up (lists per role in `form-options`) |
| G2 | A package child booking is created by `care-packages`, not here. It must be `PAID` and `dispatching` for dispatch to offer it; `get_bookable` refuses an unpriced service, so the in-app **reschedule** of such a booking answers `409 service_unavailable` ("contact support") | `care-packages` creates child bookings through its own path and decides reschedule; the catalogue row gives it `min/step/max` via `service_catalog.get_row` + `check_duration` |
| G3 | The matching score's "specialization" bonus compares the free-text specialization with the service type (`"physiotherapist" in "elderly care"`): it is noise for specialists | Replace with a skill-based score if ranking matters |
| G4 | No ratings exist for any role | Not in scope |
| G5 | A rejected licence suspends an approved provider for **every** role (existing rule); there is no per-role suspension | Owner call |
| G6 | The licence names ("Practising licence" wording) are generic by design; the **owner must decide** the wording and which roles require a licence | Owner |
| G7 | The patient app and WhatsApp offer only what is enabled and priced; no standalone price exists for any specialist | Owner decides prices before any standalone booking |

## Follow-ups
Owner decisions needed: licence wording per role and whether a carer needs one; standalone prices (if ever) for each specialty; default visit lengths for the specialist visits (rows start at 60 min in 30-minute steps, the nutritionist at 30; no maximum cap was set, 1440 as before); per-role specialization and service-area lists (G1).
