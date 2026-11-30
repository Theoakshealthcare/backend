# FE integration guide: specialist providers (roles, licences, admin filters)

| | |
|---|---|
| **Backend work package** | branch `feature/specialist-providers`, migration `0040_specialist_providers` (on `0039_care_notes_append_only`; the lead re-points the chain at merge); [SOP](sop/2026-11-30-specialist-providers.md) |
| **Audience** | `apps/caregiver` (sign-up, documents, home), `apps/admin` (approval screen, filters, role rules). The patient app has **no change**: the specialist services are not offered for hourly booking. |
| **Base URL** | local test harness; every path starts with `/api/v1` |
| **Source of truth** | Every body below is **rendered from a capture** in [`docs/fe-captures/specialist-providers/`](fe-captures/specialist-providers/) written by `app/tests/test_capture_specialist_providers.py` (the real app and a real Postgres). Regenerate with `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-specialist-providers.md docs/fe-captures/specialist-providers`. All data is fake. |

## 1. What this is, in the apps' terms

A person can now join as a **nurse, doctor, physiotherapist, nutritionist / dietitian** or **carer** ("caregiver"). `nutritionist` is the one value for both nutritionists and dietitians; its label is **"Nutritionist / Dietitian"** everywhere (use the label the server sends). The sign-up says what they *apply as*; an admin *grants* the skills; only granted skills feed matching.

What changed for the FE:

1. **A licence is asked per role**, with generic wording the owner can edit (the platform names no regulator). A carer is asked for none by default.
2. **A licence document says which role it is for**, who issued it (free text) and its number (free text).
3. **Approval checks the licence of every granted role**, not one blanket "a licence".
4. **The admin can filter by role** and see approved providers per specialty.
5. **The caregiver app can name the caregiver's job** (`roles` on the home response) instead of assuming "Nurse".

## 2. Caregiver app

### 2.1 Sign-up: the roles and what each asks for

`GET /caregiver/form-options` (public) now sends each role's licence wording:

<!-- capture: 010-form-options.json response.body path=roles -->
```json
[
  {
    "value": "nurse",
    "label": "Nurse",
    "licence_required": true,
    "licence_label": "Nursing practising licence",
    "issuing_body_label": "Issuing body",
    "reference_number_label": "Licence number"
  },
  {
    "value": "doctor",
    "label": "Doctor",
    "licence_required": true,
    "licence_label": "Medical practising licence",
    "issuing_body_label": "Issuing body",
    "reference_number_label": "Licence number"
  },
  {
    "value": "physiotherapist",
    "label": "Physiotherapist",
    "licence_required": true,
    "licence_label": "Physiotherapy practising licence",
    "issuing_body_label": "Issuing body",
    "reference_number_label": "Licence number"
  },
  {
    "value": "caregiver",
    "label": "Caregiver",
    "licence_required": false,
    "licence_label": "Care certificate or reference (optional)",
    "issuing_body_label": "Issuing body",
    "reference_number_label": "Licence number"
  },
  {
    "value": "nutritionist",
    "label": "Nutritionist / Dietitian",
    "licence_required": true,
    "licence_label": "Dietetics / nutrition practising licence",
    "issuing_body_label": "Issuing body",
    "reference_number_label": "Licence number"
  }
]
```

Show, under the "I apply as" choice, one **Upload** block per chosen role whose `licence_required` is true, titled with its `licence_label`, with two optional text fields labelled `issuing_body_label` and `reference_number_label`. A role with `licence_required: false` (a carer by default) shows no block, or an optional certificate upload titled `licence_label`.

### 2.2 Upload a licence

`POST /caregiver/documents/upload`, multipart: `file`, `document_type` (`license`), and the new optional `service_type`, `issuing_body`, `reference_number`. An older build that sends none of the new fields still works: if the caregiver applies as exactly one role the document is filed under it, otherwise it stays unspecified and counts for every role they are granted.

<!-- capture: 020-upload-licence.json response.body -->
```json
{
  "id": "081f24b2-80fc-4784-a8b1-7ef54a12fcce",
  "document_type": "license",
  "document_name": "licence.pdf",
  "file_path": "caregivers/ce41fe23-04b9-4731-83b6-df2fdc42297c/documents/8f5bfb34-5a4c-4a4f-8af4-2b72deee6886.pdf",
  "verification_status": "pending",
  "uploaded_at": "2026-11-30T09:45:47.489432",
  "service_type": "physiotherapist",
  "issuing_body": "Placeholder Council",
  "reference_number": "PL-0000"
}
```

An unknown `service_type`:

<!-- capture: 021-upload-unknown-role.json observed -->
```json
{
  "request": {
    "method": "POST",
    "path": "/api/v1/caregiver/documents/upload",
    "query": null,
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": null
  },
  "response": {
    "status_code": 422,
    "body": {
      "detail": "Unknown role for this document"
    }
  }
}
```

### 2.3 My documents

`GET /caregiver/documents` (new): the caregiver's own uploads, with the reviewer's decision, and per role they apply as, the licence asked for and where it stands (`status`: `verified`, `pending`, `rejected`, `missing`, `not_required`). Use it for the documents screen so a rejected licence can be seen and re-uploaded.

<!-- capture: 022-my-documents.json response.body -->
```json
{
  "documents": [
    {
      "id": "081f24b2-80fc-4784-a8b1-7ef54a12fcce",
      "document_type": "license",
      "document_name": "licence.pdf",
      "service_type": "physiotherapist",
      "issuing_body": "Placeholder Council",
      "reference_number": "PL-0000",
      "verification_status": "pending",
      "rejection_reason": null,
      "uploaded_at": "2026-11-30T09:45:47.489432"
    }
  ],
  "requirements": [
    {
      "service_type": "physiotherapist",
      "label": "Physiotherapist",
      "licence_required": true,
      "licence_label": "Physiotherapy practising licence",
      "status": "pending"
    },
    {
      "service_type": "caregiver",
      "label": "Caregiver",
      "licence_required": false,
      "licence_label": "Care certificate or reference (optional)",
      "status": "not_required"
    }
  ]
}
```

### 2.4 Home: the role label

`GET /caregiver/home` has a new `roles` list (the **granted** roles, in the platform's order; empty until approved). **Use it for the role label** (profile, greeting, "I'm working as"). Do not write "Nurse" anywhere that is not nurse-only. `can_author_care_plans` is unchanged: care plan authoring stays nurse-only by design.

<!-- capture: 070-home-roles.json response.body path=roles -->
```json
[
  {
    "service_type": "physiotherapist",
    "label": "Physiotherapist"
  }
]
```

## 3. Admin console

### 3.1 The approval screen

`GET /admin/caregivers/{id}` has a new **`licence_checklist`**: one line per role the caregiver requested or was granted. Each document also has `service_type`, `issuing_body`, `reference_number`. `requested_skills` and `skills` are unchanged.

<!-- capture: 030-admin-detail-before.json response.body keys=requested_skills,skills,licence_checklist -->
```json
{
  "requested_skills": [
    "physiotherapist",
    "caregiver"
  ],
  "skills": [],
  "licence_checklist": [
    {
      "service_type": "physiotherapist",
      "label": "Physiotherapist",
      "granted": false,
      "licence_required": true,
      "licence_label": "Physiotherapy practising licence",
      "status": "pending",
      "document_ids": [
        "081f24b2-80fc-4784-a8b1-7ef54a12fcce"
      ]
    },
    {
      "service_type": "caregiver",
      "label": "Caregiver",
      "granted": false,
      "licence_required": false,
      "licence_label": "Care certificate or reference (optional)",
      "status": "not_required",
      "document_ids": []
    }
  ]
}
```

`licence_checklist[].status` is a badge: `verified` (green), `pending` (amber), `rejected` (red), `missing` (grey), `not_required`. `granted` says an admin has confirmed the skill (a request alone grants nothing). Render each line as a checklist row: role, licence label, status, links to `document_ids`.

Approving with a licence still pending and no skill granted (the codes are the same as before; the licence messages now name the role):

<!-- capture: 031-approve-refused-no-skill.json observed -->
```json
{
  "request": {
    "method": "POST",
    "path": "/api/v1/admin/caregivers/ce41fe23-04b9-4731-83b6-df2fdc42297c/approve",
    "query": null,
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": null
  },
  "response": {
    "status_code": 409,
    "body": {
      "detail": {
        "message": "Cannot approve: preconditions not met",
        "unmet": [
          {
            "code": "LICENSE_NOT_VERIFIED",
            "message": "Physiotherapy practising licence must be verified (for Physiotherapist)"
          },
          {
            "code": "LICENSE_PENDING",
            "message": "A licence document is still pending review"
          },
          {
            "code": "NO_SKILLS",
            "message": "At least one service skill must be set (the caregiver requested: Physiotherapist, Caregiver)"
          }
        ]
      }
    }
  }
}
```

After the licence is verified and the skill granted, approve succeeds:

<!-- capture: 034-approve.json response.body -->
```json
{
  "id": "ce41fe23-04b9-4731-83b6-df2fdc42297c",
  "profile_status": "approved",
  "identity_verification_status": "verified",
  "background_check_status": "cleared"
}
```

A carer (no licence by default) is approved without one:

<!-- capture: 040-carer-approve-no-licence.json response.body -->
```json
{
  "id": "a9446207-4f20-4570-a9f9-45c4c7e5016a",
  "profile_status": "approved",
  "identity_verification_status": "verified",
  "background_check_status": "cleared"
}
```

**New refusal on `PUT /admin/caregivers/{id}/skills`:** for an **already approved** provider, adding a role that needs a licence the caregiver has no verified document for is a `422` with a string `detail`. Show it as the error.

<!-- capture: 035-grant-doctor-refused.json observed -->
```json
{
  "request": {
    "method": "PUT",
    "path": "/api/v1/admin/caregivers/ce41fe23-04b9-4731-83b6-df2fdc42297c/skills",
    "query": null,
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": {
      "skills": [
        {
          "service_type": "physiotherapist"
        },
        {
          "service_type": "doctor"
        }
      ]
    }
  },
  "response": {
    "status_code": 422,
    "body": {
      "detail": "A verified licence is needed before granting: Doctor (Medical practising licence)"
    }
  }
}
```

### 3.2 Filters and the approved list

`GET /admin/caregivers` gains two optional filters: `requested_role` (applied as) and `skill` (granted). `skill=physiotherapist&profile_status=approved` is the approved providers of a specialty. Each item now has `requested_skills` and `skills`.

<!-- capture: 050-list-requested-role.json response.body first=1 -->
```json
{
  "items": [
    {
      "id": "767fcabb-e176-44a3-aad6-2f66ff1c4b0d",
      "full_name": "Placeholder Applicant",
      "state": "Lagos",
      "specialization": "nurse",
      "years_of_experience": 5,
      "submitted_at": "2026-11-30T09:45:49.861755",
      "age_in_days": 0,
      "document_count": 0,
      "identity_verification_status": "pending",
      "background_check_status": "pending",
      "profile_status": "under_review",
      "requested_skills": [
        "doctor"
      ],
      "skills": []
    }
  ],
  "total": 1,
  "limit": 25,
  "offset": 0,
  "needs_review_count": 0,
  "stuck_count": 0
}
```

<!-- capture: 051-list-approved-by-skill.json response.body first=1 keys=items,total -->
```json
{
  "items": [
    {
      "id": "ce41fe23-04b9-4731-83b6-df2fdc42297c",
      "full_name": "Placeholder Physio",
      "state": "Lagos",
      "specialization": "nurse",
      "years_of_experience": 5,
      "submitted_at": "2026-11-30T09:45:47.384373",
      "age_in_days": 0,
      "document_count": 1,
      "identity_verification_status": "verified",
      "background_check_status": "cleared",
      "profile_status": "approved",
      "requested_skills": [
        "physiotherapist",
        "caregiver"
      ],
      "skills": [
        "physiotherapist"
      ]
    }
  ],
  "total": 1
}
```

`GET /admin/caregivers/specialties` (needs `caregivers.read`) is one call for a "Providers" overview: approved, available right now (matchable), and applications under review per role.

<!-- capture: 052-specialties.json response.body -->
```json
{
  "specialties": [
    {
      "service_type": "nurse",
      "label": "Nurse",
      "approved": 0,
      "available_now": 0,
      "applications": 0
    },
    {
      "service_type": "doctor",
      "label": "Doctor",
      "approved": 0,
      "available_now": 0,
      "applications": 1
    },
    {
      "service_type": "physiotherapist",
      "label": "Physiotherapist",
      "approved": 1,
      "available_now": 1,
      "applications": 0
    },
    {
      "service_type": "caregiver",
      "label": "Caregiver",
      "approved": 1,
      "available_now": 0,
      "applications": 0
    },
    {
      "service_type": "nutritionist",
      "label": "Nutritionist / Dietitian",
      "approved": 0,
      "available_now": 0,
      "applications": 0
    }
  ]
}
```

### 3.3 The owner's role rules

`GET /admin/provider-roles` (`caregivers.read`) and `PUT /admin/provider-roles/{role}` (`caregivers.approve`, audited, idempotent). The owner sets, per role, whether a licence is required and what it is called. No new permission.

<!-- capture: 060-roles.json response.body -->
```json
[
  {
    "service_type": "nurse",
    "label": "Nurse",
    "licence_required": true,
    "licence_label": "Nursing practising licence"
  },
  {
    "service_type": "doctor",
    "label": "Doctor",
    "licence_required": true,
    "licence_label": "Medical practising licence"
  },
  {
    "service_type": "physiotherapist",
    "label": "Physiotherapist",
    "licence_required": true,
    "licence_label": "Physiotherapy practising licence"
  },
  {
    "service_type": "caregiver",
    "label": "Caregiver",
    "licence_required": false,
    "licence_label": "Care certificate or reference (optional)"
  },
  {
    "service_type": "nutritionist",
    "label": "Nutritionist / Dietitian",
    "licence_required": true,
    "licence_label": "Dietetics / nutrition practising licence"
  }
]
```

<!-- capture: 061-role-update.json observed -->
```json
{
  "request": {
    "method": "PUT",
    "path": "/api/v1/admin/provider-roles/caregiver",
    "query": null,
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": {
      "licence_required": true,
      "licence_label": "Care certificate",
      "reason": "Placeholder: owner decision"
    }
  },
  "response": {
    "status_code": 200,
    "body": {
      "service_type": "caregiver",
      "label": "Caregiver",
      "licence_required": true,
      "licence_label": "Care certificate"
    }
  }
}
```

An unknown role is `404` with a string `detail`:

<!-- capture: 062-role-unknown.json response.body -->
```json
{
  "detail": "Unknown role"
}
```

### 3.4 The specialist services are not bookable on their own

The catalogue has doctor, physiotherapist and nutritionist rows (a 60-minute shortest visit in 30-minute steps, the nutritionist from 30 minutes; the maximum is unchanged, 1440) with **no price and not enabled**. They exist so a care package can create their visits. The patient app's service list shows only what is enabled and priced:

<!-- capture: 080-services-patient.json response.body -->
```json
{
  "services": [
    {
      "service_type": "nurse",
      "display_name": "Nurse visit",
      "mode": "home",
      "min_minutes": 60,
      "step_minutes": 30,
      "max_minutes": 1440,
      "live_in_minutes": 1440
    }
  ]
}
```

A preview or booking for an unpriced service is refused, never priced at zero:

<!-- capture: 081-preview-physio.json observed -->
```json
{
  "request": {
    "method": "POST",
    "path": "/api/v1/booking/preview",
    "query": null,
    "auth": null,
    "body": {
      "service_type": "physiotherapist",
      "duration_hours": 1
    }
  },
  "response": {
    "status_code": 422,
    "body": {
      "detail": {
        "code": "service_unavailable",
        "message": "This service is not available right now. Please choose another service."
      }
    }
  }
}
```

In the admin catalogue those rows read `priced: false`, `bookable: false`; enabling one without a price is `422 service_has_no_price`:

<!-- capture: 082-admin-catalogue.json response.body first=5 -->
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
    "priced": true,
    "bookable": true,
    "updated_at": "2026-11-30T09:45:45.500073",
    "updated_by": null
  },
  {
    "service_type": "doctor",
    "enabled": false,
    "display_name": "Doctor visit",
    "mode": "home",
    "min_minutes": 60,
    "step_minutes": 30,
    "max_minutes": 1440,
    "sort_order": 20,
    "priced": false,
    "bookable": false,
    "updated_at": "2026-11-30T09:45:46.058211",
    "updated_by": null
  },
  {
    "service_type": "physiotherapist",
    "enabled": false,
    "display_name": "Physiotherapy visit",
    "mode": "home",
    "min_minutes": 60,
    "step_minutes": 30,
    "max_minutes": 1440,
    "sort_order": 30,
    "priced": false,
    "bookable": false,
    "updated_at": "2026-11-30T09:45:46.058211",
    "updated_by": null
  },
  {
    "service_type": "caregiver",
    "enabled": false,
    "display_name": "Caregiver visit",
    "mode": "home",
    "min_minutes": 60,
    "step_minutes": 30,
    "max_minutes": 1440,
    "sort_order": 40,
    "priced": false,
    "bookable": false,
    "updated_at": "2026-11-30T09:45:45.500073",
    "updated_by": null
  },
  {
    "service_type": "nutritionist",
    "enabled": false,
    "display_name": "Nutritionist / Dietitian visit",
    "mode": "home",
    "min_minutes": 30,
    "step_minutes": 30,
    "max_minutes": 1440,
    "sort_order": 50,
    "priced": false,
    "bookable": false,
    "updated_at": "2026-11-30T09:45:46.058211",
    "updated_by": null
  }
]
```

## 4. Traps and instructions

- **Field nesting:** `service_type` is a top-level field on a document and on a `licence_checklist` line, and is also the role on `roles[]` and `specialties[]`. `licence_checklist` is on the **detail** only; the **list** has `skills` and `requested_skills`.
- **A request grants nothing.** Never show "approved as physiotherapist" from `requested_skills`; use `skills`.
- **Do not hard-code role names.** Use `label` from the server. "Nutritionist / Dietitian" is one role.
- **An unspecified licence** (`service_type: null`) counts for every role the caregiver is granted. Show it as "any role".
- **Licence wording is the owner's.** Never invent a regulator name in the UI; show `licence_label` and the free-text issuing body as typed.
- **Dispatch needs no FE work:** offers go only to caregivers with the granted skill for the booking's service.

## 5. What was verified live

| Claim | How |
|---|---|
| Every body above | rendered from the captures by `render_fe_guide`; written by `test_capture_specialist_providers.py` against the real app and a real Postgres |
| A licence for another role does not satisfy a role; a legacy licence does | `test_specialist_providers.py` (live) |
| A carer needs no licence by default; the owner can require one | live (capture 040, `test_specialist_providers.py`) |
| The 0040 migration up and down | `test_specialist_providers_migration.py` (scratch database, round trip) |
| Matching of a specialist booking to a specialist | **not exercised here**: the skill filter is the existing `LocationService` rule, covered by the dispatch tests; no package child booking exists yet |
| Caregiver and admin screens | **not verified on a device**: this guide describes the API only |
