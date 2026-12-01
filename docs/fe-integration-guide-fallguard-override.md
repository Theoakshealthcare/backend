# FE integration guide: FallGuard tier override (clinician review of a result)

| | |
|---|---|
| **Backend work package** | branch `feature/fallguard-override`, migration `0050_fallguard_override` (the `fg_override` table and `caregivers.fallguard_trained`) |
| **Audience** | `apps/patient` (the "Reviewed by your clinician" label, both tiers, the push), `apps/caregiver` (the clinician's review screen), `apps/admin` (the training switch on the caregiver detail page, the review history) |
| **Base URL** | `http://127.0.0.1:8751` for the local run; every path starts with `/api/v1` |
| **Source of truth** | Every status, header, field and error below was **copied from a real response** captured by `scripts/capture_fallguard_override.py` against the running API (accounts registered and verified through the endpoints, carers onboarded and approved through the admin endpoints, the scratch database migrated to head). Files: [`docs/fe-captures/fallguard-override/`](fe-captures/fallguard-override/). What could not be exercised live is marked **NOT VERIFIED LIVE** where it appears and listed in section 9. |
| **Spec** | Handover PDF rule 14, SR-9, section 8 (`POST /assessments/{id}/override`), screen text "Reviewed by your clinician". |

## 0. How to read this guide

- Examples are generated, not typed: `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-fallguard-override.md docs/fe-captures/fallguard-override` (`--check` fails if stale; CI runs it).
- All data is placeholder (`example.com`, "Ada Placeholder"). Ids and timestamps are from the local run. **Timestamps are naive UTC with no `Z`** (like every other FallGuard timestamp): append `Z` before parsing.
- Errors are `{"detail": {"code", "message"[, "fields"]}}` unless the table says otherwise (the permission errors of the admin console and the wrong-account-type error are the older plain `{"detail": "<text>"}`).

## 1. What this is, in the app's terms

A nurse, physiotherapist or doctor who is visiting a client may **review the tier** FallGuard gave that client (Low, Intermediate or High): raise it, or lower it, with a reason and a short note. The original result is never changed or deleted; the review is a separate record, and a later review replaces an earlier one as the tier shown (the earlier one stays in the history).

Who may do it, all of these at once:

| Rule | What the API checks |
|---|---|
| An approved **nurse, physiotherapist or doctor** with a **verified, unexpired licence** for that role | `GET /fallguard/clinician/me` says `eligible` and, when not, `reason` |
| **FallGuard training**, set by an admin | `fallguard_trained`; an admin sets and clears it (section 6) |
| A **visit with that client**: a current booking, or an accepted one starting within 48 hours (the same horizon as "Alert my carer") | else 404 `fallguard_patient_not_available` |
| The client has an **active SHARING consent** | else 403 `fallguard_consent_required` |

Direction: a review may **raise** the tier, or **lower it only down to the floor the safety gate set** (`lowest_allowed_tier`). Below that is refused: 422 `fallguard_override_below_gate`. (`lowered_below_gate` therefore never exists as a state.)

## 2. UX consequences the apps must surface

**Patient app**

1. **`result.final_tier` stays the ORIGINAL tier.** When `result.overridden` is not null, show `result.overridden.tier` as the tier, the label `result.overridden.label` ("Reviewed by your clinician") beside it, and, in smaller words, the original (`result.overridden.original_tier`). The tier colour, meaning text and the **recommendations** follow the shown tier: the server already re-works `recommendations` for a reviewed tier, so show them as they come.
2. **The patient never sees who reviewed, why, or the note** (none of it is in any patient payload; do not look for it).
3. **A push arrives when a clinician reviews**: title `Oakly`, body `A clinician has reviewed your result. Tap to see it.` It is generic on purpose (the lock screen). Its data holds `target = fallguard_result` and `assessment_id`: a tap opens that result. The same notice is in the notifications feed (section 5.3).
4. The tier can **change again** later (a second review) or go **back to the original**; `result.overridden.tier` can equal `original_tier` (a review that confirmed it after an earlier change). Re-read on every open; do not cache the tier.
5. The PDF prints both tiers (section 5.4); the app needs no change for that.

**Carer app (clinician)**

1. Show the entry only when `GET /fallguard/clinician/me` has `eligible: true`. When it is false, `message` is plain wording to show as it is (for example "You need FallGuard training from Oakly before you can review a result. Please contact the Oakly team.").
2. **Always confirm before sending**, in plain words: who, from which tier to which, that the client will be told, and that **the client cannot see the note**. A review cannot be deleted, only replaced by a newer one.
3. Offer only tiers at or above `lowest_allowed_tier`, and not the tier already shown (`shown_tier`). The server refuses the others (422), but the screen should not offer them.
4. The note is required and at most `note_max_chars` (500) characters; count them live.
5. Every time a clinician opens a client's result it is **recorded** (audit); say nothing special, but never "preload" results in the background.
6. Send an `Idempotency-Key` with the review (one per confirmation tap). A double tap or a retry then answers 200 `replayed: true`: treat 200 and 201 alike as "done".

**Admin console**

1. The caregiver detail page gets a `fallguard` block and a switch (section 6). It also says whether the person **can review results today** and, if not, what is missing, so an admin does not switch it on for someone who still lacks a verified licence.
2. Admins with `clinical.read` can read all reviews of a result **with the notes** (section 7).

## 3. Clinician endpoints (carer app)

All need a caregiver sign-in. A patient token is 403 `{"detail": "Access denied. Caregiver account required."}`; no token is 401.

### 3.1 `GET /api/v1/fallguard/clinician/me`: may I review results?

<!-- capture: 007-a-me-not-trained.json response.body -->
```json
{
  "eligible": false,
  "reason": "not_trained",
  "fallguard_trained": false,
  "roles": [
    "nurse"
  ],
  "role": null,
  "message": "You need FallGuard training from Oakly before you can review a result. Please contact the Oakly team."
}
```

Not eligible: `reason` is the first thing missing, in this order: `not_approved`, `not_a_clinician`, `licence_not_verified`, `not_trained`. A carer who is not a nurse, physiotherapist or doctor:

<!-- capture: 008-c-me-only-a-carer.json response.body -->
```json
{
  "eligible": false,
  "reason": "not_a_clinician",
  "fallguard_trained": false,
  "roles": [],
  "role": null,
  "message": "Only approved nurses, physiotherapists and doctors can review a FallGuard result."
}
```

Eligible (after the admin set the flag): `role` is the capacity the review will be recorded in.

<!-- capture: 019-a-me-trained.json response.body -->
```json
{
  "eligible": true,
  "reason": null,
  "fallguard_trained": true,
  "roles": [
    "nurse"
  ],
  "role": "nurse",
  "message": null
}
```

### 3.2 `GET /api/v1/fallguard/clinician/patients/{patient_id}/latest`: the client's newest result

`patient_id` is the id the carer app already has from the booking. The answer is the **newest FallGuard 2.0 result** of that client, with the reviews so far. No answers are included. Every successful read is audited.

<!-- capture: 029-a-latest.json response.body -->
```json
{
  "assessment_id": "f8370ae9-ff7d-401b-9857-593741d7fbc2",
  "patient": {
    "id": "0dab9a16-74d8-4db4-bb4d-701b7bb17f48",
    "name": "Ada Placeholder"
  },
  "assessed_at": "2026-12-01T20:26:57.419594",
  "can_override": true,
  "original_tier": "LOW",
  "shown_tier": "LOW",
  "gate_tier": "LOW",
  "lowest_allowed_tier": "LOW",
  "urgent": false,
  "provisional": false,
  "why": [],
  "overrides": [],
  "reasons": [
    {
      "code": "RECENT_FALL_NOT_CAPTURED",
      "label": "A recent fall is not in the answers"
    },
    {
      "code": "COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS",
      "label": "Memory or thinking problems affected the answers"
    },
    {
      "code": "INFORMANT_DISAGREES",
      "label": "A family member or carer disagrees with the answers"
    },
    {
      "code": "SCORE_UNDERSTATED_RISK",
      "label": "The score is lower than this person's real risk"
    },
    {
      "code": "SCORE_OVERSTATED_RISK",
      "label": "The score is higher than this person's real risk"
    },
    {
      "code": "OBJECTIVE_TEST_FINDINGS",
      "label": "My own tests and observations show something different"
    },
    {
      "code": "OTHER",
      "label": "Another reason (say what in the note)"
    }
  ],
  "tiers": [
    "LOW",
    "INTERMEDIATE",
    "HIGH"
  ],
  "note_max_chars": 500
}
```

- `can_override` is false for a result with no tier (a client under 60 gets none): show the result, hide the button.
- `reasons[].label` is the plain wording to show; send `code`. `tiers` is the order low to high.
- `why` is the same plain sentences the patient's result screen shows (it can be empty when nothing stands out).
- `overrides` (newest first, each with `current`) is empty until someone reviews; after reviews it looks like this (each `note` is visible to clinicians):

<!-- capture: 045-a-latest-after.json response.body path=overrides -->
```json
[
  {
    "id": "b6b9f036-3297-4930-a1c4-6b19f297072b",
    "tier": "INTERMEDIATE",
    "previous_tier": "HIGH",
    "reason_code": "SCORE_OVERSTATED_RISK",
    "reason": "The score is higher than this person's real risk",
    "note": "On reflection, walks well on my own tests.",
    "clinician": {
      "name": "Placeholder Nurse",
      "role": "nurse"
    },
    "created_at": "2026-12-01T20:26:57.800903",
    "current": true
  },
  {
    "id": "f8a28acb-48c9-495d-8a5a-447db6fcde9a",
    "tier": "HIGH",
    "previous_tier": "LOW",
    "reason_code": "RECENT_FALL_NOT_CAPTURED",
    "reason": "A recent fall is not in the answers",
    "note": "Fell in the bathroom on Sunday (daughter confirms); walks with a frame. Placeholder note.",
    "clinician": {
      "name": "Placeholder Nurse",
      "role": "nurse"
    },
    "created_at": "2026-12-01T20:26:57.661245",
    "current": false
  }
]
```

Refusals (the same shapes for the `override` call below):

| Status | `detail.code` | When | Capture |
|---|---|---|---|
| 404 | `fallguard_patient_not_available` | no visit with this client in the next 48 hours, **or** no such client: the **identical answer**, so the carer cannot find out who uses FallGuard | `021-a-latest-no-visit.json` |
| 403 | `fallguard_consent_required` (`fields.consent_type` SHARING, `fields.reason` missing, withdrawn or outdated) | the client has not agreed to share | `024-a-latest-no-sharing.json` |
| 403 | `fallguard_clinician_not_eligible` (`fields.reason`) | not approved, not a clinician, licence not verified, not trained | `028-c-latest-not-a-clinician.json` |
| 404 | `fallguard_no_assessment` | the client has not done a 2.0 check | covered by a test, **NOT VERIFIED LIVE** |

<!-- capture: 021-a-latest-no-visit.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_patient_not_available",
    "message": "You can only open the result of a client you have a visit booked with in the next two days."
  }
}
```

<!-- capture: 024-a-latest-no-sharing.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_consent_required",
    "message": "This client has not agreed to share their result with clinicians.",
    "fields": {
      "consent_type": "SHARING",
      "reason": "missing",
      "text_version": "consent-v0.1-draft"
    }
  }
}
```

<!-- capture: 028-c-latest-not-a-clinician.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_clinician_not_eligible",
    "message": "Only approved nurses, physiotherapists and doctors can review a FallGuard result.",
    "fields": {
      "reason": "not_a_clinician"
    }
  }
}
```

### 3.3 `POST /api/v1/fallguard/assessments/{assessment_id}/override`: review the tier

Body: `new_tier` (`LOW`, `INTERMEDIATE`, `HIGH`), `reason_code` (one of the seven codes from section 3.2), `note` (required, 1 to 500 characters after trimming). **Send an `Idempotency-Key` header** (8 to 128 characters, a fresh one per review the clinician confirms). **Status 201** for a new review; **200** with `replayed: true` when the key names a review this clinician already made (a retry whose first answer was lost, **even if another clinician reviewed in between: the later review is not undone**), or when the very same review is already the one shown. The same key with a different body is 409 `idempotency_key_reused`; a malformed key is 422 `fallguard_invalid_idempotency_key`. **Only the client's newest result can be reviewed** (the one `.../latest` returns): an older id is 409 `fallguard_not_latest`.

<!-- capture: 039-a-override-raise.json request.body -->
```json
{
  "new_tier": "HIGH",
  "reason_code": "RECENT_FALL_NOT_CAPTURED",
  "note": "Fell in the bathroom on Sunday (daughter confirms); walks with a frame. Placeholder note."
}
```

<!-- capture: 039-a-override-raise.json response.body -->
```json
{
  "override": {
    "id": "f8a28acb-48c9-495d-8a5a-447db6fcde9a",
    "tier": "HIGH",
    "previous_tier": "LOW",
    "reason_code": "RECENT_FALL_NOT_CAPTURED",
    "reason": "A recent fall is not in the answers",
    "note": "Fell in the bathroom on Sunday (daughter confirms); walks with a frame. Placeholder note.",
    "clinician": {
      "name": "Placeholder Nurse",
      "role": "nurse"
    },
    "created_at": "2026-12-01T20:26:57.661245",
    "current": true
  },
  "replayed": false,
  "original_tier": "LOW",
  "shown_tier": "HIGH"
}
```

A second review supersedes the first; `previous_tier` is the tier shown just before it, `original_tier` is always the stored original:

<!-- capture: 044-a-override-lower.json response.body -->
```json
{
  "override": {
    "id": "b6b9f036-3297-4930-a1c4-6b19f297072b",
    "tier": "INTERMEDIATE",
    "previous_tier": "HIGH",
    "reason_code": "SCORE_OVERSTATED_RISK",
    "reason": "The score is higher than this person's real risk",
    "note": "On reflection, walks well on my own tests.",
    "clinician": {
      "name": "Placeholder Nurse",
      "role": "nurse"
    },
    "created_at": "2026-12-01T20:26:57.800903",
    "current": true
  },
  "replayed": false,
  "original_tier": "LOW",
  "shown_tier": "INTERMEDIATE"
}
```

The retry (a double tap) answers 200:

<!-- capture: 041-a-override-replay.json response.body keys=replayed,original_tier,shown_tier -->
```json
{
  "replayed": true,
  "original_tier": "LOW",
  "shown_tier": "HIGH"
}
```

Errors (all captured):

| Status | `detail.code` | Meaning | Capture |
|---|---|---|---|
| 422 | `fallguard_invalid_tier` | not LOW, INTERMEDIATE or HIGH | `030-a-override-invalid-tier.json` |
| 422 | `fallguard_invalid_reason` | not one of the seven codes | `031-a-override-invalid-reason.json` |
| 422 | `fallguard_note_required` | missing, empty or only spaces | `032-a-override-note-missing.json` |
| 422 | `fallguard_note_too_long` (`fields.max_chars` 500) | more than 500 characters | `033-a-override-note-too-long.json` |
| 422 | `fallguard_override_no_change` (`fields.shown_tier`) | that tier is already shown | `034-a-override-no-change.json` |
| 422 | `fallguard_override_below_gate` (`fields.lowest_allowed_tier`) | **lower than the safety floor: refused** | `048-a-override-below-gate.json` |
| 409 | `fallguard_not_latest` | an older result of the client (a newer one exists) | `047-a-override-not-latest.json` |
| 409 | `idempotency_key_reused` | the same key for a different review | `042-a-override-key-reused.json` |
| 422 | `fallguard_invalid_idempotency_key` | key not 8 to 128 characters of letters, digits and `-_.:` | `043-a-override-bad-key.json` |
| 422 | `fallguard_not_overridable` | the result has no tier to review | `053-a-override-not-overridable.json` |
| 404 / 403 | as in section 3.2 | no visit, no sharing, not eligible | `035`, `025`, `036`, `062` |
| 429 | `fallguard_override_rate_limited` (`Retry-After` 3600) | more than 20 reviews by this clinician in an hour, or 5 of one result | **NOT VERIFIED LIVE** (asserted in `test_fallguard_override.py`) |

<!-- capture: 048-a-override-below-gate.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_override_below_gate",
    "message": "The tier cannot go lower than the safety check allows for this person.",
    "fields": {
      "gate_tier": "HIGH",
      "lowest_allowed_tier": "HIGH"
    }
  }
}
```

<!-- capture: 053-a-override-not-overridable.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_not_overridable",
    "message": "This check has no tier to review."
  }
}
```

<!-- capture: 062-a-override-after-clear.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_clinician_not_eligible",
    "message": "You need FallGuard training from Oakly before you can review a result. Please contact the Oakly team.",
    "fields": {
      "reason": "not_trained"
    }
  }
}
```

The validation order is: clinician, then access to that client (visit, then SHARING), then the body. A caller who may not see the client always gets the access error, never a hint about the body.

## 4. What the patient app receives

No new endpoint: **`result.overridden`** is added to the result everywhere the result is returned (`POST /fallguard/submit`, `GET /fallguard/assessments/{id}/result`, `GET /fallguard/history`). **It is `null` when nobody reviewed the result**, and an object when somebody did. It is a key of `result` (next to `final_tier`), not of the top-level object.

Reviewed:

<!-- capture: 054-p1-result-reviewed.json response.body path=result keys=final_tier,gate_tier,score_tier,overridden -->
```json
{
  "final_tier": "LOW",
  "gate_tier": "LOW",
  "score_tier": "LOW",
  "overridden": {
    "label": "Reviewed by your clinician",
    "tier": "INTERMEDIATE",
    "original_tier": "LOW",
    "reviewed_at": "2026-12-01T20:26:57.800903"
  }
}
```

Not reviewed (a different result of the same patient):

<!-- capture: 055-p1-result-unreviewed.json response.body path=result keys=final_tier,gate_tier,score_tier,overridden -->
```json
{
  "final_tier": "HIGH",
  "gate_tier": "HIGH",
  "score_tier": "LOW",
  "overridden": null
}
```

- **Field-nesting trap:** the new tier is `result.overridden.tier`; the original is both `result.final_tier` and `result.overridden.original_tier`. Reviewed or not, `result.final_tier` is the stored original.
- `recommendations` (top level of the same payload) are already the ones for the shown tier. For the reviewed result above they are:

<!-- capture: 054-p1-result-reviewed.json response.body path=recommendations keys=top -->
```json
{
  "top": [
    {
      "id": "REC-EXERCISE",
      "priority": 3,
      "text": "Strength and balance exercise is the best-proven way to reduce falls. Join a structured programme such as a supervised class, Tai Chi or a physiotherapist-led plan."
    }
  ]
}
```

- `GET /fallguard/history` carries the same `result.overridden` on each item (capture `056-p1-history.json`).
- **`ai_summary`, `ai_recommendations` and `ai_review_status` are `null` on a reviewed result** (that text was written for the original tier). The AI advice is off today, so they are null anyway.
- Nothing in these payloads names the clinician, the reason or the note (a test scans the whole body for the note, the reason code and the clinician ids).

## 5. The push, the feed and the PDF

### 5.1 The push the patient's phone gets
What the API sent to the push provider, as received by the local fake (title, body and data are the real ones). **NOT VERIFIED LIVE on a phone:** no real push was sent.

<!-- capture: 040-expo-received-by-the-fake.json request.body -->
```json
[
  {
    "to": "ExponentPushToken[placeholder-patient-b7f331]",
    "title": "Oakly",
    "body": "A clinician has reviewed your result. Tap to see it.",
    "data": {
      "type": "fallguard_result_reviewed",
      "target": "fallguard_result",
      "assessment_id": "f8370ae9-ff7d-401b-9857-593741d7fbc2",
      "notification_id": "d222b332-ddb8-43d8-89ad-ad3278d63e40"
    },
    "sound": "default",
    "priority": "high"
  }
]
```

### 5.2 Opening it
`data.target` is `fallguard_result` and `data.assessment_id` is the result to open: `GET /fallguard/assessments/{assessment_id}/result`.

### 5.3 The feed row (`GET /api/v1/patient/notifications`)

<!-- capture: 057-p1-notifications.json response.body path=items.0 -->
```json
{
  "id": "5cd99537-5af7-461b-ab65-21ba028b7068",
  "type": "fallguard_result_reviewed",
  "title": "Oakly",
  "body": "A clinician has reviewed your result. Tap to see it.",
  "data": {
    "target": "fallguard_result",
    "assessment_id": "f8370ae9-ff7d-401b-9857-593741d7fbc2"
  },
  "read_at": null,
  "created_at": "2026-12-01T20:26:57.802773"
}
```

**Trap:** this feed row has no `booking_id`. `data.target` is `fallguard_result` (the booking notices use `booking_detail`). An app that assumes every feed row has a booking id will break on it.

### 5.4 The PDF prints both tiers
`GET /fallguard/assessments/{id}/pdf` is unchanged for the app. For a reviewed result the file prints the label, the reviewed tier as the result, `Original result: <tier>`, `Reviewed on: <date>`, and the recommendations of the reviewed tier; never the note or the reason. Read back from the downloaded file with `pdftotext`:

<!-- capture: 058-p1-pdf-reviewed.json response.body path=text_read_back_with_pdftotext first=12 -->
```json
[
  " Oakly FallGuard result",
  " Name: Ada Placeholder",
  " Assessment date: 1 December 2026",
  " Reviewed by your clinician",
  "",
  " Intermediate risk",
  " Some factors raise your risk. You have some factors that raise your risk of falling.",
  " The steps below can reduce it.",
  " Original result: Low risk",
  " Reviewed on: 1 December 2026",
  "",
  " What you can do"
]
```

## 6. Admin console: the FallGuard training switch

`PUT /api/v1/admin/caregivers/{caregiver_id}/fallguard-training` needs `caregivers.approve` (the same permission as granting skills or approving a caregiver). Body: `trained` (required boolean), `reason` (optional text, up to 2000 characters, kept in the audit row). It is idempotent: sending the value it already has changes and audits nothing. Each real change writes an `admin_audit_log` row (`caregiver.fallguard_training_set` or `caregiver.fallguard_training_cleared`) with who, when and the reason. The answer is the same `fallguard` block the detail page has:

<!-- capture: 013-admin-training-set.json response.body -->
```json
{
  "trained": true,
  "trained_at": "2026-12-01T20:26:57.311555",
  "trained_by": "71e7b998-2e73-4258-a33e-2d9cf8247947",
  "can_review_results": true,
  "clinical_roles": [
    "nurse"
  ],
  "blocked_by": null,
  "blocked_message": null
}
```

`GET /api/v1/admin/caregivers/{id}` now has a `fallguard` key (null-safe: it is always present):

<!-- capture: 018-admin-detail-after.json response.body path=fallguard -->
```json
{
  "trained": true,
  "trained_at": "2026-12-01T20:26:57.311555",
  "trained_by": "71e7b998-2e73-4258-a33e-2d9cf8247947",
  "can_review_results": true,
  "clinical_roles": [
    "nurse"
  ],
  "blocked_by": null,
  "blocked_message": null
}
```

- `can_review_results` is the combined answer; `blocked_by` is the first thing missing (`not_approved`, `not_a_clinician`, `licence_not_verified`, `not_trained`) and `blocked_message` is plain wording for the console to show next to the switch. **The switch can be turned on for someone who is not yet a clinician** (it stays inert until they are); the console should show `blocked_message` so nobody thinks it took effect.
- Clearing it takes effect on the very next request: the clinician's next review is refused with `fallguard_clinician_not_eligible` / `not_trained` (capture `062-a-override-after-clear.json`).

Errors: Finance and every other role without `caregivers.approve` get 403 (`012-admin-training-as-finance.json`), an unknown caregiver 404 (`016`), a body without `trained` 422 with the framework's list shape (`017`).

<!-- capture: 012-admin-training-as-finance.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: caregivers.approve"
}
```

<!-- capture: 017-admin-training-bad-body.json response.body -->
```json
{
  "detail": [
    {
      "type": "missing",
      "loc": [
        "body",
        "trained"
      ],
      "msg": "Field required",
      "input": {}
    }
  ]
}
```

## 7. Admin console: all reviews of a result, with the notes

`GET /api/v1/fallguard/admin/assessments/{assessment_id}/overrides` needs `clinical.read` (the clinical reviewer role and Super Admin). It returns every review, newest first, with the clinician's name and role, the reason and **the note**. Every call is audited. A caller without the permission gets 403 (`060-finance-reads-reviews.json`); an unknown id 404 `fallguard_assessment_not_found`.

<!-- capture: 059-reviewer-reads-reviews.json response.body -->
```json
{
  "assessment_id": "f8370ae9-ff7d-401b-9857-593741d7fbc2",
  "original_tier": "LOW",
  "shown_tier": "INTERMEDIATE",
  "overrides": [
    {
      "id": "b6b9f036-3297-4930-a1c4-6b19f297072b",
      "tier": "INTERMEDIATE",
      "previous_tier": "HIGH",
      "reason_code": "SCORE_OVERSTATED_RISK",
      "reason": "The score is higher than this person's real risk",
      "note": "On reflection, walks well on my own tests.",
      "clinician": {
        "name": "Placeholder Nurse",
        "role": "nurse"
      },
      "created_at": "2026-12-01T20:26:57.800903",
      "current": true
    },
    {
      "id": "f8a28acb-48c9-495d-8a5a-447db6fcde9a",
      "tier": "HIGH",
      "previous_tier": "LOW",
      "reason_code": "RECENT_FALL_NOT_CAPTURED",
      "reason": "A recent fall is not in the answers",
      "note": "Fell in the bathroom on Sunday (daughter confirms); walks with a frame. Placeholder note.",
      "clinician": {
        "name": "Placeholder Nurse",
        "role": "nurse"
      },
      "created_at": "2026-12-01T20:26:57.661245",
      "current": false
    }
  ]
}
```

## 8. What is recorded (read directly from the database after the run)

Direct database reads, labelled as such. The audit table holds ids and an action word only (never a name, a tier or text); the review rows hold the note **sealed** (a Fernet token, starting `gAAAAA`):

<!-- capture: 063-db-audit-rows.json response.body -->
```json
[
  {
    "action": "RESULT_VIEWED_BY_CLINICIAN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "TIER_OVERRIDDEN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "TIER_OVERRIDDEN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_VIEWED_BY_CLINICIAN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_PDF_EXPORTED",
    "object_type": "assessment",
    "actor_role": "CLIENT",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "OVERRIDES_READ_BY_ADMIN",
    "object_type": "assessment",
    "actor_role": "ADMIN",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_VIEWED_BY_CLINICIAN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "TIER_OVERRIDDEN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "TIER_OVERRIDDEN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_VIEWED_BY_CLINICIAN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_PDF_EXPORTED",
    "object_type": "assessment",
    "actor_role": "CLIENT",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "OVERRIDES_READ_BY_ADMIN",
    "object_type": "assessment",
    "actor_role": "ADMIN",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_VIEWED_BY_CLINICIAN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "TIER_OVERRIDDEN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "TIER_OVERRIDDEN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_VIEWED_BY_CLINICIAN",
    "object_type": "assessment",
    "actor_role": "NURSE",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "RESULT_PDF_EXPORTED",
    "object_type": "assessment",
    "actor_role": "CLIENT",
    "has_subject": true,
    "has_actor": true
  },
  {
    "action": "OVERRIDES_READ_BY_ADMIN",
    "object_type": "assessment",
    "actor_role": "ADMIN",
    "has_subject": true,
    "has_actor": true
  }
]
```

<!-- capture: 064-db-override-rows.json response.body -->
```json
[
  {
    "clinician_role": "nurse",
    "original_tier": "LOW",
    "previous_tier": "LOW",
    "new_tier": "HIGH",
    "reason_code": "RECENT_FALL_NOT_CAPTURED",
    "gate_tier": "LOW",
    "lowered_below_gate": false,
    "has_sealed_note": true,
    "note_starts_with": "gAAAAA"
  },
  {
    "clinician_role": "nurse",
    "original_tier": "LOW",
    "previous_tier": "HIGH",
    "new_tier": "INTERMEDIATE",
    "reason_code": "SCORE_OVERSTATED_RISK",
    "gate_tier": "LOW",
    "lowered_below_gate": false,
    "has_sealed_note": true,
    "note_starts_with": "gAAAAA"
  }
]
```

`lowered_below_gate` is false in every row, always: the service refuses a lower tier than the floor, and a CHECK constraint on the table agrees. A review row can never be changed or deleted (only the note can be re-sealed by key rotation, or cleared when the patient's data is erased).

## 9. Verification table

| Behaviour | Status |
|---|---|
| `GET /clinician/me` for not-trained, eligible, carer-only, patient token, no token | verified live (007, 008, 019, 009, 010) |
| Latest result: no visit (404), unknown client (404, identical), no SHARING (403), not a clinician (403), success | verified live (021, 022, 024, 028, 029) |
| Override: raise (201), replay with the key (200), key reused (409), bad key (422), not the newest result (409), supersede (201), all validation errors, no visit, patient token, no token | verified live (030 to 047) |
| Below-gate refusal (HIGH gate to INTERMEDIATE and to LOW); lowering to the floor | refusal verified live (048, 049); **lowering exactly to the floor** is asserted in `test_fallguard_override.py` only |
| Under-60 result not overridable | verified live (053) |
| Patient payloads (`result.overridden` on result and history, null when not reviewed, no note/reason/clinician) | verified live (054 to 056) |
| Feed row | verified live (057) |
| Push request body | verified live (040: the exact message the API sent); **no real device received a push** |
| PDF with both tiers | verified live (058), text read back with `pdftotext` |
| Admin switch: set, idempotent set, clear, finance refused, unknown 404, bad body 422 | verified live (012 to 018, 061) |
| Admin read of reviews with notes | verified live (059, 060) |
| Audit rows and sealed note in the database | verified live (063, 064) |
| Hourly rate limit (429) | **NOT VERIFIED LIVE** (test only) |
| Licence expiry, a licence for another role, a suspended or unapproved caregiver | **NOT VERIFIED LIVE** (tests: the eligibility matrix) |
| Key rotation and erasure of the note | **NOT VERIFIED LIVE** (tests; the rotation script and the erasure service were not run against the live database) |
