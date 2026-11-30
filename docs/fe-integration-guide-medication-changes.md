# FE integration guide: medication changes (caregiver add and edit, admin medicines and history, AI check)

| | |
|---|---|
| **Backend work package** | branch `feature/medication-changes`, migration `0036_medication_history`; [SOP](sop/2026-11-29-medication-changes.md) |
| **Audience** | `apps/caregiver` (Care Plan Details > Medication Schedules, Add and Edit Medication) and `apps/admin` (Clinical > Care plans) |
| **Evidence** | every body below is copied from a capture in `docs/fe-captures/medication-changes/` (`test_capture_medication_changes.py`, real app, real Postgres). Placeholder names and ids; tokens replaced. |

## 1. What this is, in the FE's terms

The clinical lead approved three things: the medication notice stays and gains a closing sentence; **any caregiver with a live visit for a client may add and edit that client's medicines** (a caregiver who is not a nurse must say they spoke to the Clinical/Nursing Supervisor); and the admin console must show the notice and medicines. An optional AI check for drug interactions and dose inconsistencies exists but is **off by default** (section 6). There are **no medication reminders, alarms, wallet or pharmacy links**; the notice says Oakly does not remind anyone.

The notice, word for word as the server holds it (it is only in the OpenAPI descriptions of the caregiver routes and in the admin record's `notice`; the caregiver app keeps one copy in `MEDICATION_NOTICE`, pinned to the spec by a test):

> This is a record of what the prescriber ordered. Oakly does not check doses or interactions and does not remind anyone to give medicines. Follow the prescriber's instructions. For a question about a medicine, call the family doctor or the designated doctor.

## 2. Who can do what (caregiver app)

`capabilities` on the plan (`GET /caregiver/care-plans/{id}`) now carries three medicine fields. Draw the controls from them, not from the nurse skill:

| Field | Meaning |
|---|---|
| `can_edit_medications` | Show **Add** and **Edit**. True for any caregiver with a live visit while the plan is active (it no longer depends on the nurse skill or on `can_edit_plan`). |
| `can_stop_medications` | Stop is a nurse only. The app has no stop screen; the field is for when it gets one. |
| `medication_supervisor_required` | true for a non-nurse: the form must show the supervisor tick and send `supervisor_confirmed: true`. |

Captured on a caregiver without the nurse skill (`GET /api/v1/caregiver/care-plans/{id}`, `capabilities` only; the rest of the body is the plan, unchanged):

<!-- capture: 001-caregiver-plan-capabilities.json response.body.capabilities -->
```json
{
  "can_edit_plan": false,
  "can_edit_medications": true,
  "can_stop_medications": false,
  "medication_supervisor_required": true,
  "can_tick_tasks": true,
  "can_add_observation": true
}
```

**Field-nesting trap:** `can_edit_plan` is `false` here while `can_edit_medications` is `true`. A caregiver on a nurse-only template may add medicines but not edit the plan. Do not gate the medicine controls on `can_edit_plan` (the old app did).

## 3. Caregiver endpoints

All three keep their old paths and the same access rule as reading the plan: the caller has a live booking (`accepted`, `en_route` or `in_progress`) for that client, otherwise the same single `404` `{"detail":"Care plan not found"}` for everything. Writes need the plan's `expected_version` (optional on add) and return `{"medication", "plan_version"}`; a stale version is `409 version_conflict` with the current plan (unchanged, see the care-plans guides).

**Add without the supervisor statement (non-nurse)**: `POST /api/v1/caregiver/care-plans/e52697fe-f6dc-4107-b790-9a34845974ac/medications` returns **422**.

Request body:

<!-- capture: 010-caregiver-add-without-liaison.json request.body -->
```json
{
  "name": "Placeholder medicine A",
  "strength": "500 mg",
  "dose_amount": "1",
  "dose_unit": "tablet",
  "route": "oral",
  "frequency": "twice_daily",
  "times_of_day": [
    "08:00",
    "20:00"
  ],
  "start_date": "2026-11-29"
}
```

Response body:

<!-- capture: 010-caregiver-add-without-liaison.json response.body -->
```json
{
  "detail": {
    "code": "supervisor_liaison_required",
    "message": "Medicines are recorded in liaison with the Clinical/Nursing Supervisor. Confirm you have spoken to them (supervisor_confirmed: true)."
  }
}
```

*A non-nurse caregiver who does not send `supervisor_confirmed: true`.*


**Add with the statement**: `POST /api/v1/caregiver/care-plans/e52697fe-f6dc-4107-b790-9a34845974ac/medications` returns **201**.

Request body:

<!-- capture: 011-caregiver-add.json request.body -->
```json
{
  "name": "Placeholder medicine A",
  "strength": "500 mg",
  "dose_amount": "1",
  "dose_unit": "tablet",
  "route": "oral",
  "frequency": "twice_daily",
  "times_of_day": [
    "08:00",
    "20:00"
  ],
  "start_date": "2026-11-29",
  "supervisor_confirmed": true
}
```

Response body:

<!-- capture: 011-caregiver-add.json response.body -->
```json
{
  "medication": {
    "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
    "name": "Placeholder medicine A",
    "strength": "500 mg",
    "dose_amount": "1",
    "dose_unit": "tablet",
    "route": "oral",
    "reason": null,
    "prescribed_by": null,
    "note": null,
    "frequency": "twice_daily",
    "times_of_day": [
      "08:00",
      "20:00"
    ],
    "start_date": "2026-11-29",
    "end_date": null,
    "status": "active",
    "stopped_at": null
  },
  "plan_version": 2
}
```


**Edit (only the fields sent change; `null` clears an optional text)**: `PATCH /api/v1/caregiver/care-plan-medications/c8537e4b-bb66-4e54-bc5c-167a974d8c29` returns **200**.

Request body:

<!-- capture: 012-caregiver-edit.json request.body -->
```json
{
  "expected_version": 2,
  "dose_amount": "2",
  "supervisor_confirmed": true
}
```

Response body:

<!-- capture: 012-caregiver-edit.json response.body -->
```json
{
  "medication": {
    "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
    "name": "Placeholder medicine A",
    "strength": "500 mg",
    "dose_amount": "2",
    "dose_unit": "tablet",
    "route": "oral",
    "reason": null,
    "prescribed_by": null,
    "note": null,
    "frequency": "twice_daily",
    "times_of_day": [
      "08:00",
      "20:00"
    ],
    "start_date": "2026-11-29",
    "end_date": null,
    "status": "active",
    "stopped_at": null
  },
  "plan_version": 3
}
```


**Stop by a non-nurse**: `POST /api/v1/caregiver/care-plan-medications/c8537e4b-bb66-4e54-bc5c-167a974d8c29/stop` returns **403**.

Request body:

<!-- capture: 013-caregiver-stop-refused.json request.body -->
```json
{
  "expected_version": 3
}
```

Response body:

<!-- capture: 013-caregiver-stop-refused.json response.body -->
```json
{
  "detail": {
    "code": "not_a_nurse",
    "message": "Only nurses can create or change a care plan."
  }
}
```

*Stopping stays nurse-only.*


**UX trap:** that `403` message says "Only nurses can create or change a care plan." Do not show it as is for a medicine; the app does not offer Stop.

**Stop by a nurse**: `POST /api/v1/caregiver/care-plan-medications/c8537e4b-bb66-4e54-bc5c-167a974d8c29/stop` returns **200**.

Request body:

<!-- capture: 014-nurse-stop.json request.body -->
```json
{
  "expected_version": 3
}
```

Response body:

<!-- capture: 014-nurse-stop.json response.body -->
```json
{
  "medication": {
    "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
    "name": "Placeholder medicine A",
    "strength": "500 mg",
    "dose_amount": "2",
    "dose_unit": "tablet",
    "route": "oral",
    "reason": null,
    "prescribed_by": null,
    "note": null,
    "frequency": "twice_daily",
    "times_of_day": [
      "08:00",
      "20:00"
    ],
    "start_date": "2026-11-29",
    "end_date": null,
    "status": "stopped",
    "stopped_at": "2026-11-29T22:39:13.520649"
  },
  "plan_version": 4
}
```


**Edit a stopped medicine**: `PATCH /api/v1/caregiver/care-plan-medications/c8537e4b-bb66-4e54-bc5c-167a974d8c29` returns **409**.

Request body:

<!-- capture: 015-edit-stopped-refused.json request.body -->
```json
{
  "expected_version": 4,
  "dose_amount": "3",
  "supervisor_confirmed": true
}
```

Response body:

<!-- capture: 015-edit-stopped-refused.json response.body -->
```json
{
  "detail": {
    "code": "medication_stopped",
    "message": "This medication was stopped. Record a new one instead of editing it."
  }
}
```


**Add by a nurse**: `POST /api/v1/caregiver/care-plans/e52697fe-f6dc-4107-b790-9a34845974ac/medications` returns **201**.

Request body:

<!-- capture: 016-nurse-add-no-liaison-needed.json request.body -->
```json
{
  "name": "Placeholder medicine B",
  "frequency": "once_daily",
  "start_date": "2026-11-29"
}
```

Response body:

<!-- capture: 016-nurse-add-no-liaison-needed.json response.body -->
```json
{
  "medication": {
    "id": "f01e91bc-094f-477d-8ddf-3db8c4057d78",
    "name": "Placeholder medicine B",
    "strength": null,
    "dose_amount": null,
    "dose_unit": null,
    "route": null,
    "reason": null,
    "prescribed_by": null,
    "note": null,
    "frequency": "once_daily",
    "times_of_day": [],
    "start_date": "2026-11-29",
    "end_date": null,
    "status": "active",
    "stopped_at": null
  },
  "plan_version": 5
}
```

*A nurse is not asked for `supervisor_confirmed`.*



Error strings the FE must handle (copied from the captures above): `supervisor_liaison_required` (**422**, the message shown above; show the tick and ask again), `not_a_nurse` (**403**), `medication_stopped` (**409**). A nurse or an admin is never asked for `supervisor_confirmed`; sending it as `true` is harmless, sending `false` or leaving it out as a non-nurse is the 422.

## 4. Admin console endpoints

Permission: the existing `careplans.read` (Clinical Reviewer and Super Admin). Any other admin: **403**.

**The medication record, AI check off (the default)**: `GET /api/v1/admin/care-plans/e52697fe-f6dc-4107-b790-9a34845974ac/medication-record` returns **200**.

Response body:

<!-- capture: 020-admin-record-ai-off.json response.body -->
```json
{
  "plan_id": "e52697fe-f6dc-4107-b790-9a34845974ac",
  "notice": "This is a record of what the prescriber ordered. Oakly does not check doses or interactions and does not remind anyone to give medicines. Follow the prescriber's instructions. For a question about a medicine, call the family doctor or the designated doctor.",
  "ai_check_enabled": false,
  "ai_check": null,
  "history": [
    {
      "id": "c1a42fd4-beb5-477e-8480-6d6b62534ba9",
      "medication_id": "f01e91bc-094f-477d-8ddf-3db8c4057d78",
      "action": "add",
      "actor": {
        "type": "caregiver",
        "id": "f6d2cd80-355c-437d-afaf-ea2c2c64610c",
        "name": "Placeholder Nurse Ngozi"
      },
      "supervisor_confirmed": null,
      "changed_fields": [
        "name",
        "strength",
        "dose_amount",
        "dose_unit",
        "route",
        "reason",
        "prescribed_by",
        "note",
        "frequency",
        "times_of_day",
        "start_date",
        "end_date"
      ],
      "before": null,
      "after": {
        "id": "f01e91bc-094f-477d-8ddf-3db8c4057d78",
        "name": "Placeholder medicine B",
        "strength": null,
        "dose_amount": null,
        "dose_unit": null,
        "route": null,
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "once_daily",
        "times_of_day": [],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "created_at": "2026-11-29T22:39:13.547492"
    },
    {
      "id": "7b94c5ec-57b0-4663-95db-bbf56cd0e713",
      "medication_id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
      "action": "stop",
      "actor": {
        "type": "caregiver",
        "id": "f6d2cd80-355c-437d-afaf-ea2c2c64610c",
        "name": "Placeholder Nurse Ngozi"
      },
      "supervisor_confirmed": null,
      "changed_fields": [
        "status"
      ],
      "before": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "after": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "stopped",
        "stopped_at": "2026-11-29T22:39:13.520649"
      },
      "created_at": "2026-11-29T22:39:13.522658"
    },
    {
      "id": "24ab832e-28da-4152-b31b-07ec568d89b6",
      "medication_id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
      "action": "update",
      "actor": {
        "type": "caregiver",
        "id": "3df70e1d-336a-4dd7-8c9f-0db4cd996c12",
        "name": "Placeholder Caregiver Chidi"
      },
      "supervisor_confirmed": true,
      "changed_fields": [
        "dose_amount"
      ],
      "before": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "1",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "after": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "created_at": "2026-11-29T22:39:13.502381"
    },
    {
      "id": "d8c107c8-40b1-4def-9b0c-4a16103ce1ac",
      "medication_id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
      "action": "add",
      "actor": {
        "type": "caregiver",
        "id": "3df70e1d-336a-4dd7-8c9f-0db4cd996c12",
        "name": "Placeholder Caregiver Chidi"
      },
      "supervisor_confirmed": true,
      "changed_fields": [
        "name",
        "strength",
        "dose_amount",
        "dose_unit",
        "route",
        "reason",
        "prescribed_by",
        "note",
        "frequency",
        "times_of_day",
        "start_date",
        "end_date"
      ],
      "before": null,
      "after": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "1",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "created_at": "2026-11-29T22:39:13.479206"
    }
  ]
}
```

*`MEDICATION_AI_CHECK_ENABLED` is off (the default): `ai_check_enabled` false, `ai_check` null.*


**The same call without the permission**: `GET /api/v1/admin/care-plans/e52697fe-f6dc-4107-b790-9a34845974ac/medication-record` returns **403**.

Response body:

<!-- capture: 022-admin-record-forbidden.json response.body -->
```json
{
  "detail": "Access denied. Missing permission: careplans.read"
}
```

*A role without `careplans.read`.*



**Audit consequence:** opening the plan (`GET /admin/care-plans/{id}`) and opening the medication record are each an audit-log entry. The console must not poll or refetch on focus (the Care plans page does neither).

The medicines list itself is `medications` on `GET /admin/care-plans/{id}` (unchanged shape: `MedicationOut`, active first then stopped); the record adds the notice, the history and the AI check. `history` is newest first, one row per write: `action` is `add`, `update` or `stop`; `before` is `null` on an add; `after` is the medicine as it stood after the write; `actor.type` is `caregiver` or `admin` (a nurse is a `caregiver`); `supervisor_confirmed` is `true` only when a non-nurse caregiver made the statement and `null` otherwise (**present-but-null, not absent**); `changed_fields` names fields only. Medicines recorded before this change have **no** history row. An erased client's rows keep the action, actor and time but `before` and `after` are `null`.

## 5. State and polling

No state machine. A medicine is `active` or `stopped`; stopped is final and cannot be edited (record a new one). No polling anywhere.

## 6. The AI check (advisory, off by default)

`MEDICATION_AI_CHECK_ENABLED` is **false** unless the owner switches it on. While off: `ai_check_enabled: false`, `ai_check: null`, nothing leaves the server. When on, after a medication save the server checks the plan's active medicines in the background (the save never waits and never fails because of it) and the admin record returns the latest result. The console must show the label with the findings and never present them as an instruction or block anything on them.

**The medication record, AI check on**: `GET /api/v1/admin/care-plans/e52697fe-f6dc-4107-b790-9a34845974ac/medication-record` returns **200**.

Response body:

<!-- capture: 021-admin-record-ai-on.json response.body -->
```json
{
  "plan_id": "e52697fe-f6dc-4107-b790-9a34845974ac",
  "notice": "This is a record of what the prescriber ordered. Oakly does not check doses or interactions and does not remind anyone to give medicines. Follow the prescriber's instructions. For a question about a medicine, call the family doctor or the designated doctor.",
  "ai_check_enabled": true,
  "ai_check": {
    "id": "5e71319b-1567-4ab6-ac16-a5080ef2cd9d",
    "status": "flagged",
    "provider": "gemini",
    "medication_count": 1,
    "findings": [
      {
        "kind": "interaction",
        "medications": [
          "Placeholder medicine A",
          "Placeholder medicine B"
        ],
        "text": "Placeholder finding: these two medicines may interact."
      }
    ],
    "label": "For clinician review. Automated and advisory: not a medical instruction, and it does not change any medicine.",
    "checked_at": "2026-11-29T22:39:13.702957"
  },
  "history": [
    {
      "id": "c1a42fd4-beb5-477e-8480-6d6b62534ba9",
      "medication_id": "f01e91bc-094f-477d-8ddf-3db8c4057d78",
      "action": "add",
      "actor": {
        "type": "caregiver",
        "id": "f6d2cd80-355c-437d-afaf-ea2c2c64610c",
        "name": "Placeholder Nurse Ngozi"
      },
      "supervisor_confirmed": null,
      "changed_fields": [
        "name",
        "strength",
        "dose_amount",
        "dose_unit",
        "route",
        "reason",
        "prescribed_by",
        "note",
        "frequency",
        "times_of_day",
        "start_date",
        "end_date"
      ],
      "before": null,
      "after": {
        "id": "f01e91bc-094f-477d-8ddf-3db8c4057d78",
        "name": "Placeholder medicine B",
        "strength": null,
        "dose_amount": null,
        "dose_unit": null,
        "route": null,
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "once_daily",
        "times_of_day": [],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "created_at": "2026-11-29T22:39:13.547492"
    },
    {
      "id": "7b94c5ec-57b0-4663-95db-bbf56cd0e713",
      "medication_id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
      "action": "stop",
      "actor": {
        "type": "caregiver",
        "id": "f6d2cd80-355c-437d-afaf-ea2c2c64610c",
        "name": "Placeholder Nurse Ngozi"
      },
      "supervisor_confirmed": null,
      "changed_fields": [
        "status"
      ],
      "before": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "after": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "stopped",
        "stopped_at": "2026-11-29T22:39:13.520649"
      },
      "created_at": "2026-11-29T22:39:13.522658"
    },
    {
      "id": "24ab832e-28da-4152-b31b-07ec568d89b6",
      "medication_id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
      "action": "update",
      "actor": {
        "type": "caregiver",
        "id": "3df70e1d-336a-4dd7-8c9f-0db4cd996c12",
        "name": "Placeholder Caregiver Chidi"
      },
      "supervisor_confirmed": true,
      "changed_fields": [
        "dose_amount"
      ],
      "before": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "1",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "after": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "2",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "created_at": "2026-11-29T22:39:13.502381"
    },
    {
      "id": "d8c107c8-40b1-4def-9b0c-4a16103ce1ac",
      "medication_id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
      "action": "add",
      "actor": {
        "type": "caregiver",
        "id": "3df70e1d-336a-4dd7-8c9f-0db4cd996c12",
        "name": "Placeholder Caregiver Chidi"
      },
      "supervisor_confirmed": true,
      "changed_fields": [
        "name",
        "strength",
        "dose_amount",
        "dose_unit",
        "route",
        "reason",
        "prescribed_by",
        "note",
        "frequency",
        "times_of_day",
        "start_date",
        "end_date"
      ],
      "before": null,
      "after": {
        "id": "c8537e4b-bb66-4e54-bc5c-167a974d8c29",
        "name": "Placeholder medicine A",
        "strength": "500 mg",
        "dose_amount": "1",
        "dose_unit": "tablet",
        "route": "oral",
        "reason": null,
        "prescribed_by": null,
        "note": null,
        "frequency": "twice_daily",
        "times_of_day": [
          "08:00",
          "20:00"
        ],
        "start_date": "2026-11-29",
        "end_date": null,
        "status": "active",
        "stopped_at": null
      },
      "created_at": "2026-11-29T22:39:13.479206"
    }
  ]
}
```

*Setting on. NOT LIVE: the finding comes from a stand-in provider (no outside AI service is called in a capture); the shape is the real one.*


**Not live:** the finding in this capture comes from a stand-in provider (the capture harness calls no outside AI service), so the *text* is a placeholder; the shape and the label are the server's. The caregiver app and the family never see these findings.

## 7. UX consequences to surface

1. The supervisor tick is a statement by the caregiver, **not** an approval; nothing verifies it. Word it as "I have spoken to...", not as "approved".
2. After a caregiver edits a medicine, the Clinical Reviewer sees the change, who made it and the before and after in the console. Tell the caregiver nothing more; there is no pending state.
3. Show the notice whenever the list is shown, including an empty list (the app and console do).
4. Do not turn `times_of_day` into alarms, "due" or "overdue" states. It is display text.

## 8. Verification table

| Behaviour | Verified |
|---|---|
| `capabilities` fields for a non-nurse | live (001) |
| Add without the statement: 422 `supervisor_liaison_required` | live (010) |
| Add and edit with the statement | live (011, 012) |
| Stop by a non-nurse: 403 `not_a_nurse`; by a nurse: 200 | live (013, 014) |
| Edit a stopped medicine: 409 `medication_stopped` | live (015) |
| A nurse adds without the statement | live (016) |
| Admin record: notice, history (both actors, before/after, supervisor flag), AI off | live (020) |
| Admin record without `careplans.read`: 403 | live (022) |
| Admin record with the AI check on | shape live, finding text from a stand-in (021) |
| A real AI model answering | **not exercised** (no outside call was made) |
| Patient cannot write a medicine | test only (`test_a_patient_cannot_write_a_medication`) |
| Erased client's history rows | test only (`test_erasure_wipes_revision_and_check_text_but_keeps_the_rows`) |
| `404` for a caregiver with no live visit | existing suite (`test_care_plans_b3_access.py`), not recaptured here |
| Rendering in the apps | Jest and vitest only; visual pass pending |
