"""Capture the care package ROLLOVER against a RUNNING Oakly API into docs/fe-captures/patient-care-package-rollover/.

``docs/fe-integration-guide-patient-care-package-rollover.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints; caregivers are onboarded and approved through the real
caregiver and admin endpoints. Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``); a payment is settled with a correctly signed webhook.
Light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the commands and the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_rollover \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

What is SIMULATED and labelled so in the captures: Paystack (the fake) and the passing of time: the real month rollover job
(``care_package_rollover.rollover_due_orders``, which the worker runs twice an hour) is run IN THIS PROCESS with a clock set to the
lead window of month 2 (seven days before it starts), because the real window is weeks away.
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
ADMIN = "/api/v1/admin/packages/orders"
ACTION = "/api/v1/booking/caregiver/action"
DEFAULT_OUT = "docs/fe-captures/patient-care-package-rollover"
TOTAL = 50_500_000  # Carers Basic, three months: 17,000,000 x 3 less the N5,000 discount for three months upfront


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
    db.run("UPDATE caregiver_locations SET is_available = false")  # earlier runs' caregivers must not be offered this order
    tag = uuid.uuid4().hex[:6]
    paystack = FakePaystack()
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, paystack)  # type: ignore[arg-type]

    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    support = seed_admin_session(quiet, db, env, f"support-{tag}@example.com", "support")
    people: List[Dict[str, Any]] = []
    for i, name in enumerate(("Placeholder Carer One", "Placeholder Carer Two", "Placeholder Carer Three")):
        cg = onboard_caregiver(ctx, f"cg{i}", f"carer{i}-{tag}@example.com", name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        post_location(ctx, f"cg{i}-location", cg["token"], True, offset=0.002 * (i + 1))
        people.append(cg)
    c1, c2, c3 = people

    body = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="basic", term_months=3,
                     expected_total_kobo=TOTAL)

    def new_paid_order(label: str, capture: bool) -> Dict[str, Any]:
        r = (rec if capture else quiet)
        o = r.call(f"create-order-{label}", "POST", f"{API}/orders", token=patient, expect=201,
                   json_body={**body, "idempotency_key": uuid.uuid4().hex},
                   note="Carers Basic for THREE months (two carers a month). SIMULATED Paystack (a local fake)." if capture else None).json()
        webhook(rec if capture else quiet, f"webhook-paid-{label}", secret, o["paystack_reference"], TOTAL,
                "The right amount: paid, active, month 1 staffed.", fees=25_000)
        return o

    # --- month 1: two carers accept ----------------------------------------------------------------------------------------------------
    o1 = new_paid_order("one", True)
    team = quiet.call("t", "GET", f"{API}/orders/{o1['id']}", token=patient).json()["care_team"]
    rec.call("carer-one-accepts", "POST", f"{ACTION}/{team[0]['booking_id']}", token=c1["token"], json_body={"action": "accept"})
    rec.call("carer-two-accepts", "POST", f"{ACTION}/{team[1]['booking_id']}", token=c2["token"], json_body={"action": "accept"})
    rec.call("order-before-rollover", "GET", f"{API}/orders/{o1['id']}", token=patient,
             note="Month 1 is full. Only month 1 exists: months 2 and 3 are created by the rollover job when their time comes.")

    # --- a second order where only carer 1's position was ever filled ---------------------------------------------------------------------
    o2 = new_paid_order("two", False)
    team2 = quiet.call("t2", "GET", f"{API}/orders/{o2['id']}", token=patient).json()["care_team"]
    quiet.call("c3-accepts-first", "POST", f"{ACTION}/{team2[0]['booking_id']}", token=c3["token"], json_body={"action": "accept"})

    # --- the clock reaches the lead window of month 2: the real job runs ------------------------------------------------------------------
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.models.care_package_order import CarePackageOrder
    from app.services import care_package_rollover, care_package_visits

    session = sessionmaker(bind=create_engine(args.db_url))()  # the app's own SessionLocal points at this script's placeholder URL
    order_row = session.get(CarePackageOrder, uuid.UUID(o1["id"]))
    start2, _ = care_package_visits.month_window(order_row, 2)
    clock = datetime.combine(start2 - timedelta(days=7), datetime.min.time()) + timedelta(hours=9)
    early = care_package_rollover.rollover_due_orders(session, clock - timedelta(days=1))
    rolled = care_package_rollover.rollover_due_orders(session, clock)
    again = care_package_rollover.rollover_due_orders(session, clock)
    session.close()
    rec.save("rollover-job", {
        "request": {"method": "IN-PROCESS", "path": "app.services.care_package_rollover.rollover_due_orders", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {
            "orders_rolled_a_day_before_the_window": early, "orders_rolled_in_the_window": rolled, "orders_rolled_on_a_second_run": again}},
        "note": f"SIMULATED clock: the real rollover job (the worker runs it twice an hour) run in this process with the clock at {clock.isoformat()}Z, "
                "seven days before month 2 starts. A day earlier nothing is due; in the window it staffs month 2 of every running multi-month "
                "order; run again it creates nothing. (`orders_rolled_in_the_window` counts every running order of the database, "
                "including earlier runs of this script.)"})

    # --- what each side sees ---------------------------------------------------------------------------------------------------------
    rec.call("order-after-rollover", "GET", f"{API}/orders/{o1['id']}", token=patient,
             note="Month 2 is there: each position is `filled` by the SAME caregiver who held it in month 1 (pre-assigned: they were still "
                  "approved, active and held the skill). `staffing` still describes the CURRENT month, month 1.")
    rec.call("order-after-rollover-partly-filled", "GET", f"{API}/orders/{o2['id']}", token=patient,
             note="A second order where only carer 1's position was ever filled: month 2's carer 1 continues with the same person, carer 2's "
                  "position had nobody, so it is `open` and offered through the ordinary dispatch.")
    rec.call("carer-notifications", "GET", "/api/v1/booking/caregiver/notifications", token=c1["token"], params={"limit": 3},
             note="The caregiver who continues gets one notice (title `Your care package continues`, `response` `continued`). It is not a new "
                  "request: there is nothing to accept. They can still leave through the usual cancel.")
    rec.call("admin-order-detail", "GET", f"{ADMIN}/{o1['id']}", token=support,
             note="The admin order detail lists every slot of every month; month 2's two are `filled` with the same people.")

    stamp = {"generated_by": "scripts/capture_care_package_rollover.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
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
    p.add_argument("--scratch", default="/tmp/oakly-care-package-rollover-setup")
    p.add_argument("--paystack-port", type=int, default=9916)
    run(p.parse_args())


if __name__ == "__main__":
    main()
