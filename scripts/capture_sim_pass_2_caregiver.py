"""Live captures for the caregiver simulator pass 2 backend fixes (FE guide ``docs/fe-integration-guide-sim-pass-2-caregiver.md``):

* M-2: the caregiver's booking views carry ``actual_start_time`` (top level, and inside ``visit_day`` for a series day);
* M-1: a care package slot whose sibling slot the caregiver already holds leaves her New Request list and her notifications.

Run against a RUNNING API on a scratch database (light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py``
for the scratch env file; it needs ``PAYSTACK_BASE_URL=http://127.0.0.1:<--paystack-port>``):

    OAKLY_ENV_FILE=/path/scratch.env poetry run uvicorn app.main:app --port 8071
    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_sim_pass_2_caregiver \\
        --base-url http://127.0.0.1:8071 --db-url <scratch db url> --env-file /path/scratch.env

Every response saved is a real HTTP answer of that API. People are registered, onboarded and approved through the endpoints; the admin
user is seeded (nothing creates the first one). Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``); payments are settled by a correctly
signed webhook sent to the API's own route. What is NOT an API call is labelled ``SQL``: moving the package's first visit day to start in
ten minutes (it stands in for waiting until the visit day; the start gate opens 60 minutes before a day begins), and reading the stored
start stamps the short-visit hold uses. Placeholder data only. Re-running replaces every ``*.json`` in the output folder.
"""

import argparse
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

from scripts.capture_arrival_earning import observe
from scripts.capture_care_package_orders import webhook
from scripts.capture_care_package_staffing import TOTAL, order_body
from scripts.capture_caregiver_flow import (
    DB, Ctx, FakePaystack, Recorder, approve_caregiver, onboard_caregiver, pay_booking, post_location, read_env,
    register_verify_login, seed_admin_session, serve_fake_paystack)

BOOKING = "/api/v1/booking"
ACTION = f"{BOOKING}/caregiver/action"
PACKAGES = "/api/v1/packages"
DEFAULT_OUT = "docs/fe-captures/sim-pass-2-caregiver"


def next_tuesday() -> date:
    """A Tuesday start keeps the first visit on the start day (the slots visit on weekdays only)."""
    tomorrow = date.today() + timedelta(days=1)
    return tomorrow + timedelta(days=(1 - tomorrow.weekday()) % 7)


def stamps(db: DB, booking_id: str) -> List[Dict[str, Any]]:
    rows = db.run("SELECT b.status, b.actual_start_time, d.day_index, d.status, d.actual_start_time FROM bookings b "
                  "LEFT JOIN booking_visit_days d ON d.booking_id = b.id WHERE b.id = %s ORDER BY d.day_index", (booking_id,))
    iso = lambda v: v.isoformat() if v else None  # noqa: E731
    return [{"booking_status": s, "booking_actual_start_time": iso(a), "day_index": i, "day_status": ds, "day_actual_start_time": iso(da)}
            for (s, a, i, ds, da) in rows]


def run(args) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    env = read_env(args.env_file)
    scratch = Path(args.scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    quiet, rec = Recorder(args.base_url, scratch), Recorder(args.base_url, out)
    quiet.quiet = True
    db = DB(args.db_url)
    tag = uuid.uuid4().hex[:6]
    paystack = FakePaystack()
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, paystack)  # type: ignore[arg-type]

    # --- people (not captured) -------------------------------------------------------------------------------------------------------
    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    carers: List[Dict[str, Any]] = []
    for i, name in enumerate(("Placeholder Carer One", "Placeholder Carer Two")):
        cg = onboard_caregiver(ctx, f"cg{i}", f"carer{i}-{tag}@example.com", name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        post_location(ctx, f"cg{i}-location", cg["token"], True, offset=0.002 * (i + 1))
        carers.append(cg)
    one, two = carers[0]["token"], carers[1]["token"]

    # --- M-1: one carer holds slot 1 of a package; slot 2 leaves HER lists, not the other carer's ---------------------------------
    order = quiet.call("create-order", "POST", f"{PACKAGES}/orders", token=patient, expect=201,
                       json_body=order_body(starts_on=next_tuesday().isoformat())).json()
    webhook(quiet, "pay-order", env["PAYSTACK_SECRET_KEY"], order["paystack_reference"], TOTAL, "", fees=25_000)
    team = quiet.call("order", "GET", f"{PACKAGES}/orders/{order['id']}", token=patient).json()["care_team"]
    slot1, slot2 = team[0]["booking_id"], team[1]["booking_id"]
    rec.call("m1-carer-one-new-requests-before", "GET", f"{BOOKING}/caregiver/bookings", token=one, params={"status": "new_requests"},
             note="Before anyone accepts: both slots of the package month are offered to Carer One (wave 1 goes to everyone eligible).")
    rec.call("m1-carer-one-accepts-slot-1", "POST", f"{ACTION}/{slot1}", token=one, json_body={"action": "accept"},
             note="Carer One takes slot 1.")
    rec.call("m1-carer-one-new-requests-after", "GET", f"{BOOKING}/caregiver/bookings", token=one, params={"status": "new_requests"},
             note="FIXED (M-1): slot 2 is gone. It is a sibling of the slot she holds, which accept refuses. Slot 1 is hers now, so it "
                  "is not a request either.")
    rec.call("m1-carer-one-notifications-after", "GET", f"{BOOKING}/caregiver/notifications", token=one,
             note="FIXED (M-1): only her own slot's offer is left (`response` \"accept\"). The unanswered offer of the sibling slot is "
                  "dropped; an offer she ANSWERED (accepted or declined) would stay as history.")
    rec.call("m1-carer-two-new-requests-after", "GET", f"{BOOKING}/caregiver/bookings", token=two, params={"status": "new_requests"},
             note="Carer Two holds nothing in this package: slot 2 is still hers to take.")
    rec.call("m1-carer-two-notifications-after", "GET", f"{BOOKING}/caregiver/notifications", token=two,
             note="Carer Two: slot 1's offer was auto-declined when Carer One took it (`response` \"auto_declined\"); slot 2's offer is "
                  "still open (`response` null).")
    rec.call("m1-carer-one-accepts-slot-2-refused", "POST", f"{ACTION}/{slot2}", token=one, expect=403, json_body={"action": "accept"},
             note="Unchanged (CG-M): if the app still holds an old copy of the offer, accept is refused with this sentence. `detail` is a "
                  "PLAIN STRING on the accept action.")

    # --- M-2, a series day (the package slot Carer One holds) ----------------------------------------------------------------------
    soon = datetime.utcnow() + timedelta(minutes=10)
    db.run("UPDATE booking_visit_days SET starts_at = %s, ends_at = %s WHERE booking_id = %s AND day_index = 1",
           (soon, soon + timedelta(hours=4), slot1))
    db.run("UPDATE bookings SET scheduled_date = %s, scheduled_end_date = %s WHERE id = %s", (soon, soon + timedelta(hours=4), slot1))
    observe(rec, "m2-series-sql-move-day-1", "UPDATE booking_visit_days SET starts_at = now() + 10 min ... WHERE day_index = 1 (and the "
            "booking's mirrored window)", stamps(db, slot1)[:2],
            "SQL, not an API call: the first visit day is moved to start in ten minutes, so it can be started now. It stands in for waiting "
            "until the visit day. Nothing has started: every start stamp is null.")
    rec.call("m2-series-detail-before-start", "GET", f"{BOOKING}/booking/{slot1}", token=one,
             note="Before the start: `actual_start_time` is null at the top level and inside `visit_day`.")
    code = quiet.call("visit-code", "GET", f"{BOOKING}/booking/{slot1}", token=patient).json()["visit_code"]
    rec.call("m2-series-start-day-1", "POST", f"{ACTION}/{slot1}", token=one, json_body={"action": "start", "visit_code": code},
             note="The start, with the visit code the family reads out (a placeholder in this file). The action response "
                  "already carries the start at both levels.")
    rec.call("m2-series-detail-after-reload", "GET", f"{BOOKING}/booking/{slot1}", token=one,
             note="FIXED (M-2): what the app reads after a reload. `visit_day.actual_start_time` (the day's own start) and the top-level "
                  "`actual_start_time` are the same moment, the one the short-visit hold is judged from.")
    rec.call("m2-series-in-progress-list", "GET", f"{BOOKING}/caregiver/bookings", token=one, params={"status": "in_progress"},
             note="The bookings list carries the same two values.")
    observe(rec, "m2-series-sql-stored-stamps", "SELECT bookings.actual_start_time, booking_visit_days.actual_start_time ... (slot 1)",
            stamps(db, slot1)[:2],
            "SQL, read only: the stored stamps. Day 1's `day_actual_start_time` is the value the API returned above (the hold for a "
            "series day reads the day row).")
    rec.call("m2-series-patient-detail", "GET", f"{BOOKING}/booking/{slot1}", token=patient,
             note="The family's view of the same booking: top-level `actual_start_time` is null and `visit_day` has NO `actual_start_time` "
                  "key (caregiver views of their own booking only).")
    rec.call("m2-series-complete-day-1", "POST", f"{ACTION}/{slot1}", token=one, json_body={"action": "complete"},
             note="Day 1 is completed straight away (a short day, here only to reach day 2). The series moves to day 2 (`accepted`): both "
                  "`actual_start_time` values are null again. Before this fix the action response carried DAY 1's start at the top level "
                  "here (the booking row keeps it until day 2 is started).")
    rec.call("m2-series-detail-day-2", "GET", f"{BOOKING}/booking/{slot1}", token=one,
             note="Day 2, not started: null at both levels. The app must not time a clock-out from yesterday's start.")
    observe(rec, "m2-series-sql-stamps-day-2", "SELECT bookings.actual_start_time, booking_visit_days.actual_start_time ... (slot 1)",
            stamps(db, slot1)[:2],
            "SQL, read only: the booking row still holds day 1's start (`booking_actual_start_time`); the API shows day 2's (null).")

    # --- M-2, an ordinary booking ----------------------------------------------------------------------------------------------------
    quiet.http.post("/api/v1/booking-settings/", headers={"Authorization": f"Bearer {admin}"},
                    json={"base_fee": 5000.0, "platform_fee_percent": 10.0, "multipliers": {"nurse": 1.0, "caregiver": 0.8},
                          "reason": "Placeholder: first pricing version"})  # a fresh database has no price yet (ignored when it has)
    start = (datetime.utcnow() + timedelta(minutes=50)).strftime("%Y-%m-%dT%H:%M:%S")
    made = quiet.call("create", "POST", f"{BOOKING}/create", token=patient, json_body={
        "service_type": "nurse", "assistance_type": "Placeholder assistance", "duration_hours": 2, "scheduled_date": start,
        "patient_address": "12 Placeholder Street, Lekki", "patient_latitude": 6.4474, "patient_longitude": 3.4723,
        "patient_city": "Lagos", "patient_state": "Lagos", "booking_for": "myself"}).json()
    bid = made["id"]
    (ref, amount) = db.run("SELECT paystack_reference, total_amount_kobo FROM bookings WHERE id = %s", (bid,))[0]
    pay_booking(ctx, {"reference": ref, "amount_kobo": amount}, "pay-booking")
    rec.call("m2-ordinary-accept", "POST", f"{ACTION}/{bid}", token=two, json_body={"action": "accept"},
             note="An ordinary (one-visit) booking, accepted by Carer Two. `actual_start_time` null; `visit_day` null (not a series).")
    code = quiet.call("visit-code-2", "GET", f"{BOOKING}/booking/{bid}", token=patient).json()["visit_code"]
    rec.call("m2-ordinary-start", "POST", f"{ACTION}/{bid}", token=two, json_body={"action": "start", "visit_code": code})
    rec.call("m2-ordinary-detail-after-reload", "GET", f"{BOOKING}/booking/{bid}", token=two,
             note="FIXED (M-2): Job Details after a reload carries `actual_start_time` (UTC, no offset in the string, like every "
                  "timestamp of this API).")
    rec.call("m2-ordinary-in-progress-list", "GET", f"{BOOKING}/caregiver/bookings", token=two, params={"status": "in_progress"})
    rec.call("m2-ordinary-notifications", "GET", f"{BOOKING}/caregiver/notifications", token=two,
             note="The notification list's embedded `booking` carries it too.")
    observe(rec, "m2-ordinary-sql-stored-stamp", "SELECT actual_start_time FROM bookings WHERE id = <the ordinary booking>",
            stamps(db, bid)[:1], "SQL, read only: the column the short-visit hold of an ordinary booking reads (`earnings.is_short_visit`).")
    rec.call("m2-ordinary-patient-detail", "GET", f"{BOOKING}/booking/{bid}", token=patient,
             note="The family's view: `actual_start_time` null.")

    for f in out.glob("*.json"):  # the visit codes typed in the start requests become a labelled placeholder
        doc = json.loads(f.read_text())
        body = doc.get("request", {}).get("body")
        if isinstance(body, dict) and "visit_code" in body:
            body["visit_code"] = "<4-digit visit code from the family>"
            f.write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    (out / "000-index.json").write_text(json.dumps(rec.index, indent=2) + "\n")
    server.shutdown()
    print(f"captured {len(rec.index)} files into {out}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", required=True)
    p.add_argument("--db-url", required=True)
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--scratch", default="/tmp/oakly-capture-scratch")
    p.add_argument("--paystack-port", type=int, default=9971)
    run(p.parse_args())


if __name__ == "__main__":
    main()
