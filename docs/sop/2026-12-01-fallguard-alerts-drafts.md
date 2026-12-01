# SOP: FallGuard red-flag events, "Alert my carer", server drafts, result by id and submit `Idempotency-Key`

| | |
|---|---|
| **What shipped** | Five follow-ups the patient app was waiting on: `POST /fallguard/red-flag-events` (the record of R1 to R7 outcomes), `POST /fallguard/alert-carer` ("Alert my carer", guarded by an active SHARING consent), server drafts (`PUT`, `GET`, `DELETE /fallguard/draft`), `GET /fallguard/assessments/{id}/result`, and an `Idempotency-Key` header on `POST /fallguard/submit`. Migration `0045_fallguard_alerts_drafts`. Branch `feature/fallguard-alerts-drafts`, PR: see the branch. FE guide: [fe-integration-guide-fallguard-alerts-drafts.md](../fe-integration-guide-fallguard-alerts-drafts.md) (live captures). |
| **Why** | The handover PDF (sections 6, 8, 10, 17) needs them and the consent SOP queued them: the Urgent screen must record what was shown and let the person tell their carer (SR-1 flow); an unfinished assessment must survive a new phone; a result must be reopenable; a double tap on Submit must not store two results. |
| **Verification** | 93 new tests in `test_fallguard_alerts_migration.py`, `test_fallguard_red_flag_events.py`, `test_fallguard_carer_alert.py`, `test_fallguard_drafts.py`, `test_fallguard_result_and_idempotency.py` (including two real-thread races: two alert taps, two submit retries), plus the existing FallGuard, consent, erasure and worker tests. Live captures against a running API on a scratch database of the central Postgres, with a local fake push provider: `docs/fe-captures/fallguard-alerts-drafts/` (67 files). The Opus review and its fixes are in "Review" below. |

## The rules (each is a constant or one function)

| Rule | Decision | Where |
|---|---|---|
| **Who "Alert my carer" tells** | Only the carers on the patient's **current** booking (en route, in progress, or accepted with its window covering now) or, if none, their **next** booking (accepted, starting within **48 h**, all bookings sharing that earliest start). The booking must be the patient's own (`care_recipient_id` empty or the patient's own `self` recipient row), the carer approved and the account active. **Nobody else**: no family, no emergency contact, no admin. | `fallguard_carer_alert.carer_bookings`, `carer_user_ids` |
| **The SHARING guard** | `FallGuardConsentService.require(patient_id, "SHARING")` is the FIRST statement of `CarerAlertService.alert`, before the red-flag event, the carers or the rate limit are looked at, so no route can skip it. Missing, withdrawn and outdated are 403 `fallguard_consent_required` with `fields.consent_type = SHARING`. A test calls the service directly. | `fallguard_carer_alert.CarerAlertService.alert` |
| **The message** | Fixed and generic: title `Oakly`, body `Please check on <first name> now.` (PDF Appendix C `carer.alert`); data `{type: check_in_request, booking_id}`. No FallGuard, no tier, no reason, no surname. A test scans the push for health words. | `fallguard_carer_alert.ALERT_MESSAGE` |
| **Rate limit** | One `SENT` alert per patient per `FALLGUARD_CARER_ALERT_MIN_INTERVAL_MINUTES` (5, the PDF's `carer_alert.min_interval_minutes`) plus at most `FALLGUARD_CARER_ALERT_MAX_ATTEMPTS_PER_HOUR` (12) attempts of any outcome. 429 `fallguard_alert_rate_limited` with `fields.retry_after_seconds` and a `Retry-After` header. A per-patient Postgres advisory lock (held to the commit of the record) makes two taps run one after the other. | `_check_limits`, `_lock` |
| **An honest answer** | The push is asked inline. Accepted by the provider: `SENT` (200, `delivered: true`). Carers found but nothing accepted (no device, dead token, provider down): `NOT_DELIVERED`, **502** `fallguard_alert_not_delivered`, and it does NOT use up the 5-minute allowance (the person must be able to try again). No carer: `NO_CARER`, **409** `fallguard_no_carer_booking`. | `CarerAlertService.alert` |
| **Audit** | Every alert that passes the consent check writes one row of `fg_carer_alert` (outcome, booking ids, recipient user ids, devices accepted, time, the optional red-flag event and idempotency key). **Append-only** (a database trigger and an ORM guard refuse UPDATE and DELETE). Ids and counts only. The log line carries counts, never a name or an id. | `FallGuardCarerAlert`, migration |
| **Idempotent alert** | Same `Idempotency-Key` as a `SENT` alert: 200, `replayed: true`, nothing sent. (A `NO_CARER` or `NOT_DELIVERED` row never blocks a retry.) | partial unique index `uq_fg_carer_alert_idempotency` |
| **Red-flag events** | The server derives `urgent` / `prompt_attention` with the reference library's `evaluate_red_flags` (a client cannot record a lower outcome); `c5` is used and dropped. Stores item ids, two booleans, the action, `occurred_at` (the phone's time only when plausible) and `recorded_at` (the server's). No consent, no rate limit (PDF section 17). `client_event_id` makes the offline queue's retry harmless (201 new, 200 replay, 409 reused for a different event). `on_demand` is the help button (no item yes, urgent). | `fallguard_red_flags.record_event` |
| **Drafts** | One per patient (unique `patient_id`), the whole draft replaced by each save, sealed with Fernet (`draft_encrypted`, added to `scripts/reencrypt_health_data.py`). Saving needs the SERVICE consent; reading and discarding never do. Expires **30 days after the last save** (`FALLGUARD_DRAFT_EXPIRY_DAYS`): a read after that is 404 and deletes the row; the daily `fallguard_draft_purge_job` (02:17 UTC) deletes the rest. Deleted in the same transaction as the submit that stores a result, and by account erasure. A draft under another questionnaire major version reads `compatible: false`. Shape and size are validated (known ids, B1 refused, red flags boolean, 60 answers, 500-character texts); the answers themselves are only judged at submit. | `fallguard_drafts.py` |
| **Result by id** | Own results only; another patient's id and an unknown id give the identical 404 `fallguard_assessment_not_found`. Same body as the submit response. No consent needed to read your own data. | `FallGuardService.get_patient_assessment` |
| **Submit `Idempotency-Key`** | 8 to 128 characters (`A-Za-z0-9_.:-`); a malformed key is 422, never ignored. Stored on the assessment with a SHA-256 of the request (answers sorted, date of birth; `score` ignored). Same key and body: the first result, 200, header `Idempotent-Replay: true`. Same key, different body: 409 `idempotency_key_reused`. The replay is decided BEFORE the consent, rate-limit and scoring checks (it only reads back the person's own record). A race between two first sends is settled by the partial unique index. | `FallGuardService.submit_assessment`, `request_hash` |

## Review

One read-only Opus review of the diff (code only). Two real findings, both fixed with tests: (1) **a carer of a relative's visit would have been alerted**: app bookings leave `care_recipient_id` empty and say who the visit is for in `booking_for`, so the recipient query now also requires `booking_for` = "myself" (the care-plan rule `is_self_booking`); (2) two first saves of a draft at the same moment could return a 500 (unique index): the second save now retries as an update. The review found no consent bypass, IDOR, lock or logging problem. The automated security review earlier flagged the advisory lock being released by the push service's commit: fixed by giving the push its own session.

## How, and what was rejected

| Decision | Why / alternative rejected |
|---|---|
| One migration with all three tables and the two columns. | Four of the five features share the SHARING/consent and idempotency design, and one revision keeps the chain simple. |
| Recipients are chosen from the patient's own bookings, not from `care_relationships`, `patient_family_members` or the emergency contact. | The owner's brief: carers on the current or next booking, nobody else. A family member would need verification and consent the system does not hold for app-only patients (see the care-alerts SOP, question 1). |
| The 48 h horizon for "next". | **Ours, not the owner's** (open question 1): a carer booked three weeks out is not someone to ask to "check on" a person now, and the alert would read as sent while nobody sees it for days. A setting, `FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS`. |
| The push goes out inline, on its own database session. | The answer must be true (502 when nothing was accepted). The push service prunes dead device tokens with a commit; on the caller's session that commit would release the advisory lock before the record is written (found by the automated security review, fixed). |
| Rejected: a pending ledger row updated after the push. | The table is append-only on purpose (audit); holding the lock to one insert is simpler and equally safe. A crash between the push and the insert would allow one extra alert, never a missing one. |
| Drafts are one singleton resource (`/draft`), not the PDF's `POST /assessments` + `PUT /assessments/{id}/answers`. | A patient has at most one unfinished assessment; no id to track, and "Continue where you left off" is one GET. The PDF's creator/subject roles (family, nurse starting for a client) are not built. |
| Expired drafts are deleted, not marked `ABANDONED`. | An unfinished health record nobody asked us to keep has no reason to stay; the status carries nothing the app needs. |
| Rejected: a client-supplied `urgent` on the event. | It would let a bug or a tampered client record a lower outcome; deriving it costs one library call. |
| `c5` in the event body. | Needed only to decide R1 alone; used and dropped, never stored. |

## What's involved

- Migration `app/alembic/versions/0045_fallguard_alerts_drafts.py` (on `0044_care_package_slots`, the develop head when this was opened; **re-point `down_revision` if another migration merges first**, the tests assert `down_revision` and `len(get_heads()) == 1`, never "is the head").
- Models `app/db/models/fallguard.py` (`FallGuardRedFlagEvent`, `FallGuardDraft`, `FallGuardCarerAlert`, two columns on `FallGuardAssessment`), `app/db/models/__init__.py`.
- Services `fallguard_errors.py` (the shared refusal and the key parser; `FallGuardSubmissionError` moved here and is re-exported from `fallguard.py`), `fallguard_red_flags.py`, `fallguard_carer_alert.py`, `fallguard_drafts.py`, `fallguard.py` (submit key, draft delete, `get_patient_assessment`), `account_erasure.py` (draft deleted).
- API `app/api/v1/endpoints/fallguard.py`, `app/schemas/fallguard.py`; worker `app/worker.py` (`fallguard_draft_purge_job`, cron once a day) and `test_worker.py`.
- Settings (`app/core/config.py`, `.env.example`, `deploy/env.example`): `FALLGUARD_CARER_ALERT_MIN_INTERVAL_MINUTES` 5, `FALLGUARD_CARER_ALERT_MAX_ATTEMPTS_PER_HOUR` 12, `FALLGUARD_CARER_ALERT_NEXT_BOOKING_HORIZON_HOURS` 48, `FALLGUARD_DRAFT_EXPIRY_DAYS` 30.
- `scripts/reencrypt_health_data.py` (the draft column), `scripts/capture_fallguard_alerts_drafts.py`, `scripts/capture_caregiver_flow.py` (the recorder also keeps the `Idempotent-Replay` header), `.github/workflows/ci.yml` (guide check), `docs/fe-captures/fallguard-alerts-drafts/`, the two FE guides.

## Operate / roll back

- Deploy: run `0045` (three new tables, one function and trigger, two nullable columns; nothing is seeded) and restart the worker so the purge cron registers. Nothing to configure. Mail is not involved; the push uses the existing Expo settings.
- **The carer's push needs a registered device.** A carer with no device token makes the alert a 502 for that patient; the app says so.
- Tune: the four settings above.
- Roll back: `alembic downgrade 0044_care_package_slots` drops the three tables and the two columns (every red-flag event, draft and alert record is lost). The app build that does not call the new routes is unaffected.

## Questions for the owner and the clinical lead

1. **How far ahead is a "next booking"?** The brief said "current or next booking"; we limit "next" to 48 hours (a setting). Longer, shorter or no limit?
2. **Should the alert also reach the admin queue or the family contact?** Not built (the brief: no other recipients). The care-alert family rule (verified, consenting contacts) could be reused.
3. **A carer tap on the push goes nowhere yet.** The caregiver app has no handler for `data.type = check_in_request`. Should it open the booking, or the client's contact card?
4. **Is a carer on a booking that has not started yet still the right person at 3 a.m.?** An accepted booking the next morning gets a push in the night. (Quiet hours are not applied to this push: it is the urgent path.)
5. The PDF's `fg_red_flag_event.subject_id` is `patient_id` here; events recorded by a nurse or carer for a client (their own session) are not built.

## Follow-ups

- Patient app wiring (PR 2): the button with the consent prompt, resume a draft, reopen a result, the offline event queue.
- A way for the app to know whether the button can work before it is tapped (a booking with a carer exists): not built; the 409 answers it on tap.
- PDF export, tier override rule, and the contract migration that drops the old v1 tables and code (queued as PR 3).
- Nurse, carer and family accounts acting for a patient (access grants), and `GET /assessments/{id}/result` for granted viewers.
- Withdrawing SHARING does not need to cancel anything yet (no scheduled carer notices exist); it must when check-in reminders are built (PDF section 12).
