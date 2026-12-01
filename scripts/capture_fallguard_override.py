"""Capture the FallGuard tier override against a RUNNING Oakly API into docs/fe-captures/fallguard-override/*.json, for
docs/fe-integration-guide-fallguard-override.md (copied from these files, never from schemas).

    # a scratch database on the central Postgres migrated to head, and the API from this checkout (env file never committed)
    OAKLY_ENV_FILE=/path/to/scratch.env poetry run alembic upgrade head
    OAKLY_ENV_FILE=/path/to/scratch.env poetry run uvicorn app.main:app --port 8751
    poetry run python -m scripts.capture_fallguard_override --base-url http://127.0.0.1:8751 --env-file /path/to/scratch.env \
        --db-url postgresql://... --expo-port 9931

Real: every call is real HTTP. Accounts are registered and verified through the endpoints; the carers are onboarded and approved through
the admin endpoints; the FallGuard training flag is set through the new admin endpoint; consents and submits go through the endpoints.
Seeded directly in the database (labelled): the admin users, and the bookings (the booking endpoint needs a live Paystack account):
inserted paid, then given a carer and the status ``accepted``. Expo is a LOCAL FAKE (the API reads EXPO_PUSH_URL): the push REQUEST bodies
are exactly what the API sent; no real push is sent, so nothing here proves a phone shows the notification.
Not captured live: the hourly rate limit (asserted in app/tests/test_fallguard_override.py).
Placeholder data only (example.com). JWTs and passwords are replaced in the files.
"""

import argparse
import json
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from scripts.capture_caregiver_flow import (  # noqa: E402
    DB, Ctx, FakeExpo, Recorder, approve_caregiver, onboard_caregiver, read_env, register_verify_login, seed_admin_session,
    seed_booking,
)
from scripts.capture_patient_fallguard import ZERO_B  # noqa: E402

API = "/api/v1/fallguard"
ADMIN = "/api/v1/admin/caregivers"
PART_A = {"A1": 0, "A2": 0, "A3": 0, "A4": 0, "A5": 0, "A6": 0, "A7": 0}


def answers(**part_a):
    return [{"question_id": k, "answer": v} for k, v in {**PART_A, **part_a}.items()] + ZERO_B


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
    reviewer = seed_admin_session(rec, db, env, mail("reviewer"), role="clinical_reviewer")
    finance = seed_admin_session(rec, db, env, mail("finance"), role="finance")
    p1 = register_verify_login(ctx, "p1", mail("patient"), "Ada Placeholder", "patient")["access_token"]
    p2 = register_verify_login(ctx, "p2", mail("patient2"), "Bola Placeholder", "patient")["access_token"]
    carers = {}
    for key, name in (("a", "Placeholder Nurse"), ("b", "Placeholder Nurse Two"), ("c", "Placeholder Carer")):
        cg = onboard_caregiver(ctx, f"c{key}", mail(f"carer{key}"), name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        carers[key] = cg
    rec.call("setup-carer-c-only-caregiver-skill", "PUT", f"{ADMIN}/{carers['c']['id']}/skills", token=admin,
             json_body={"skills": [{"service_type": "caregiver"}]})
    tokens = {"a": f"ExponentPushToken[placeholder-carer-{tag}]", "p1": f"ExponentPushToken[placeholder-patient-{tag}]"}
    rec.call("setup-carer-push-token", "POST", "/api/v1/devices/push-token", token=carers["a"]["token"],
             json_body={"token": tokens["a"], "platform": "ios"})
    rec.call("setup-patient-push-token", "POST", "/api/v1/devices/push-token", token=p1,
             json_body={"token": tokens["p1"], "platform": "ios"})
    version = rec.call("setup-consents", "GET", f"{API}/consents", token=p1).json()["text_version"]
    for token in (p1, p2):
        rec.call("setup-consent-service", "POST", f"{API}/consents", token=token,
                 json_body={"decisions": [{"consent_type": "SERVICE", "granted": True}], "text_version": version})
    rec.quiet = False

    def seed_visit(label, patient_email, cg, hours_ahead=3):
        b = seed_booking(ctx, patient_email, hours_ahead=hours_ahead)
        db.run("UPDATE bookings SET caregiver_id = %s, status = 'ACCEPTED', payment_status = 'PAID' WHERE id = %s", (cg["id"], b["id"]))
        rec.save(label, {
            "request": {"method": "SQL", "path": "UPDATE bookings SET caregiver_id = <carer>, status = 'ACCEPTED' WHERE id = <booking>",
                        "auth": None, "body": None},
            "response": {"status_code": None, "headers": {}, "body": {"booking_starts_in_hours": hours_ahead, "status": "accepted"}},
            "note": "Seeded directly: the booking endpoint needs a live Paystack account. As if the carer had accepted the offer."})

    # --- 1. who may review: the clinician's own state ----------------------------------------------------------------------------
    ta, tb, tc = carers["a"]["token"], carers["b"]["token"], carers["c"]["token"]
    rec.call("a-me-not-trained", "GET", f"{API}/clinician/me", token=ta,
             note="An approved nurse with a verified licence, before an admin has marked the FallGuard training as done.")
    rec.call("c-me-only-a-carer", "GET", f"{API}/clinician/me", token=tc, note="An approved carer (not a nurse, physio or doctor).")
    rec.call("p-me-as-patient", "GET", f"{API}/clinician/me", token=p1, expect=403)
    rec.call("none-me-no-token", "GET", f"{API}/clinician/me", expect=401)

    # --- 2. the admin sets the flag ----------------------------------------------------------------------------------------------
    rec.call("admin-detail-before", "GET", f"{ADMIN}/{carers['a']['id']}", token=admin)  # captured whole; the guide shows the block
    rec.call("admin-training-as-finance", "PUT", f"{ADMIN}/{carers['a']['id']}/fallguard-training", token=finance, expect=403,
             json_body={"trained": True}, note="Finance may not set it: it needs `caregivers.approve`, like the other provider-role actions.")
    rec.call("admin-training-set", "PUT", f"{ADMIN}/{carers['a']['id']}/fallguard-training", token=admin,
             json_body={"trained": True, "reason": "Completed the FallGuard course (placeholder)"})
    rec.call("admin-training-set-again", "PUT", f"{ADMIN}/{carers['a']['id']}/fallguard-training", token=admin,
             json_body={"trained": True}, note="Idempotent: the same value changes and audits nothing.")
    rec.call("admin-training-set-for-b", "PUT", f"{ADMIN}/{carers['b']['id']}/fallguard-training", token=admin,
             json_body={"trained": True, "reason": "Completed the FallGuard course (placeholder)"})
    rec.call("admin-training-unknown-caregiver", "PUT", f"{ADMIN}/{uuid.uuid4()}/fallguard-training", token=admin, expect=404,
             json_body={"trained": True})
    rec.call("admin-training-bad-body", "PUT", f"{ADMIN}/{carers['a']['id']}/fallguard-training", token=admin, expect=422,
             json_body={})
    rec.call("admin-detail-after", "GET", f"{ADMIN}/{carers['a']['id']}", token=admin)
    rec.call("a-me-trained", "GET", f"{API}/clinician/me", token=ta)

    # --- 3. the patient's result, and the rules about who may open it ------------------------------------------------------------
    low = rec.call("p1-submit-low", "POST", f"{API}/submit", token=p1, json_body={"answers": answers(), "date_of_birth": "1946-05-20"},
                   note="A result the clinician will review: final tier LOW (safety gate LOW).").json()
    rec.call("a-latest-no-visit", "GET", f"{API}/clinician/patients/{low['patient_id']}/latest", token=ta, expect=404,
             note="Trained, but no visit booked with this client: 404. Exactly the same answer as for an id that does not exist.")
    rec.call("a-latest-unknown-patient", "GET", f"{API}/clinician/patients/{uuid.uuid4()}/latest", token=ta, expect=404)
    seed_visit("seed-visit-p1-carer-a", mail("patient"), carers["a"])
    rec.call("a-latest-no-sharing", "GET", f"{API}/clinician/patients/{low['patient_id']}/latest", token=ta, expect=403,
             note="A visit, but the client has not agreed to share: 403 `fallguard_consent_required` with `consent_type` SHARING.")
    rec.call("a-override-no-sharing", "POST", f"{API}/assessments/{low['id']}/override", token=ta, expect=403,
             json_body={"new_tier": "HIGH", "reason_code": "RECENT_FALL_NOT_CAPTURED", "note": "Placeholder note."})
    rec.call("p1-consent-sharing", "POST", f"{API}/consents", token=p1,
             json_body={"decisions": [{"consent_type": "SHARING", "granted": True}], "text_version": version})
    rec.call("b-latest-no-visit-with-this-client", "GET", f"{API}/clinician/patients/{low['patient_id']}/latest", token=tb, expect=404,
             note="Another trained nurse who has no visit with this client: the same 404.")
    rec.call("c-latest-not-a-clinician", "GET", f"{API}/clinician/patients/{low['patient_id']}/latest", token=tc, expect=403)
    rec.call("a-latest", "GET", f"{API}/clinician/patients/{low['patient_id']}/latest", token=ta,
             note="What the review screen reads. No answers are in it; `lowest_allowed_tier` is the floor the safety check set.")

    # --- 4. the review --------------------------------------------------------------------------------------------------------------
    path = f"{API}/assessments/{low['id']}/override"
    good = {"new_tier": "HIGH", "reason_code": "RECENT_FALL_NOT_CAPTURED",
            "note": "Fell in the bathroom on Sunday (daughter confirms); walks with a frame. Placeholder note."}
    rec.call("a-override-invalid-tier", "POST", path, token=ta, expect=422, json_body={**good, "new_tier": "SEVERE"})
    rec.call("a-override-invalid-reason", "POST", path, token=ta, expect=422, json_body={**good, "reason_code": "BECAUSE"})
    rec.call("a-override-note-missing", "POST", path, token=ta, expect=422, json_body={**good, "note": "  "})
    rec.call("a-override-note-too-long", "POST", path, token=ta, expect=422, json_body={**good, "note": "x" * 501})
    rec.call("a-override-no-change", "POST", path, token=ta, expect=422, json_body={**good, "new_tier": "LOW"},
             note="LOW is already the tier shown.")
    rec.call("b-override-no-visit", "POST", path, token=tb, expect=404, json_body=good)
    rec.call("c-override-not-a-clinician", "POST", path, token=tc, expect=403, json_body=good)
    rec.call("p-override-as-patient", "POST", path, token=p1, expect=403, json_body=good)
    rec.call("none-override-no-token", "POST", path, expect=401, json_body=good)
    before = len(expo.received)
    ikey = {"Idempotency-Key": "override-" + uuid.uuid4().hex}
    rec.call("a-override-raise", "POST", path, token=ta, expect=201, json_body=good, headers=ikey,
             note="Raising LOW to HIGH. 201; the original tier is kept in the record, and the note is stored sealed.")
    push = expo.received[before:]
    rec.save("expo-received-by-the-fake", {
        "request": {"method": "POST", "path": "<the local fake Expo receiver>", "auth": None, "body": push[0]["body"] if push else None},
        "response": {"status_code": 200, "headers": {}, "body": {"messages_received": sum(len(p["body"]) for p in push)}},
        "note": "What the API sent the PATIENT's device: one generic message, no tier, no note, no reason."})
    rec.call("a-override-replay", "POST", path, token=ta, expect=200, json_body=good, headers=ikey,
             note="The same review again with the same Idempotency-Key (a double tap or a retry): 200, `replayed: true`, nothing new written or sent.")
    rec.call("a-override-key-reused", "POST", path, token=ta, expect=409, json_body={**good, "new_tier": "INTERMEDIATE"}, headers=ikey,
             note="The same key for a different review.")
    rec.call("a-override-bad-key", "POST", path, token=ta, expect=422, json_body=good, headers={"Idempotency-Key": "x"})
    rec.call("a-override-lower", "POST", path, token=ta, expect=201,
             json_body={"new_tier": "INTERMEDIATE", "reason_code": "SCORE_OVERSTATED_RISK", "note": "On reflection, walks well on my own tests."},
             note="A second review supersedes the first (nothing is deleted); `previous_tier` is the tier shown just before.")
    rec.call("a-latest-after", "GET", f"{API}/clinician/patients/{low['patient_id']}/latest", token=ta,
             note="The clinician now sees both reviews, newest first, with their notes.")

    # --- 5. the floor ---------------------------------------------------------------------------------------------------------------
    high = rec.call("p1-submit-gate-high", "POST", f"{API}/submit", token=p1,
                    json_body={"answers": answers(A1=2), "date_of_birth": "1946-05-20"},
                    note="Two or more falls: the safety gate sets HIGH whatever the score says.").json()
    hpath = f"{API}/assessments/{high['id']}/override"
    rec.call("a-override-not-latest", "POST", path, token=ta, expect=409,
             json_body={"new_tier": "HIGH", "reason_code": "OTHER", "note": "Placeholder note."},
             note="A newer result exists now: only the client's newest result can be reviewed.")
    rec.call("a-override-below-gate", "POST", hpath, token=ta, expect=422,
             json_body={"new_tier": "INTERMEDIATE", "reason_code": "SCORE_OVERSTATED_RISK", "note": "Placeholder note."},
             note="REFUSED: a clinician may not lower a result below the floor the safety gate set. `lowered_below_gate` is therefore never true.")
    rec.call("a-override-below-gate-low", "POST", hpath, token=ta, expect=422,
             json_body={"new_tier": "LOW", "reason_code": "SCORE_OVERSTATED_RISK", "note": "Placeholder note."})
    under60 = rec.call("p2-submit-under-60", "POST", f"{API}/submit", token=p2,
                       json_body={"answers": [{"question_id": q, "answer": 0} for q in ("A1", "A4", "A5", "A6")],
                                  "date_of_birth": "1990-01-01"}, note="An under-60 result has no tier.").json()
    seed_visit("seed-visit-p2-carer-a", mail("patient2"), carers["a"])
    rec.call("p2-consent-sharing", "POST", f"{API}/consents", token=p2,
             json_body={"decisions": [{"consent_type": "SHARING", "granted": True}], "text_version": version})
    rec.call("a-override-not-overridable", "POST", f"{API}/assessments/{under60['id']}/override", token=ta, expect=422,
             json_body={"new_tier": "HIGH", "reason_code": "OTHER", "note": "Placeholder note."})

    # --- 6. what the patient sees ---------------------------------------------------------------------------------------------------
    rec.call("p1-result-reviewed", "GET", f"{API}/assessments/{low['id']}/result", token=p1,
             note="`result.final_tier` is still the ORIGINAL tier; show `result.overridden.tier`. No note, reason or clinician.")
    rec.call("p1-result-unreviewed", "GET", f"{API}/assessments/{high['id']}/result", token=p1,
             note="A result nobody reviewed: `overridden` is null.")
    rec.call("p1-history", "GET", f"{API}/history", token=p1, note="`overridden` is on every item of the history too.")
    rec.call("p1-notifications", "GET", "/api/v1/patient/notifications", token=p1,
             note="The feed row written with the push. `data.target` is `fallguard_result`: open the result `data.assessment_id`.")
    pdf = rec.http.get(f"{API}/assessments/{low['id']}/pdf", headers={"Authorization": f"Bearer {p1}"})
    text_back = None
    if shutil.which("pdftotext"):
        with tempfile.TemporaryDirectory() as tmp:
            f = Path(tmp) / "r.pdf"
            f.write_bytes(pdf.content)
            text_back = subprocess.run(["pdftotext", "-layout", str(f), "-"], capture_output=True, text=True, check=True).stdout.splitlines()
    rec.save("p1-pdf-reviewed", {
        "request": {"method": "GET", "path": f"{API}/assessments/<id>/pdf", "auth": "Bearer <ACCESS_TOKEN_JWT>", "body": None},
        "response": {"status_code": pdf.status_code, "headers": {"content-type": pdf.headers.get("content-type")},
                     "body": {"bytes": len(pdf.content), "text_read_back_with_pdftotext": (text_back or [])[:18]}},
        "note": "The PDF prints the reviewed tier and the original; never the note or the reason."})

    # --- 7. admins read the notes; the flag can be cleared ---------------------------------------------------------------------------
    rec.call("reviewer-reads-reviews", "GET", f"{API}/admin/assessments/{low['id']}/overrides", token=reviewer,
             note="Admins with `clinical.read` see every review with its note and clinician. Audited.")
    rec.call("finance-reads-reviews", "GET", f"{API}/admin/assessments/{low['id']}/overrides", token=finance, expect=403)
    rec.call("admin-training-clear", "PUT", f"{ADMIN}/{carers['a']['id']}/fallguard-training", token=admin,
             json_body={"trained": False, "reason": "Training lapsed (placeholder)"})
    rec.call("a-override-after-clear", "POST", hpath, token=ta, expect=403,
             json_body={"new_tier": "HIGH", "reason_code": "OTHER", "note": "Placeholder note."},
             note="With the flag cleared the same clinician is refused at once.")
    rows = db.run("SELECT action, object_type, actor_role, (subject_id IS NOT NULL), (actor_id IS NOT NULL) FROM fg_audit_log ORDER BY id")
    rec.save("db-audit-rows", {
        "request": {"method": "SQL", "path": "SELECT action, object_type, actor_role, ... FROM fg_audit_log ORDER BY id", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": [dict(zip(["action", "object_type", "actor_role", "has_subject", "has_actor"], r))
                                                               for r in rows]},
        "note": "A direct read of the append-only audit table: every review, every clinician read and every admin read; ids and an action word only."})
    reviews = db.run("SELECT clinician_role, original_tier, previous_tier, new_tier, reason_code, gate_tier, lowered_below_gate, "
                     "(note_encrypted IS NOT NULL), left(note_encrypted, 6) FROM fg_override ORDER BY seq")
    rec.save("db-override-rows", {
        "request": {"method": "SQL", "path": "SELECT ... FROM fg_override ORDER BY seq", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": [dict(zip(
            ["clinician_role", "original_tier", "previous_tier", "new_tier", "reason_code", "gate_tier", "lowered_below_gate",
             "has_sealed_note", "note_starts_with"], r)) for r in reviews]},
        "note": "A direct read: two rows (the second supersedes the first, nothing deleted), `lowered_below_gate` false, the note is sealed "
                "(`gAAAAA` is a Fernet token)."})
    (out / "000-index.json").write_text(json.dumps({
        "generated_by": "scripts/capture_fallguard_override.py", "run_tag": tag,
        "captured_at": datetime.utcnow().isoformat() + "Z", "captures": rec.index}, indent=2) + "\n")
    print(f"wrote {len(rec.index)} captures to {out}")
    expo.stop()


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8751")
    p.add_argument("--db-url", required=True)
    p.add_argument("--env-file", required=True, help="the env file the API was started with")
    p.add_argument("--expo-port", type=int, default=9931, help="the port EXPO_PUSH_URL in the env file points at")
    p.add_argument("--out", default="docs/fe-captures/fallguard-override")
    run(p.parse_args())


if __name__ == "__main__":
    main()
