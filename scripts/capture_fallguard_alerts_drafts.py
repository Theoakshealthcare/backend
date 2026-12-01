"""Capture the FallGuard red-flag events, 'Alert my carer', server drafts, result-by-id and submit Idempotency-Key against a RUNNING
Oakly API and write every request/response to docs/fe-captures/fallguard-alerts-drafts/*.json. The guide
docs/fe-integration-guide-fallguard-alerts-drafts.md is copied from these files, never from schemas.

    # a scratch database on the central Postgres, migrated to head, and the API from this checkout (env file never committed)
    OAKLY_ENV_FILE=/path/to/scratch.env poetry run alembic upgrade head
    OAKLY_ENV_FILE=/path/to/scratch.env poetry run uvicorn app.main:app --port 8000
    poetry run python -m scripts.capture_fallguard_alerts_drafts --env-file /path/to/scratch.env --db-url postgresql://...

What is real and what is not
- Every API call is a real HTTP call to the running API. Accounts are registered and verified through the endpoints; the carers are
  onboarded and approved through the admin endpoints; device tokens are registered through ``POST /devices/push-token``.
- Seeded directly in the database (labelled in the captures): the admin user, and the two bookings (the booking endpoint needs a live
  Paystack account): inserted paid, then given a carer and the status ``accepted`` as if the carer had accepted the offer.
- Expo is a LOCAL FAKE started by this script (the API reads ``EXPO_PUSH_URL`` from the env file). The push REQUEST bodies are exactly what
  the API sent; the replies are the fake's, shaped after Expo's documented tickets (a token containing ``dead`` gets
  ``DeviceNotRegistered``). No real push is sent, so nothing here proves a phone shows the notification.
- Not captured live: the 30-day draft expiry and the daily purge (they need a clock; asserted in app/tests/test_fallguard_drafts.py), and the
  hourly attempt cap of 12 (asserted in app/tests/test_fallguard_carer_alert.py).

Placeholder data only (example.com emails, ExponentPushToken[placeholder-...] tokens). JWTs and passwords are replaced in the files.
"""

import argparse
import json
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from scripts.capture_caregiver_flow import (  # noqa: E402
    DB, Ctx, FakeExpo, Recorder, approve_caregiver, onboard_caregiver, read_env, register_verify_login, seed_admin_session,
    seed_booking,
)
from scripts.capture_patient_fallguard import APPENDIX_A, PART_A_ZERO, ZERO_B  # noqa: E402

API = "/api/v1/fallguard"


def run(args) -> None:
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    env = read_env(args.env_file)
    rec = Recorder(args.base_url, out)
    db = DB(args.db_url)
    tag = uuid.uuid4().hex[:6]
    expo = FakeExpo(args.expo_port)
    ctx = Ctx(rec, db, env, expo, tag, None)  # type: ignore[arg-type]
    mail = lambda who: f"{who}-{tag}@example.com"  # noqa: E731

    rec.quiet = True
    admin = seed_admin_session(rec, db, env, mail("admin"))
    tp = register_verify_login(ctx, "p", mail("patient"), "Placeholder Patient", "patient")["access_token"]
    tp2 = register_verify_login(ctx, "p2", mail("patient2"), "Placeholder Other", "patient")["access_token"]
    cg = onboard_caregiver(ctx, "c", mail("carer"), "Placeholder Carer", capture=False)
    approve_caregiver(ctx, admin, cg, capture=False)
    cg2 = onboard_caregiver(ctx, "c2", mail("carer2"), "Placeholder Carer Two", capture=False)
    approve_caregiver(ctx, admin, cg2, capture=False)
    live = f"ExponentPushToken[placeholder-live-{tag}]"
    dead = f"ExponentPushToken[placeholder-dead-{tag}]"
    rec.call("setup-carer-push-token", "POST", "/api/v1/devices/push-token", token=cg["token"],
             json_body={"token": live, "platform": "ios"})
    rec.call("setup-carer2-push-token", "POST", "/api/v1/devices/push-token", token=cg2["token"],
             json_body={"token": dead, "platform": "ios"})
    rec.quiet = False

    # --- red-flag events: no consent needed, no rate limit -------------------------------------------------------------------------
    cid = str(uuid.uuid4())
    rec.call("p-redflag-urgent", "POST", f"{API}/red-flag-events", token=tp, expect=201,
             json_body={"triggered": ["R3", "R2"], "action": "CALL_TAPPED", "client_event_id": cid,
                        "occurred_at": (datetime.utcnow() - timedelta(minutes=2)).isoformat() + "Z"},
             note="Urgent display, the person tapped 'Call emergency number'. `triggered` comes back in R-order; `urgent` is worked "
                  "out by the server, never taken from the request.")
    rec.call("p-redflag-urgent-retry", "POST", f"{API}/red-flag-events", token=tp, expect=200,
             json_body={"triggered": ["R3", "R2"], "action": "CALL_TAPPED", "client_event_id": cid},
             note="The offline queue sent the same event again: 200, `replayed: true`, the stored event, nothing new.")
    rec.call("p-redflag-reused-id", "POST", f"{API}/red-flag-events", token=tp, expect=409,
             json_body={"triggered": ["R4"], "client_event_id": cid},
             note="The same client_event_id for a different event.")
    rec.call("p-redflag-r1-prompt-attention", "POST", f"{API}/red-flag-events", token=tp, expect=201,
             json_body={"triggered": ["R1"], "c5": 0, "action": "DISMISSED"},
             note="R1 yes with C5 = 0: not urgent, `prompt_attention` true. `c5` is used to decide and is not stored.")
    rec.call("p-redflag-r1-unanswered-c5", "POST", f"{API}/red-flag-events", token=tp, expect=201,
             json_body={"triggered": ["R1"]}, note="R1 yes with C5 not answered: urgent (the cautious default).")
    rec.call("p-redflag-help-button", "POST", f"{API}/red-flag-events", token=tp, expect=201,
             json_body={"triggered": [], "on_demand": True},
             note="'I need help now' opens the Urgent screen with no item yes: `triggered` is empty and `urgent` is true.")
    rec.call("p-redflag-header-key", "POST", f"{API}/red-flag-events", token=tp, expect=201,
             headers={"Idempotency-Key": str(uuid.uuid4())}, json_body={"triggered": ["R5"], "action": "DISMISSED"},
             note="A UUID Idempotency-Key header works as the client_event_id.")
    rec.call("p-redflag-empty", "POST", f"{API}/red-flag-events", token=tp, expect=422, json_body={"triggered": []})
    rec.call("p-redflag-unknown-item", "POST", f"{API}/red-flag-events", token=tp, expect=422, json_body={"triggered": ["R9"]})
    rec.call("p-redflag-bad-action", "POST", f"{API}/red-flag-events", token=tp, expect=422,
             json_body={"triggered": ["R2"], "action": "SHOUTED"})
    rec.call("p-redflag-bad-c5", "POST", f"{API}/red-flag-events", token=tp, expect=422,
             json_body={"triggered": ["R1"], "c5": 5})
    rec.call("p-redflag-bad-header-key", "POST", f"{API}/red-flag-events", token=tp, expect=422,
             headers={"Idempotency-Key": "short"}, json_body={"triggered": ["R2"]})
    rec.call("c-redflag-as-carer", "POST", f"{API}/red-flag-events", token=cg["token"], expect=403, json_body={"triggered": ["R2"]})
    rec.call("none-redflag-no-token", "POST", f"{API}/red-flag-events", expect=401, json_body={"triggered": ["R2"]})
    ev = rec.call("p-redflag-for-alert", "POST", f"{API}/red-flag-events", token=tp, expect=201,
                  json_body={"triggered": ["R2"], "action": "CARER_ALERTED"},
                  note="The event the 'Alert my carer' call below points at.").json()

    # --- drafts ----------------------------------------------------------------------------------------------------------------------
    qv = rec.http.get(f"{API}/config", headers={"Authorization": f"Bearer {tp}"}).json()["questionnaire_version"]
    draft = {"questionnaire_version": qv, "date_of_birth": "1946-05-20",
             "answers": [{"question_id": "A1", "answer": 1}, {"question_id": "A7", "answer": 1},
                         {"question_id": "R1", "answer": True}, {"question_id": "B8", "answer": ["DIABETES"]}],
             "step": "item:A5", "trail": ["dob", "item:A1", "item:A2", "item:A3", "item:A4"]}
    rec.call("p-draft-get-empty", "GET", f"{API}/draft", token=tp, expect=404, note="Nothing saved yet.")
    rec.call("p-draft-put-without-consent", "PUT", f"{API}/draft", token=tp, expect=403, json_body=draft,
             note="Saving health answers on the server needs the SERVICE consent: same 403 as submit.")
    rec.call("p-draft-delete-without-consent", "DELETE", f"{API}/draft", token=tp, expect=204,
             note="Discarding never needs a consent: 204 even though there is nothing to delete.")
    version = rec.call("p-consents-get", "GET", f"{API}/consents", token=tp).json()["text_version"]
    rec.call("p-alert-without-any-consent", "POST", f"{API}/alert-carer", token=tp, expect=403,
             note="No SHARING consent: nothing is looked up, sent or recorded about carers.")
    rec.call("p-consents-service-only", "POST", f"{API}/consents", token=tp,
             json_body={"decisions": [{"consent_type": "SERVICE", "granted": True}, {"consent_type": "SHARING", "granted": False}],
                        "text_version": version}, note="SERVICE on, SHARING declined (what S4 sends with sharing left off).")
    rec.call("p-alert-service-consent-only", "POST", f"{API}/alert-carer", token=tp, expect=403,
             note="SERVICE alone does not open sharing: `fields.consent_type` is SHARING, `fields.reason` `missing`.")
    rec.call("p-draft-put", "PUT", f"{API}/draft", token=tp, json_body=draft,
             note="Saved after an answer. The whole draft is sent every time; each save replaces the last.")
    rec.call("p-draft-get", "GET", f"{API}/draft", token=tp, note="Read back on any device.")
    rec.call("p-draft-put-replace", "PUT", f"{API}/draft", token=tp,
             json_body={**draft, "answers": draft["answers"][:2], "step": "item:A2", "trail": ["dob", "item:A1"]},
             note="A second save replaces the first (here the person went back).")
    rec.call("p-draft-invalid-derived-item", "PUT", f"{API}/draft", token=tp, expect=422,
             json_body={**draft, "answers": [{"question_id": "B1", "answer": 1}]})
    rec.call("p-draft-invalid-red-flag", "PUT", f"{API}/draft", token=tp, expect=422,
             json_body={**draft, "answers": [{"question_id": "R2", "answer": "yes"}]})
    rec.call("p-draft-invalid-step", "PUT", f"{API}/draft", token=tp, expect=422, json_body={**draft, "step": "not a step!"})
    rec.call("p-draft-invalid-version", "PUT", f"{API}/draft", token=tp, expect=422, json_body={**draft, "questionnaire_version": ""})
    rec.call("p-draft-malformed", "PUT", f"{API}/draft", token=tp, expect=422, json_body={"answers": "no"})
    rec.call("p2-draft-get-other-patient", "GET", f"{API}/draft", token=tp2, expect=404,
             note="Another patient never sees this draft: the same 404 as 'nothing saved'.")
    rec.call("c-draft-as-carer", "GET", f"{API}/draft", token=cg["token"], expect=403)
    rec.call("none-draft-no-token", "GET", f"{API}/draft", expect=401)
    rec.call("p-draft-discard", "DELETE", f"{API}/draft", token=tp, expect=204, note="Discard: 204, no body.")
    rec.call("p-draft-discard-again", "DELETE", f"{API}/draft", token=tp, expect=204, note="Idempotent: still 204.")
    rec.call("p-draft-get-after-discard", "GET", f"{API}/draft", token=tp, expect=404)

    # --- submit with Idempotency-Key, result by id, the draft replaced by a result --------------------------------------------------
    rec.call("p-draft-put-before-submit", "PUT", f"{API}/draft", token=tp, json_body=draft)
    key = "submit-" + uuid.uuid4().hex
    first = rec.call("p-submit-with-key", "POST", f"{API}/submit", token=tp, headers={"Idempotency-Key": key},
                     json_body={"answers": APPENDIX_A, "date_of_birth": "1946-05-20"},
                     note="First send with an Idempotency-Key: 200, a new result.")
    rec.call("p-submit-retry-same-key", "POST", f"{API}/submit", token=tp, headers={"Idempotency-Key": key},
             json_body={"answers": APPENDIX_A, "date_of_birth": "1946-05-20"},
             note="The retry (a dropped response, a double tap): 200, the SAME result, header `Idempotent-Replay: true`, nothing stored.")
    rec.call("p-submit-key-reused", "POST", f"{API}/submit", token=tp, headers={"Idempotency-Key": key}, expect=409,
             json_body={"answers": PART_A_ZERO + ZERO_B, "date_of_birth": "1960-06-15"},
             note="The same key with different answers: 409 `idempotency_key_reused`.")
    rec.call("p-submit-malformed-key", "POST", f"{API}/submit", token=tp, headers={"Idempotency-Key": "short"}, expect=422,
             json_body={"answers": APPENDIX_A, "date_of_birth": "1946-05-20"},
             note="A malformed key is refused, never ignored.")
    rec.call("p-draft-get-after-submit", "GET", f"{API}/draft", token=tp, expect=404,
             note="The submit replaced the draft: it is gone.")
    aid = first.json()["id"]
    rec.call("p-result-by-id", "GET", f"{API}/assessments/{aid}/result", token=tp,
             note="Reopen a result from history: the same body as the submit response.")
    rec.call("p2-result-other-patient", "GET", f"{API}/assessments/{aid}/result", token=tp2, expect=404,
             note="Another patient's id: 404, the same answer as an id that does not exist.")
    rec.call("p-result-unknown-id", "GET", f"{API}/assessments/{uuid.uuid4()}/result", token=tp, expect=404)
    rec.call("p-result-bad-id", "GET", f"{API}/assessments/not-a-uuid/result", token=tp, expect=422)
    rec.call("c-result-as-carer", "GET", f"{API}/assessments/{aid}/result", token=cg["token"], expect=403)
    rec.call("none-result-no-token", "GET", f"{API}/assessments/{aid}/result", expect=401)

    # --- Alert my carer --------------------------------------------------------------------------------------------------------------
    rec.call("p-consents-grant-sharing", "POST", f"{API}/consents", token=tp,
             json_body={"decisions": [{"consent_type": "SHARING", "granted": True}], "text_version": version},
             note="The prompt the app shows when the first alert is refused: grant sharing, then send again.")
    rec.call("p-alert-no-carer", "POST", f"{API}/alert-carer", token=tp, expect=409,
             note="SHARING is on but the patient has no booking with a carer on it: 409. The app must say so and offer the "
                  "emergency number or a contact. Nobody else is told.")
    b = seed_booking(ctx, mail("patient"), hours_ahead=3)
    db.run("UPDATE bookings SET caregiver_id = %s, status = 'ACCEPTED', payment_status = 'PAID' WHERE id = %s", (cg["id"], b["id"]))
    rec.save("seed-booking-with-carer", {
        "request": {"method": "SQL", "path": "UPDATE bookings SET caregiver_id = <carer>, status = 'ACCEPTED' WHERE id = <booking>",
                    "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"booking_starts_in_hours": 3, "status": "accepted"}},
        "note": "Seeded directly: the booking endpoint needs a live Paystack account. As if the carer had accepted the offer."})
    akey = "alert-" + uuid.uuid4().hex
    before = len(expo.received)
    sent = rec.call("p-alert-sent", "POST", f"{API}/alert-carer", token=tp, headers={"Idempotency-Key": akey},
                    json_body={"red_flag_event_id": ev["id"]},
                    note="The carer on the NEXT booking (starts in 3 hours) is told. `delivered` true means the push provider accepted it.")
    push = expo.received[before:]
    rec.save("expo-received-by-the-fake", {
        "request": {"method": "POST", "path": "<the local fake Expo receiver>", "auth": None, "body": push[0]["body"] if push else None},
        "response": {"status_code": 200, "headers": {}, "body": {"messages_received": sum(len(p["body"]) for p in push)}},
        "note": "What the API actually sent to the push provider for that alert: one generic message, no health detail."})
    rec.call("p-alert-replay", "POST", f"{API}/alert-carer", token=tp, headers={"Idempotency-Key": akey},
             json_body={"red_flag_event_id": ev["id"]},
             note="The same key again (a retry): 200, `replayed: true`, nothing is sent a second time.")
    rec.call("p-alert-rate-limited", "POST", f"{API}/alert-carer", token=tp, expect=429,
             note="A new request within 5 minutes of the last SENT alert: 429 with `fields.retry_after_seconds` and a Retry-After header.")
    assert len(expo.received) - before == 1, "exactly one push for the two successful calls"
    sent_row = db.run("SELECT outcome, delivered_count, array_length(booking_ids,1), array_length(recipient_user_ids,1),"
                      " red_flag_event_id IS NOT NULL, idempotency_key IS NOT NULL FROM fg_carer_alert WHERE outcome = 'SENT'")
    rec.save("db-audit-record-of-the-alert", {
        "request": {"method": "SQL", "path": "SELECT outcome, delivered_count, ... FROM fg_carer_alert WHERE outcome = 'SENT'",
                    "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": [dict(zip(
            ["outcome", "delivered_count", "bookings", "recipients", "linked_to_red_flag_event", "has_idempotency_key"], r))
            for r in sent_row]},
        "note": "The append-only audit record: ids and counts only. (A direct read of the table, for the guide's audit claim.)"})
    # a patient whose carer has no working device
    rec.call("p2-consents", "POST", f"{API}/consents", token=tp2,
             json_body={"decisions": [{"consent_type": "SERVICE", "granted": True}, {"consent_type": "SHARING", "granted": True}],
                        "text_version": version}, note="The second patient (setup).")
    b2 = seed_booking(ctx, mail("patient2"), hours_ahead=0.25)
    db.run("UPDATE bookings SET caregiver_id = %s, status = 'IN_PROGRESS', payment_status = 'PAID' WHERE id = %s", (cg2["id"], b2["id"]))
    rec.call("p2-alert-not-delivered", "POST", f"{API}/alert-carer", token=tp2, expect=502,
             note="A CURRENT booking (in progress), but the carer's only device token is dead (the fake Expo answers "
                  "DeviceNotRegistered): 502 `fallguard_alert_not_delivered`. The app must tell the person to call the carer or the "
                  "emergency number, never 'your carer was told'. This does not use up the 5-minute allowance.")
    rec.call("p-alert-bad-key", "POST", f"{API}/alert-carer", token=tp, headers={"Idempotency-Key": "no"}, expect=422)
    rec.call("p-alert-unknown-event", "POST", f"{API}/alert-carer", token=tp, expect=404,
             json_body={"red_flag_event_id": str(uuid.uuid4())})
    rec.call("p-alert-other-patients-event", "POST", f"{API}/alert-carer", token=tp2, expect=404,
             json_body={"red_flag_event_id": ev["id"]}, note="An event id that belongs to another patient is 'not found'.")
    rec.call("c-alert-as-carer", "POST", f"{API}/alert-carer", token=cg["token"], expect=403)
    rec.call("none-alert-no-token", "POST", f"{API}/alert-carer", expect=401)
    rec.call("p-consents-withdraw-sharing", "POST", f"{API}/consents", token=tp,
             json_body={"decisions": [{"consent_type": "SHARING", "granted": False}]}, note="Sharing withdrawn at any time.")
    rec.call("p-alert-after-withdrawal", "POST", f"{API}/alert-carer", token=tp, expect=403,
             note="Withdrawn: 403 `fallguard_consent_required`, `fields.reason` `withdrawn`. Nothing sent.")
    expo.stop()

    (out / "000-index.json").write_text(json.dumps({
        "generated_by": "scripts/capture_fallguard_alerts_drafts.py", "run_tag": tag,
        "captured_at": datetime.utcnow().isoformat() + "Z", "captures": rec.index}, indent=2) + "\n")
    print(f"wrote {len(rec.index)} captures to {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--db-url", required=True)
    p.add_argument("--env-file", required=True, help="the env file the API was started with")
    p.add_argument("--expo-port", type=int, default=9923, help="the port EXPO_PUSH_URL in the env file points at")
    p.add_argument("--out", default="docs/fe-captures/fallguard-alerts-drafts")
    run(p.parse_args())


if __name__ == "__main__":
    main()
