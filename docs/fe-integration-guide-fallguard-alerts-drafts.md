# FE integration guide: patient app, FallGuard red-flag events, "Alert my carer", server drafts, result by id, submit `Idempotency-Key`

| | |
|---|---|
| **Backend work package** | branch `feature/fallguard-alerts-drafts` (migration `0045_fallguard_alerts_drafts`), on top of FallGuard v2.0 and consent ([guide](fe-integration-guide-patient-fallguard.md)) |
| **Audience** | `apps/patient` (FallGuard runner, Urgent screen, result and history). Nothing here is for the caregiver app, except that a carer **receives a push** (section 4.5). |
| **Base URL** | `http://127.0.0.1:8000` for the local run; every path below starts with `/api/v1/fallguard` |
| **Source of truth** | Every request body, response body, header, status code and error string below was **copied from a real response** captured by `scripts/capture_fallguard_alerts_drafts.py` against the running API (accounts registered through the endpoints, carers onboarded and approved through the admin endpoints, a scratch database migrated to head). The files are in [`docs/fe-captures/fallguard-alerts-drafts/`](fe-captures/fallguard-alerts-drafts/); each example names its file. Anything not exercised live is marked **[not live]**. |
| **Spec** | "Oakly FallGuard v2.0 Developer Handover Package", sections 6 (red flags, Urgent flow), 8 (API), 9 (data), 10 (drafts) and 17 (limits). |

## 0. How to read this guide

- **Examples are generated, not typed.** Every JSON block is rendered from the capture named in the comment above it by `poetry run python -m scripts.render_fe_guide docs/fe-integration-guide-fallguard-alerts-drafts.md docs/fe-captures/fallguard-alerts-drafts` (`--check` fails if the guide is stale).
- **Placeholders.** All data is fake: `example.com` emails, `Placeholder ...` names, `ExponentPushToken[placeholder-...]` device tokens. IDs and timestamps come from the local run.
- **Two things are local fakes.** The push provider (Expo) is a local receiver that records what the API sent, and the two bookings were inserted in the database (the booking endpoint needs a live Paystack account). No real push was sent, so **no phone has shown the carer notification** (section 4.5).
- Section 9 is the table of what is verified live and what is not.

## 1. What this adds, in the app's terms

| Feature | Endpoint | When the app calls it |
|---|---|---|
| Record that the red-flag outcome was shown | `POST /red-flag-events` | Every time the Urgent screen (or the prompt-attention banner) is shown, and again when the person acts. The offline queue sends it later. |
| Alert my carer | `POST /alert-carer` | The person taps "Alert my carer" on the Urgent screen. |
| Save and resume an unfinished assessment | `PUT` / `GET` / `DELETE /draft` | Autosave after every answer; on opening FallGuard; when the person starts over. |
| Reopen a stored result | `GET /assessments/{id}/result` | A tap on a row in history. |
| Safe retry of Submit | `Idempotency-Key` header on `POST /submit` | Every submit. |

## 2. Conventions and traps

- **Errors are `{"detail": {"code", "message", "fields?"}}`.** Switch on `detail.code`, never on the message. **Trap:** a malformed body is FastAPI's own 422 where `detail` is a **list** (capture `032`). Handle both shapes.
- **Timestamps are UTC without a `Z`** (`"2026-12-01T16:02:37.509853"`). The same on every FallGuard endpoint. Parse them as UTC, not as local time. When you **send** `occurred_at` a trailing `Z` is accepted.
- **Replay markers differ by endpoint.** `POST /red-flag-events` and `POST /alert-carer` return `"replayed": true|false` in the body. `POST /submit` returns the plain assessment and signals a replay only with the response header `Idempotent-Replay: true` (capture `041`).
- **Status codes of a retry.** A new red-flag event is **201**, a retried one **200**. A new alert and a replayed alert are both **200**. A submit and a replayed submit are both **200**.
- **`DELETE /draft` is 204 with no body.** Do not call `.json()` on it.
- **`Idempotency-Key`** is 8 to 128 characters from `A-Z a-z 0-9 _ . : -`. A key outside that is a **422** `fallguard_invalid_idempotency_key` (never silently ignored). For a red-flag event it must be a **UUID** (it is the same thing as `client_event_id`); the body field wins when both are sent.
- **Roles.** Patients only. A caregiver token is **403** and no token **401** on every route here.

## 3. Red-flag events: `POST /red-flag-events`

The phone evaluates R1 to R7 itself (offline, SR-1). This endpoint **records** what was shown; it never changes what the person sees. The server works out `urgent` and `prompt_attention` from `triggered` (and `c5`), using the same rule as the scoring library, so a client cannot record a lower outcome than the items it names. It needs **no consent** and has **no rate limit** (PDF section 17).

Body: `triggered` (the R-items answered yes; empty only for the help button), `c5` (0, 1 or 9, only to decide R1; **not stored**), `action` (`CALL_TAPPED`, `CARER_ALERTED` or `DISMISSED`, optional), `occurred_at` (the phone's time of the display; believed only when plausible, else the server's time is used), `on_demand` (true for "I need help now"), `client_event_id` (a UUID minted once per display, reused on every retry).

**What is stored:** item ids, the two booleans, the action, two times. Never an answer, free text or the date of birth.

### 3.1 An Urgent display

<!-- capture: 003-p-redflag-urgent.json request.body -->
```json
{
  "triggered": [
    "R3",
    "R2"
  ],
  "action": "CALL_TAPPED",
  "client_event_id": "172b9051-66bd-423b-a765-c00d1f74ed57",
  "occurred_at": "2026-12-01T16:12:11.108894Z"
}
```

<!-- capture: 003-p-redflag-urgent.json response.body -->
```json
{
  "id": "ca584176-c953-4cf2-9bab-0295007cbb65",
  "client_event_id": "172b9051-66bd-423b-a765-c00d1f74ed57",
  "triggered": [
    "R2",
    "R3"
  ],
  "urgent": true,
  "prompt_attention": false,
  "action": "CALL_TAPPED",
  "occurred_at": "2026-12-01T16:12:11.108894",
  "recorded_at": "2026-12-01T16:14:11.115238",
  "replayed": false
}
```

`triggered` comes back in R-order whatever order it was sent in. `occurred_at` is the phone's time (it was plausible); `recorded_at` is the server's.

### 3.2 A retry from the offline queue

<!-- capture: 004-p-redflag-urgent-retry.json observed -->
```json
{
  "request": {
    "method": "POST",
    "path": "/api/v1/fallguard/red-flag-events",
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": {
      "triggered": [
        "R3",
        "R2"
      ],
      "action": "CALL_TAPPED",
      "client_event_id": "172b9051-66bd-423b-a765-c00d1f74ed57"
    }
  },
  "response": {
    "status_code": 200,
    "headers": {
      "content-type": "application/json"
    },
    "body": {
      "id": "ca584176-c953-4cf2-9bab-0295007cbb65",
      "client_event_id": "172b9051-66bd-423b-a765-c00d1f74ed57",
      "triggered": [
        "R2",
        "R3"
      ],
      "urgent": true,
      "prompt_attention": false,
      "action": "CALL_TAPPED",
      "occurred_at": "2026-12-01T16:12:11.108894",
      "recorded_at": "2026-12-01T16:14:11.115238",
      "replayed": true
    }
  }
}
```

**200** and `replayed: true`. Treat 200 and 201 alike: the event is stored. The same `client_event_id` for a **different** event is a 409:

<!-- capture: 005-p-redflag-reused-id.json response.body -->
```json
{
  "detail": {
    "code": "idempotency_key_reused",
    "message": "This event id was already used for a different event. Use a new id."
  }
}
```

### 3.3 The three outcomes

<!-- capture: 006-p-redflag-r1-prompt-attention.json response.body keys=triggered,urgent,prompt_attention,action -->
```json
{
  "triggered": [
    "R1"
  ],
  "urgent": false,
  "prompt_attention": true,
  "action": "DISMISSED"
}
```

R1 yes with `c5: 0` is **not** urgent (`prompt_attention` true). With `c5` unanswered (next capture) or 1 or 9 it **is** urgent:

<!-- capture: 007-p-redflag-r1-unanswered-c5.json response.body keys=triggered,urgent,prompt_attention -->
```json
{
  "triggered": [
    "R1"
  ],
  "urgent": true,
  "prompt_attention": false
}
```

The "I need help now" button opens the Urgent screen with no item yes. Send `on_demand: true` and an empty `triggered`:

<!-- capture: 008-p-redflag-help-button.json response.body keys=triggered,urgent,prompt_attention -->
```json
{
  "triggered": [],
  "urgent": true,
  "prompt_attention": false
}
```

### 3.4 Errors

| Capture | Status | `detail.code` |
|---|---|---|
| `010` empty `triggered` without `on_demand` | 422 | `fallguard_red_flag_event_empty` |
| `011` an id that is not R1 to R7 (also a repeated id) | 422 | `INVALID_RED_FLAG` |
| `012` unknown `action` | 422 | `fallguard_invalid_action` |
| `013` `c5` not 0, 1 or 9 | 422 | `INVALID_ANSWER` |
| `014` bad `Idempotency-Key` | 422 | `fallguard_invalid_idempotency_key` |
| `005` `client_event_id` reused for a different event | 409 | `idempotency_key_reused` |

<!-- capture: 010-p-redflag-empty.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_red_flag_event_empty",
    "message": "Nothing to record: no red-flag item was yes.",
    "fields": {
      "triggered": "empty"
    }
  }
}
```

<!-- capture: 013-p-redflag-bad-c5.json response.body -->
```json
{
  "detail": {
    "code": "INVALID_ANSWER",
    "message": "That answer is not one of the choices for the question.",
    "fields": {
      "c5": "INVALID_ANSWER"
    }
  }
}
```

A boolean `c5` (`true`) is refused by the schema before the service runs, so it is the list-shaped 422 of section 2. **[not live]** (asserted in `app/tests/test_fallguard_red_flag_events.py`).

## 4. Alert my carer: `POST /alert-carer`

Sends **one generic push** to the carer(s) on the patient's **current** booking (on the way, in progress, or accepted with its window covering now) or, when there is none, on their **next** booking (accepted, starting within **48 hours**; all bookings that share that earliest start). **Nobody else is ever told**: no family member, no emergency contact, no admin.

Body (optional): `red_flag_event_id` (the event this alert belongs to; an audit link only). Header (recommended): `Idempotency-Key`.

### 4.1 The consent guard (SHARING)

The alert needs an **active SHARING consent at the current text version**, checked on the server before anything is looked up or sent.

<!-- capture: 022-p-alert-without-any-consent.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_consent_required",
    "message": "Sharing needs your agreement first.",
    "fields": {
      "consent_type": "SHARING",
      "reason": "missing",
      "text_version": "consent-v0.1-draft"
    }
  }
}
```

SERVICE consent alone does not open it: `fields.consent_type` is `SHARING`. `fields.reason` is `missing`, `withdrawn` or `outdated`.

<!-- capture: 024-p-alert-service-consent-only.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_consent_required",
    "message": "Sharing needs your agreement first.",
    "fields": {
      "consent_type": "SHARING",
      "reason": "missing",
      "text_version": "consent-v0.1-draft"
    }
  }
}
```

**The app's job:** on this 403, show the sharing consent prompt (the SHARING item of `GET /consents`, exactly as sent), `POST /consents` with `{"decisions": [{"consent_type": "SHARING", "granted": true}], "text_version": <the version from GET /consents>}`, then send the alert again. If the person says no, do not send; offer the emergency number and their own contact.

<!-- capture: 051-p-consents-grant-sharing.json request.body -->
```json
{
  "decisions": [
    {
      "consent_type": "SHARING",
      "granted": true
    }
  ],
  "text_version": "consent-v0.1-draft"
}
```

After a withdrawal the same 403 comes back with `reason: "withdrawn"`:

<!-- capture: 067-p-alert-after-withdrawal.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_consent_required",
    "message": "Sharing needs your agreement first.",
    "fields": {
      "consent_type": "SHARING",
      "reason": "withdrawn",
      "text_version": "consent-v0.1-draft"
    }
  }
}
```

### 4.2 No carer to tell: 409

<!-- capture: 052-p-alert-no-carer.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_no_carer_booking",
    "message": "You have no carer booked for now or the next two days. Call the emergency number, or someone you trust."
  }
}
```

SHARING is on, but the patient has no booking with a carer that is current or starts within 48 hours. Nothing was sent. **Show `detail.message` and keep the emergency number and the person's own contact on screen.** A booking made for a relative is not the patient's own visit and does not count.

### 4.3 Sent

<!-- capture: 054-p-alert-sent.json request.body -->
```json
{
  "red_flag_event_id": "a53228e1-92c2-4be9-b8b1-7ed3ee0a7942"
}
```

<!-- capture: 054-p-alert-sent.json response.body -->
```json
{
  "id": "44b1efe7-ab80-43e0-bc5f-19ed16f6dba8",
  "status": "SENT",
  "carers_notified": 1,
  "delivered": true,
  "requested_at": "2026-12-01T16:14:11.505823",
  "replayed": false
}
```

`delivered: true` means the push provider **accepted** the message for at least one of the carer's devices. It does not mean the carer has seen it. `carers_notified` counts people, not devices. Say "We've alerted your carer", never "your carer is on the way".

The same key again returns the **same alert** with `replayed: true` and sends nothing:

<!-- capture: 056-p-alert-replay.json response.body -->
```json
{
  "id": "44b1efe7-ab80-43e0-bc5f-19ed16f6dba8",
  "status": "SENT",
  "carers_notified": 1,
  "delivered": true,
  "requested_at": "2026-12-01T16:14:11.505823",
  "replayed": true
}
```

### 4.4 Rate limit: one alert per 5 minutes

<!-- capture: 057-p-alert-rate-limited.json observed -->
```json
{
  "request": {
    "method": "POST",
    "path": "/api/v1/fallguard/alert-carer",
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": null
  },
  "response": {
    "status_code": 429,
    "headers": {
      "retry-after": "300",
      "content-type": "application/json"
    },
    "body": {
      "detail": {
        "code": "fallguard_alert_rate_limited",
        "message": "Your carer was alerted a moment ago. Please wait before sending another.",
        "fields": {
          "retry_after_seconds": 300
        }
      }
    }
  }
}
```

**429**. `detail.fields.retry_after_seconds` (an integer, also the `Retry-After` header) says how long to wait. Show "Your carer was alerted a moment ago" and **keep the emergency number visible**. There is also a cap of 12 attempts of any outcome per hour per patient: the same 429 with `retry_after_seconds` 3600 **[not live]** (asserted in `app/tests/test_fallguard_carer_alert.py`).

### 4.5 Not delivered: 502, and what the carer receives

<!-- capture: 060-p2-alert-not-delivered.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_alert_not_delivered",
    "message": "We could not reach your carer. Call them, or call the emergency number."
  }
}
```

Carers were found, but the push provider accepted nothing (the carer has no device registered, or the device token is dead, as here). **This is not a success.** Tell the person **"We could not reach your carer. Call them, or call the emergency number."** and show the call buttons. A 502 does **not** use up the 5-minute allowance, so "Try again" is allowed.

What the carer's phone is sent, exactly (the fake push receiver's record of what the API posted):

<!-- capture: 055-expo-received-by-the-fake.json request.body -->
```json
[
  {
    "to": "ExponentPushToken[placeholder-live-1423cd]",
    "title": "Oakly",
    "body": "Please check on Placeholder now.",
    "data": {
      "type": "check_in_request",
      "booking_id": "323056c5-f1da-4c3f-9581-78b746fa5fb4"
    },
    "sound": "default",
    "priority": "high"
  }
]
```

The text is fixed: `Please check on <first name> now.` (PDF Appendix C `carer.alert`), title `Oakly`. No FallGuard, no reason, no tier, no health detail. `data.type` is `check_in_request` and `data.booking_id` is the booking the carer is on. **The caregiver app does not yet route a tap on this push to any screen (a follow-up).**

### 4.6 Other errors

| Capture | Status | `detail.code` |
|---|---|---|
| `061` bad `Idempotency-Key` | 422 | `fallguard_invalid_idempotency_key` |
| `062` unknown `red_flag_event_id` | 404 | `fallguard_red_flag_event_not_found` |
| `063` another patient's event id | 404 | `fallguard_red_flag_event_not_found` |

### 4.7 The audit record

Every alert that passed the consent check leaves one append-only row (who was told, how many devices accepted, when). It holds ids and counts only. The app cannot read it.

<!-- capture: 058-db-audit-record-of-the-alert.json response.body -->
```json
[
  {
    "outcome": "SENT",
    "delivered_count": 1,
    "bookings": 1,
    "recipients": 1,
    "linked_to_red_flag_event": true,
    "has_idempotency_key": true
  }
]
```

## 5. Server drafts: `PUT` / `GET` / `DELETE /draft`

One draft per patient, saved **after every answer**, readable on any phone. The app still keeps its own local copy for offline use; the server copy is how a reinstall or a new phone resumes. **Each save replaces the whole draft** (send everything every time; there is no merge).

The body mirrors the runner's state: `answers` (every answer so far, **red-flag items included** as `true`/`false`), `date_of_birth`, `step` (where the person is, in the app's own names: `dob`, `item:A5`, `redflags`, `review`; up to 24 characters of letters, digits and `_ . : -`), `trail` (the steps already passed, so Back works), and `questionnaire_version` (from `GET /config`).

### 5.1 Save and read

<!-- capture: 025-p-draft-put.json request.body -->
```json
{
  "questionnaire_version": "2.0.0",
  "date_of_birth": "1946-05-20",
  "answers": [
    {
      "question_id": "A1",
      "answer": 1
    },
    {
      "question_id": "A7",
      "answer": 1
    },
    {
      "question_id": "R1",
      "answer": true
    },
    {
      "question_id": "B8",
      "answer": [
        "DIABETES"
      ]
    }
  ],
  "step": "item:A5",
  "trail": [
    "dob",
    "item:A1",
    "item:A2",
    "item:A3",
    "item:A4"
  ]
}
```

<!-- capture: 026-p-draft-get.json response.body -->
```json
{
  "questionnaire_version": "2.0.0",
  "compatible": true,
  "date_of_birth": "1946-05-20",
  "answers": [
    {
      "question_id": "A1",
      "answer": 1
    },
    {
      "question_id": "A7",
      "answer": 1
    },
    {
      "question_id": "R1",
      "answer": true
    },
    {
      "question_id": "B8",
      "answer": [
        "DIABETES"
      ]
    }
  ],
  "step": "item:A5",
  "trail": [
    "dob",
    "item:A1",
    "item:A2",
    "item:A3",
    "item:A4"
  ],
  "updated_at": "2026-12-01T16:14:11.287888",
  "expires_at": "2026-12-31T16:14:11.287888"
}
```

- `compatible: false` means the draft was made under another questionnaire **major** version. **Drop it** (call `DELETE /draft`) and start fresh.
- It **expires 30 days after the last save**. After that `GET` is a 404 and the answers are deleted.
- The draft is deleted automatically when a submit stores a result (section 7). A failed submit keeps it.

### 5.2 Nothing saved: 404

<!-- capture: 018-p-draft-get-empty.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_no_draft",
    "message": "There is no saved assessment."
  }
}
```

A 404 here is normal, not an error to show. Another patient's draft is never visible: the same 404 (capture `033`).

### 5.3 Saving needs the SERVICE consent

<!-- capture: 019-p-draft-put-without-consent.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_consent_required",
    "message": "This needs your agreement first.",
    "fields": {
      "consent_type": "SERVICE",
      "reason": "missing",
      "text_version": "consent-v0.1-draft"
    }
  }
}
```

A draft holds health answers, so saving needs consent (the same 403 as submit). **Reading and discarding never need a consent.** The app should keep drafting locally and send the person to the consent screen as it already does for submit.

### 5.4 Discard

<!-- capture: 036-p-draft-discard.json observed -->
```json
{
  "request": {
    "method": "DELETE",
    "path": "/api/v1/fallguard/draft",
    "auth": "Bearer <ACCESS_TOKEN_JWT>",
    "body": null
  },
  "response": {
    "status_code": 204,
    "headers": {},
    "body": ""
  }
}
```

**204, no body**, and 204 again when there is nothing to delete (capture `037`). Never refused.

### 5.5 Refusals (422)

| Capture | `detail.code` | `detail.fields` |
|---|---|---|
| `028` an item that is not asked (B1 is worked out from the date of birth) | `fallguard_invalid_draft` | `question_id: B1` |
| `029` red-flag answer that is not a boolean | `fallguard_invalid_draft` | `question_id: R2` |
| `030` `step` with spaces or symbols | `fallguard_invalid_draft` | `step: invalid` |
| `031` empty `questionnaire_version` | `fallguard_invalid_draft` | `questionnaire_version: invalid` |
| `032` malformed body | (FastAPI list) | |

<!-- capture: 029-p-draft-invalid-red-flag.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_invalid_draft",
    "message": "A red-flag answer is true or false.",
    "fields": {
      "question_id": "R2"
    }
  }
}
```

Limits (not captured; asserted in `app/tests/test_fallguard_drafts.py`): at most 60 answers, 120 trail steps, an answer text of at most 500 characters, a future date of birth refused. **[not live]**

## 6. Reopen a result: `GET /assessments/{assessment_id}/result`

<!-- capture: 045-p-result-by-id.json response.body keys=id,total_score,created_at,questionnaire_version,algorithm_version,content_version -->
```json
{
  "id": "f521698a-e5e3-406d-93d7-60eaecec2c76",
  "total_score": 18,
  "created_at": "2026-12-01T16:14:11.377481",
  "questionnaire_version": "2.0.0",
  "algorithm_version": "2.0.0",
  "content_version": "2.0.0"
}
```

The body is **exactly the submit response** (the same fields as a row of `GET /history`), so the result screen can render it with the code it already has. Only the patient's own results: another patient's id and an unknown id give the **same** 404 (no hint that it exists):

<!-- capture: 046-p2-result-other-patient.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_assessment_not_found",
    "message": "That assessment was not found."
  }
}
```

A malformed id is a 422 (list-shaped, capture `048`). No consent is needed to read your own result.

## 7. `Idempotency-Key` on `POST /submit`

Send a **new key per assessment** (mint it when the person taps Submit and reuse it on every automatic retry). A retry returns the **first result** and stores nothing more.

<!-- capture: 040-p-submit-with-key.json request.body keys=date_of_birth -->
```json
{
  "date_of_birth": "1946-05-20"
}
```

First send: 200 and a new result. The retry (a dropped response, a double tap) is also 200, with the same body and the header `Idempotent-Replay: true`:

<!-- capture: 041-p-submit-retry-same-key.json response.headers -->
```json
{
  "content-type": "application/json",
  "idempotent-replay": "true"
}
```

The same key with **different answers** is refused:

<!-- capture: 042-p-submit-key-reused.json response.body -->
```json
{
  "detail": {
    "code": "idempotency_key_reused",
    "message": "This Idempotency-Key was already used for a different assessment. Use a new key."
  }
}
```

A malformed key:

<!-- capture: 043-p-submit-malformed-key.json response.body -->
```json
{
  "detail": {
    "code": "fallguard_invalid_idempotency_key",
    "message": "The Idempotency-Key must be 8 to 128 letters, digits or - _ . : characters.",
    "fields": {
      "Idempotency-Key": "invalid"
    }
  }
}
```

- A replay is decided **before** the consent, rate-limit and scoring checks: a retry of a submit that already succeeded is just read back, even if consent was withdrawn meanwhile or the hourly limit is reached. (Asserted in `app/tests/test_fallguard_result_and_idempotency.py`; not captured.) **[not live]**
- Without a key every submit is a new result (as before). **Always send one.**
- After a successful submit the draft is gone (capture `044` is the 404).

## 8. UX consequences the app must surface

1. **"Alert my carer" is only offered where a sharing consent could exist.** Show it on the Urgent screen as the PDF says, but on a `403 fallguard_consent_required` (SHARING) **ask for the sharing consent in place**, then retry. Never send without it, and never remember "yes" on the phone: the server decides.
2. **Never tell the person their carer was alerted unless the response was a 200 with `delivered: true`.** A 502 means "could not reach your carer", a 409 means "you have no carer booked", a 429 means "already alerted a moment ago". In all three, the emergency call button stays on screen.
3. **The alert does not call 112 and does not replace it.** The Urgent screen's first action stays "Call emergency number".
4. **The alert reaches only the carers on the current or next booking.** Say so in the consent text ("your booked carer"), not "family" or "your contacts".
5. **Record the red-flag event on every Urgent display**, offline included (queue it with a `client_event_id`, send it when online, treat 200 and 201 as done). Send the action when the person taps a button (`CALL_TAPPED`, `CARER_ALERTED`, `DISMISSED`).
6. **Do not put health detail in anything you send.** `triggered` is item ids only; `c5` only to decide R1.
7. **Drafts: keep the local autosave, and treat the server copy as the way to resume elsewhere.** On opening FallGuard, `GET /draft`; offer "Continue where you left off" only when `compatible` is true; on "Start again" call `DELETE /draft`.
8. **Withdrawing the SERVICE consent does not delete a draft; the person can still read and discard it.** Offer "Delete my saved answers" next to the withdraw action.
9. **A draft you cannot save (403) must not lose the answers**: keep them on the phone.
10. **Submit with a key, and disable the button while it is in flight anyway.**

## 9. Verification table

| Behaviour | Verified live? | Evidence / reason |
|---|---|---|
| Red-flag event: urgent, retry (200 `replayed`), reused id (409), R1 outcomes, help button, header key | **Yes** | 003 to 009, 017 |
| Red-flag event refusals (empty, unknown item, bad action, bad `c5`, bad header key), 403 carer, 401 | **Yes** | 010 to 016 |
| Boolean `c5` refused | No | schema 422, asserted in the unit tests |
| Alert: consent guard (none, SERVICE only, withdrawn), no carer (409), sent, replay, rate limit (429 + `Retry-After`) | **Yes** | 022, 024, 052, 054, 056, 057, 067 |
| Alert: not delivered (502, dead device token) | **Yes** (fake push provider) | 060 |
| Alert: exactly one push for the sent alert and its replay; push body has no health detail | **Yes** (fake push provider) | 055 and the script's own assertion |
| Alert: the audit row | **Yes** (direct table read) | 058 |
| Alert: current booking vs next booking selection, 48 h horizon, relative's visit ignored, suspended carer, two carers, hourly cap, concurrent taps, append-only record | No (**unit tests only**) | `app/tests/test_fallguard_carer_alert.py` |
| A real phone showing the carer notification | **No** | no device; the caregiver app does not route this push yet |
| Draft: save, read, replace, discard, discard again, 404s, other patient, refusals, 403 without consent | **Yes** | 018 to 038 |
| Draft: 30-day expiry and the purge job, size limits, incompatible version, erasure | No (**unit tests only**) | `app/tests/test_fallguard_drafts.py` |
| Result by id, other patient 404, unknown 404, bad id 422, 403, 401 | **Yes** | 045 to 050 |
| Submit key: first, replay (header), reused (409), malformed (422), draft replaced | **Yes** | 039 to 044 |
| Submit key: replay after consent withdrawn or rate limit; two concurrent retries | No (**unit tests only**) | `app/tests/test_fallguard_result_and_idempotency.py` |
