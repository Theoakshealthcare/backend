"""Capture the care package VISITS flow against a RUNNING Oakly API into docs/fe-captures/patient-care-package-visits/.

``docs/fe-integration-guide-patient-care-package-visits.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints (the OTP is read from the database because no email is
configured); caregivers are onboarded and approved through the real caregiver and admin endpoints (the specialist skills are then added in
the database, as an admin's skill grant would). Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``) the API reaches through
``PAYSTACK_BASE_URL``: nothing here proves a live Paystack account. A payment is settled with a correctly signed ``charge.success`` webhook
sent to the API's own webhook route, which is what creates the visit rows and the month-1 slots.
Light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the exact commands and the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_visits \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

What is SIMULATED and labelled so in the captures: Paystack itself (the fake), the passing of the dispatch escalation window (the real
``dispatch.dispatch_tick`` run in this process with a clock 31 minutes ahead), a visit that has STARTED (the booking is put in progress in
the database; the completion that follows is the real caregiver action), and the end of the month (the real ``lapse_due`` sweep run in
this process with a clock after the month's end, as the worker's cron does).
"""

import argparse
import json
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

from scripts.capture_care_package_orders import base_body, webhook
from scripts.capture_caregiver_flow import (
    DB, LAT, LON, Ctx, FakePaystack, Recorder, approve_caregiver, onboard_caregiver, post_location, read_env,
    register_verify_login, seed_admin_session, serve_fake_paystack)

API = "/api/v1/packages"
ADMIN = "/api/v1/admin/packages/visits"
DEFAULT_OUT = "docs/fe-captures/patient-care-package-visits"
ACTION = "/api/v1/booking/caregiver/action"
CHOICE = {"kinds": ["nutritionist", "physiotherapist"], "kind": "physiotherapist"}
TOTAL = 54_000_000  # Carers Gold (22,000,000) + a doctor add-on (5,000,000), two months, no discount below three months


def iso(days: float, hour: int = 10) -> str:
    return ((datetime.utcnow() + timedelta(days=days)).replace(hour=hour, minute=0, second=0, microsecond=0)).isoformat() + "Z"


def run(args) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    env = read_env(args.env_file)
    secret = env["PAYSTACK_SECRET_KEY"]
    scratch = Path(args.scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    quiet, rec = Recorder(args.base_url, scratch), Recorder(args.base_url, out)
    quiet.quiet = True
    db = DB(args.db_url)
    tag = uuid.uuid4().hex[:6]
    paystack = FakePaystack()
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, paystack)  # type: ignore[arg-type]

    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    other = register_verify_login(ctx, "o", f"other-{tag}@example.com", "Placeholder Neighbour", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    support = seed_admin_session(quiet, db, env, f"support-{tag}@example.com", "support")
    people: List[Dict[str, Any]] = []
    for i, name in enumerate(("Placeholder Physio One", "Placeholder Physio Two", "Placeholder Doctor", "Placeholder Nurse Only")):
        cg = onboard_caregiver(ctx, f"cg{i}", f"provider{i}-{tag}@example.com", name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        post_location(ctx, f"cg{i}-location", cg["token"], True, offset=0.002 * (i + 1))
        (cid,) = db.run("SELECT c.id FROM caregivers c JOIN users u ON u.id = c.user_id WHERE u.email = %s", (cg["email"],))[0]
        cg["cid"] = str(cid)
        people.append(cg)
    physio1, physio2, doctor, nurse_only = people
    for cg, skill in ((physio1, "physiotherapist"), (physio2, "physiotherapist"), (doctor, "doctor")):
        db.run("INSERT INTO caregiver_skills (id, caregiver_id, service_type, created_at) VALUES (gen_random_uuid(), %s, %s, now())", (cg["cid"], skill))
    for cg in (doctor, nurse_only):
        db.run("DELETE FROM caregiver_skills WHERE caregiver_id = %s AND service_type = 'caregiver'", (cg["cid"],))

    def visits_of(order_id: str, token: str = patient) -> List[Dict[str, Any]]:
        return quiet.call("v", "GET", f"{API}/orders/{order_id}/visits", token=token).json()["visits"]

    body = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="gold", term_months=2,
                     addon_codes=["doctor_visit"], specialist_choices=[CHOICE], expected_total_kobo=TOTAL)

    # --- before payment ---------------------------------------------------------------------------------------------------------------
    order = rec.call("create-order-unpaid", "POST", f"{API}/orders", token=patient, expect=201, json_body=body,
                     note="Carers Gold (two carers and ONE specialist visit a month, the patient picked the physiotherapist) plus the doctor "
                          "add-on, two months. SIMULATED Paystack (a local fake).").json()
    rec.call("visits-unpaid", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="An unpaid order has no visits yet: `visits` is empty.")
    rec.call("error-visits-other-patient", "GET", f"{API}/orders/{order['id']}/visits", token=other, expect=404,
             note="Another patient's order: 404 (never 403), so an id reveals nothing. `detail` has `code` and `message`.")

    # --- paying makes every month's visit rows ----------------------------------------------------------------------------------------
    webhook(rec, "webhook-paid", secret, order["paystack_reference"], TOTAL,
            "The right amount: the order is paid and active; its first month is staffed AND one row per visit per month is created.", fees=25_000)
    rec.call("visits-paid", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="Four rows: the doctor add-on and the plan's physiotherapist visit, for each of the two months. Every one is "
                  "`pending_schedule`: no date, no provider, `booking_id` null. The pay is never shown to the patient.")
    first = {v["kind"]: v for v in visits_of(order["id"]) if v["month_index"] == 1}
    second_month = {v["kind"]: v for v in visits_of(order["id"]) if v["month_index"] == 2}
    phys, doc = first["physiotherapist"], first["doctor"]

    # --- admin: the queue, then the date ----------------------------------------------------------------------------------------------
    rec.call("admin-queue", "GET", ADMIN, token=support, params={"limit": 4},
             note="A Support admin (`bookings.read`): everything that needs an action, `pending_schedule` first after `unfilled`. The "
                  "patient is masked without `people.pii`. `month_starts_on` / `month_ends_on` is the window the date must fall in.")
    rec.call("admin-queue-doctor-only", "GET", ADMIN, token=support, params={"kind": "doctor", "limit": 4})
    rec.call("error-admin-queue-bad-status", "GET", ADMIN, token=support, expect=422, params={"status": "bogus"},
             note="Plain FastAPI 422 (`detail` is a LIST).")
    rec.call("error-support-cannot-date", "PUT", f"{ADMIN}/{phys['id']}", token=support, expect=403, json_body={"scheduled_for": iso(3)},
             note="Dating a visit starts dispatch: it needs `bookings.dispatch` (Operations, Super Admin). `detail` is a plain string.")
    rec.call("error-date-in-the-past", "PUT", f"{ADMIN}/{phys['id']}", token=admin, expect=422, json_body={"scheduled_for": iso(-1)})
    rec.call("error-date-outside-month", "PUT", f"{ADMIN}/{phys['id']}", token=admin, expect=422, json_body={"scheduled_for": iso(45)})
    rec.call("error-visit-not-found", "PUT", f"{ADMIN}/{uuid.uuid4()}", token=admin, expect=404, json_body={"scheduled_for": iso(3)})
    dated = rec.call("admin-set-date", "PUT", f"{ADMIN}/{phys['id']}", token=admin, json_body={"scheduled_for": iso(3)},
                     note="The date is set: a booking of the visit's service type (`physiotherapist`) is created and offered to approved "
                          "providers who hold that skill. The answer is the visit in the queue's shape: `status` `dispatching`, `booking_id` set.").json()
    rec.call("error-date-again", "PUT", f"{ADMIN}/{phys['id']}", token=admin, expect=409, json_body={"scheduled_for": iso(4)},
             note="Only a `pending_schedule` visit can be dated.")
    rec.call("visits-dispatching", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="The patient sees the date and `status: dispatching` (a provider is being found); `booking_id` is now set.")

    # --- what the provider sees; accepting ---------------------------------------------------------------------------------------------
    rec.call("provider-notifications", "GET", "/api/v1/booking/caregiver/notifications", token=physio1["token"],
             note="The offer, to a physiotherapist only (the nurse-only caregiver and the doctor are not offered it). `message` names the "
                  "package order and the date; `title` is `New care package slot`.")
    rec.call("provider-accepts", "POST", f"{ACTION}/{dated['booking_id']}", token=physio1["token"], json_body={"action": "accept"})
    rec.call("visits-scheduled", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="`scheduled`, with the provider's name.")
    rec.call("admin-booking-detail", "GET", f"/api/v1/admin/bookings/{dated['booking_id']}", token=support,
             note="The existing admin booking detail labels a visit's booking: `package.visit_id` / `visit_status` are set and `slot_id` / "
                  "`slot_status` are null (a slot's booking is the other way round).")

    # --- the patient cannot cancel or move it ------------------------------------------------------------------------------------------
    rec.call("error-patient-cancel-visit", "POST", f"/api/v1/booking/{dated['booking_id']}/cancel", token=patient, expect=409,
             note="A visit belongs to the package: the patient cannot cancel it from the booking screen (the order owns the money).")
    rec.call("error-patient-reschedule-visit", "POST", f"/api/v1/booking/{dated['booking_id']}/reschedule", token=patient, expect=409,
             json_body={"new_scheduled_date": iso(6)})
    rec.call("patient-booking-view", "GET", f"/api/v1/booking/booking/{dated['booking_id']}", token=patient,
             note="`total_amount`, `service_fee` and `platform_fee` are 0 on the patient's own view of a visit: the provider's pay is never "
                  "shown as a price.")

    # --- drop-out ----------------------------------------------------------------------------------------------------------------------
    rec.call("provider-drops-out", "POST", f"{ACTION}/{dated['booking_id']}", token=physio1["token"], json_body={"action": "cancel"},
             note="The provider cancels before the visit: the SAME booking is offered to others (never a cancel and a refund).")
    rec.call("visits-after-dropout", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="Back to `dispatching`, no provider name: the replacement is being found.")
    rec.call("second-provider-accepts", "POST", f"{ACTION}/{dated['booking_id']}", token=physio2["token"], json_body={"action": "accept"})

    # --- the doctor add-on: nobody takes it, the admin assigns ----------------------------------------------------------------------------
    doc_dated = quiet.call("date-doctor", "PUT", f"{ADMIN}/{doc['id']}", token=admin, json_body={"scheduled_for": iso(5)}).json()
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.services import care_package_visits
    from app.services.dispatch import dispatch_tick

    session = sessionmaker(bind=create_engine(args.db_url))()  # the app's own SessionLocal points at this script's placeholder URL
    # the doctor was offered it at once, so make the offer lapse: nobody accepts within the escalation window
    advanced = dispatch_tick(session, now=datetime.utcnow() + timedelta(minutes=31))
    session.close()
    rec.save("dispatch-tick-unmatched", {
        "request": {"method": "IN-PROCESS", "path": "app.services.dispatch.dispatch_tick", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"advanced": advanced}},
        "note": "SIMULATED clock: the real dispatch tick (the worker runs it every minute) run in this process 31 minutes after the doctor "
                "add-on was dated and offered."})
    rec.call("admin-queue-unfilled", "GET", ADMIN, token=support, params={"status": "unfilled"},
             note="Dispatch ended with nobody accepting: the visit is `unfilled`. It shows first in the queue.")
    rec.call("error-assign-wrong-skill", "POST", f"/api/v1/admin/bookings/{doc_dated['booking_id']}/assign", token=admin, expect=409,
             json_body={"caregiver_id": nurse_only["cid"], "reason": "Manual assignment", "force": True},
             note="A doctor visit needs the `doctor` skill. This caregiver is a nurse: refused, forced or not. `detail` is a plain string.")
    rec.call("admin-assign-doctor", "POST", f"/api/v1/admin/bookings/{doc_dated['booking_id']}/assign", token=admin,
             json_body={"caregiver_id": doctor["cid"], "reason": "Manual assignment", "force": True},
             note="The doctor holds the skill: assigned outright (Super Admin `force`); the visit becomes `scheduled`.")
    rec.call("visits-doctor-scheduled", "GET", f"{API}/orders/{order['id']}/visits", token=patient)

    # --- the visit happens ------------------------------------------------------------------------------------------------------------
    db.run("UPDATE bookings SET status = 'IN_PROGRESS', actual_start_time = now() - interval '70 minutes' WHERE id = %s",
           (dated["booking_id"],))
    rec.save("simulated-visit-started", {
        "request": {"method": "SQL", "path": "bookings.status = IN_PROGRESS", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"updated": 1}},
        "note": "SIMULATED: the visit has started (a real one goes through on-my-way, arrived and start with the visit code). The completion "
                "that follows is the real caregiver action."})
    rec.call("provider-completes", "POST", f"{ACTION}/{dated['booking_id']}", token=physio2["token"], json_body={"action": "complete"})
    rec.call("visits-done", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="`done`. The provider's earning is credited through the existing earnings machinery (see the caregiver guide).")

    # --- skip -------------------------------------------------------------------------------------------------------------------------
    rec.call("error-skip-too-short-reason", "POST", f"{ADMIN}/{second_month['doctor']['id']}/skip", token=admin, expect=422,
             json_body={"reason": "x"}, note="A reason of at least three characters is required.")
    rec.call("error-support-cannot-skip", "POST", f"{ADMIN}/{second_month['doctor']['id']}/skip", token=support, expect=403,
             json_body={"reason": "Patient is away"}, note="Skipping needs `bookings.cancel`.")
    rec.call("admin-skip", "POST", f"{ADMIN}/{second_month['doctor']['id']}/skip", token=admin, json_body={"reason": "Patient is away that month"},
             note="Final. Nothing is charged, credited or refunded.")
    rec.call("error-skip-again", "POST", f"{ADMIN}/{second_month['doctor']['id']}/skip", token=admin, expect=409,
             json_body={"reason": "Patient is away that month"})
    rec.call("error-skip-done-visit", "POST", f"{ADMIN}/{phys['id']}/skip", token=admin, expect=409,
             json_body={"reason": "Too late"}, note="A visit that is done cannot be skipped.")

    # --- month end: the visit nobody dated lapses ------------------------------------------------------------------------------------------
    from app.db.models.care_package_order import CarePackageOrder

    session = sessionmaker(bind=create_engine(args.db_url))()
    order_row = session.get(CarePackageOrder, uuid.UUID(order["id"]))
    when = care_package_visits.month_ends_at(order_row, 2) + timedelta(hours=1)
    lapsed = care_package_visits.lapse_due(session, when)
    session.close()
    rec.save("lapse-sweep", {
        "request": {"method": "IN-PROCESS", "path": "app.services.care_package_visits.lapse_due", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"lapsed": lapsed}},
        "note": "SIMULATED clock: the real month-end sweep (the worker runs it twice an hour) run in this process one hour after month 2 "
                "of the order ended. The month-2 physiotherapist visit was never dated, so it lapsed; the admins who assign bookings are "
                "e-mailed (no mail is configured here)."})
    rec.call("visits-final", "GET", f"{API}/orders/{order['id']}/visits", token=patient,
             note="The whole package: month 1 `done` and `scheduled`, month 2 `skipped` and `lapsed`.")
    rec.call("admin-queue-lapsed", "GET", ADMIN, token=support, params={"status": "lapsed"},
             note="`lapsed` visits stay listed (status filter) for an admin to decide any credit by hand. Nothing is automatic.")

    stamp = {"generated_by": "scripts/capture_care_package_visits.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
             "paystack": "LOCAL FAKE (app/tests/fake_meta.py)"}
    (out / "000-index.json").write_text(json.dumps({**stamp, "captures": rec.index}, indent=2) + "\n")
    server.shutdown()
    print(f"wrote {len(rec.index)} captures to {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8001")
    p.add_argument("--db-url", default="postgresql://oakly:oakly@127.0.0.1:5433/oakly")
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--scratch", default="/tmp/oakly-care-package-visits-setup")
    p.add_argument("--paystack-port", type=int, default=9914)
    run(p.parse_args())


if __name__ == "__main__":
    main()
