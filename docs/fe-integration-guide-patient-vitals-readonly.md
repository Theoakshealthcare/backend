# FE integration guide: patients read vitals, caregivers record them (write rule)

| | |
|---|---|
| **Backend work package** | branch `feature/patient-vitals-readonly`, **no migration**, no schema change; [SOP](sop/2026-11-29-vitals-patient-read-only.md) |
| **Audience** | `apps/patient` (Vitals tab, now read-only) and `apps/caregiver` (entry flow, unchanged) |
| **Base URL** | local test harness; every path starts with `/api/v1` |
| **Source of truth** | Every body below is copied from a capture in [`docs/fe-captures/patient-vitals-readonly/`](fe-captures/patient-vitals-readonly/), written by `app/tests/test_capture_vitals_readonly.py` against the running app and a real Postgres. Ids are replaced by `<PLACEHOLDER>` labels; no other field is edited. |

## 1. What changed, in the app's terms

A **patient only reads their vitals; a caregiver records them** at a visit. The patient app's Vitals tab has no "+" and no entry screen. The server enforces it, so an old app build that still tries to save a reading gets a clear refusal.

| Call | Patient | Caregiver (visit in progress, or the patient granted access) | Anyone else |
|---|---|---|---|
| `POST /vitals/` (add) | **403** `Vitals are recorded by your caregiver during a visit.` | 200 (unchanged) | 403 `Access denied` |
| `PUT /vitals/{id}` (edit) | **403** same sentence (checked before the reading is looked up) | 200 (unchanged) | 403 `Access denied` |
| `DELETE /vitals/{id}` | **403** same sentence | 200 (unchanged) | 403 `Access denied` |
| `GET /vitals/{patient_id}` and `/download` and `/insights` | 200 for their own, 403 `Access denied` for another patient's | 200 | 403 `Access denied` |

**The caregiver app is not affected.** It records through `POST /api/v1/vitals/` signed in as the caregiver user (`apps/caregiver/src/services/vitals.service.ts`); the rule for who may (`caregiver_can_access_vitals`) is untouched. The patient's "Who can see my vitals" grant (`/vitals/access/*`) is untouched too: a grant still lets a caregiver read **and** record.

## 2. Captured calls

### 2.1 A patient adds a reading: refused
`POST /api/v1/vitals/`, auth: the patient's bearer token, request body:

```json
{
  "patient_id": "<PATIENT_ID>",
  "recorded_by_user_id": "<PATIENT_USER_ID>",
  "vital_type": "heart_rate",
  "value": "84",
  "unit": "bpm",
  "source": "manual"
}
```

Response, **HTTP 403**:

```json
{
  "detail": "Vitals are recorded by your caregiver during a visit."
}
```

### 2.2 The caregiver app's entry call (visit in progress): unchanged
`POST /api/v1/vitals/`, auth: the caregiver's bearer token, request body:

```json
{
  "patient_id": "<PATIENT_ID>",
  "recorded_by_user_id": "<CAREGIVER_USER_ID>",
  "vital_type": "heart_rate",
  "value": "84",
  "unit": "bpm",
  "source": "manual"
}
```

Response, **HTTP 200**:

```json
{
  "vital_type": "heart_rate",
  "value": "84",
  "unit": "bpm",
  "source": "manual",
  "recorded_at": "2026-11-29T21:47:39.494547",
  "notes": null,
  "id": "a870b1d5-ce0b-429e-96b8-877802eadc72",
  "patient_id": "<PATIENT_ID>",
  "recorded_by_user_id": "<CAREGIVER_USER_ID>",
  "flag": {
    "status": "normal",
    "label": "Normal",
    "reason": null,
    "emergency": false,
    "message": null
  },
  "glucose_context": null
}
```

### 2.3 A patient edits a reading: refused
`PUT /api/v1/vitals/<VITAL_ID>`, auth: the patient's bearer token, request body:

```json
{
  "value": "60"
}
```

Response, **HTTP 403**:

```json
{
  "detail": "Vitals are recorded by your caregiver during a visit."
}
```

### 2.4 A patient deletes a reading: refused
`DELETE /api/v1/vitals/<VITAL_ID>`, no body. Response, **HTTP 403**:

```json
{
  "detail": "Vitals are recorded by your caregiver during a visit."
}
```

### 2.5 A patient still reads the list, with the flag the badge is drawn from
`GET /api/v1/vitals/<PATIENT_ID>`, patient bearer token. Response, **HTTP 200**:

```json
[
  {
    "vital_type": "heart_rate",
    "value": "84",
    "unit": "bpm",
    "source": "manual",
    "recorded_at": "2026-11-29T21:47:39.494547",
    "notes": null,
    "id": "<VITAL_ID>",
    "patient_id": "<PATIENT_ID>",
    "recorded_by_user_id": "<CAREGIVER_USER_ID>",
    "flag": {
      "status": "normal",
      "label": "Normal",
      "reason": null,
      "emergency": false,
      "message": null
    },
    "glucose_context": null
  }
]
```

### 2.6 A caregiver with no in-progress visit and no grant: the older refusal
`POST /api/v1/vitals/`, auth: the caregiver's bearer token, request body:

```json
{
  "patient_id": "<PATIENT_ID>",
  "recorded_by_user_id": "<OTHER_CAREGIVER_USER_ID>",
  "vital_type": "heart_rate",
  "value": "84",
  "unit": "bpm",
  "source": "manual"
}
```

Response, **HTTP 403**:

```json
{
  "detail": "Access denied"
}
```

## 3. What the FE must do

- **Patient app:** show no control that adds, edits or deletes a reading. If a refusal is ever received anyway (an old build), show the `detail` sentence as sent. Use the sentence only for a patient; `Access denied` means "not yours" and keeps its old meaning.
- **Empty state:** with no readings, say they appear after a caregiver's visit (the patient app's wording: "No reading yet" with "Appears after a caregiver's visit").
- **Caregiver app:** no change.
- **Admin console:** no change; it shows no vitals.

## 4. Trap: the same status, two sentences

Both refusals are **403**. Tell them apart by `detail`, not by status code: `"Vitals are recorded by your caregiver during a visit."` (a patient tried to write) versus `"Access denied"` (not allowed to touch this patient's vitals at all). `recorded_by_user_id` in the list is the **caregiver's user id** for readings a caregiver recorded.

## 5. Verification

| Behaviour | Status |
|---|---|
| Patient `POST` 403 with the sentence | verified live (capture 001) |
| Caregiver `POST` 200 during an in-progress visit | verified live (capture 002) |
| Patient `PUT` 403 | verified live (capture 003) |
| Patient `DELETE` 403 | verified live (capture 004) |
| Patient `GET` list 200 with `flag` | verified live (capture 005) |
| Caregiver without visit or grant 403 `Access denied` | verified live (capture 006) |
| Patient `PUT` and `DELETE` on a reading that does not exist also give 403 (not 404) | verified by `test_vitals_patient_read_only.py`, no capture |
| Caregiver `PUT` and `DELETE` still 200 | verified by `test_vitals_patient_read_only.py`, no capture |
| An old patient-app build in the wild | not exercised: depends on installed builds |
