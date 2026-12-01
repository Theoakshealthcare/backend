"""Capture the care package STAFFING flow against a RUNNING Oakly API into docs/fe-captures/patient-care-package-staffing/.

``docs/fe-integration-guide-patient-care-package-staffing.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints (the OTP is read from the database because no email is
configured); caregivers are onboarded and approved through the real caregiver and admin endpoints. Paystack is a LOCAL FAKE
(``app/tests/fake_meta.py``) the API reaches through ``PAYSTACK_BASE_URL``: nothing here proves a live Paystack account. A payment is settled
with a correctly signed ``charge.success`` webhook sent to the API's own webhook route, which is what creates the slots and the child bookings.
Light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the exact commands and the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_staffing \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

What is SIMULATED and labelled so in the captures: Paystack itself (the fake), and the passing of the dispatch escalation window (the real
``dispatch.dispatch_tick`` is run in this process with a clock 31 minutes ahead, as the worker's cron would after that time).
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
DEFAULT_OUT = "docs/fe-captures/patient-care-package-staffing"
ACTION = "/api/v1/booking/caregiver/action"
TOTAL = 17_000_000  # Carers Basic, one month


def order_body(**kw: Any) -> Dict[str, Any]:
    return base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, expected_total_kobo=TOTAL, **kw)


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
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    support = seed_admin_session(quiet, db, env, f"support-{tag}@example.com", "support")
    carers: List[Dict[str, Any]] = []
    for i, name in enumerate(("Placeholder Carer One", "Placeholder Carer Two", "Placeholder Carer Three")):
        cg = onboard_caregiver(ctx, f"cg{i}", f"carer{i}-{tag}@example.com", name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        post_location(ctx, f"cg{i}-location", cg["token"], True, offset=0.002 * (i + 1))
        carers.append(cg)
    c1, c2, c3 = carers

    def pay(order: Dict[str, Any], label: str, note: str, capture: bool = True) -> None:
        webhook(rec if capture else quiet, label, secret, order["paystack_reference"], TOTAL, note, fees=25_000)

    def team(order: Dict[str, Any]) -> List[Dict[str, Any]]:
        return quiet.call("team", "GET", f"{API}/orders/{order['id']}", token=patient).json()["care_team"]

    # --- an unpaid order has no team --------------------------------------------------------------------------------------------------
    o1 = rec.call("create-order-unpaid", "POST", f"{API}/orders", token=patient, expect=201, json_body=order_body(),
                  note="Carers Basic, one month. Unpaid: `staffing` is null and `care_team` is empty. SIMULATED Paystack (a local fake).").json()

    # --- paying staffs it -------------------------------------------------------------------------------------------------------------
    pay(o1, "webhook-paid", "The right amount: the order is paid and active, and its first month is staffed in the same step: two slots, "
        "two child bookings, wave 1 of the normal dispatch.")
    paid = rec.call("get-order-paid", "GET", f"{API}/orders/{o1['id']}", token=patient,
                    note="Two carer positions, both `open` (being offered). `booking_id` is the child booking: the visit code, chat and tracking "
                         "are read through it like any booking.").json()
    first, second = paid["care_team"][0], paid["care_team"][1]
    pay(o1, "webhook-replay", "The same event again (Paystack retries): nothing changes, no second set of slots.")
    again = rec.call("get-order-after-replay", "GET", f"{API}/orders/{o1['id']}", token=patient,
                     note="Identical to the paid order above.").json()
    assert paid["care_team"] == again["care_team"], "a replayed webhook changed the care team"

    # --- what a caregiver sees --------------------------------------------------------------------------------------------------------
    rec.call("caregiver-notifications", "GET", "/api/v1/booking/caregiver/notifications", token=c1["token"],
             note="The offer. The notification `message` says it is a package slot, its month, the term and how many are needed. `title` is "
                  "`New care package slot` (an ordinary offer says `New Booking Request`).")
    rec.call("caregiver-new-requests", "GET", "/api/v1/booking/caregiver/bookings", token=c1["token"], params={"status": "new_requests"},
             note="The child bookings offered to this caregiver, as the app lists any new request (`recurrence` carries the visit days).")

    # --- accepting --------------------------------------------------------------------------------------------------------------------
    rec.call("caregiver-one-accepts-first-slot", "POST", f"{ACTION}/{first['booking_id']}", token=c1["token"], json_body={"action": "accept"})
    rec.call("get-order-partly-staffed", "GET", f"{API}/orders/{o1['id']}", token=patient,
             note="One position `filled` with the caregiver's name, the other still `open`: `staffing` is `partial`.")
    rec.call("error-same-caregiver-second-slot", "POST", f"{ACTION}/{second['booking_id']}", token=c1["token"], expect=403,
             json_body={"action": "accept"},
             note="The same caregiver was offered both slots (wave 1 went to everyone eligible). One provider never holds two slots of an order: "
                  "refused. NOTE the body: `detail` is a PLAIN STRING here (the caregiver accept action's long-standing shape).")
    rec.call("caregiver-two-accepts-second-slot", "POST", f"{ACTION}/{second['booking_id']}", token=c2["token"], json_body={"action": "accept"})
    full = rec.call("get-order-fully-staffed", "GET", f"{API}/orders/{o1['id']}", token=patient,
                    note="Both positions `filled`: `staffing` is `full`.").json()
    assert full["staffing"] == "full"

    # --- admin ------------------------------------------------------------------------------------------------------------------------
    rec.call("admin-order-detail", "GET", f"{ADMIN}/{o1['id']}", token=support,
             note="A Support admin (`bookings.read`): the staffing state and every slot, with the provider's pay for the month, the child "
                  "booking code and its dispatch state. Slots still needing a caregiver come first.")

    # --- the admin cannot give one caregiver two slots --------------------------------------------------------------------------------
    o2 = quiet.call("create-2", "POST", f"{API}/orders", token=patient, expect=201, json_body=order_body()).json()
    pay(o2, "paid-2", "", capture=False)
    slots2 = team(o2)
    quiet.call("c3-accepts", "POST", f"{ACTION}/{slots2[0]['booking_id']}", token=c3["token"], json_body={"action": "accept"})
    (cg3_id,) = db.run("SELECT c.id FROM caregivers c JOIN users u ON u.id = c.user_id WHERE u.email = %s", (c3["email"],))[0]
    rec.call("error-admin-assign-second-slot", "POST", f"/api/v1/admin/bookings/{slots2[1]['booking_id']}/assign", token=admin, expect=409,
             json_body={"caregiver_id": str(cg3_id), "reason": "Manual assignment", "force": True},
             note="An admin assigns the caregiver who already holds slot 1 of this order to slot 2: refused.")

    # --- nobody takes a slot ----------------------------------------------------------------------------------------------------------
    o3 = quiet.call("create-3", "POST", f"{API}/orders", token=patient, expect=201, json_body=order_body()).json()
    pay(o3, "paid-3", "", capture=False)
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.services.dispatch import dispatch_tick

    session = sessionmaker(bind=create_engine(args.db_url))()  # the app's own SessionLocal points at this script's placeholder URL
    advanced = dispatch_tick(session, now=datetime.utcnow() + timedelta(minutes=31))
    session.close()
    rec.save("dispatch-tick-unmatched", {
        "request": {"method": "IN-PROCESS", "path": "app.services.dispatch.dispatch_tick", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"advanced": advanced}},
        "note": "SIMULATED clock: the real dispatch tick (the worker runs it every minute) run in this process 31 minutes after the order was paid."})
    rec.call("get-order-unfilled", "GET", f"{API}/orders/{o3['id']}", token=patient,
             note="Dispatch ended without an acceptance: the slots are `unfilled` (in the admin unmatched queue). The patient app keeps saying "
                  "\"we are finding your carers\"; `unfilled`, `open` and `replacing` all mean that.")
    rec.call("admin-order-detail-unfilled", "GET", f"{ADMIN}/{o3['id']}", token=support)

    # --- slice 4b: the admin side ---------------------------------------------------------------------------------------------------
    rec.call("admin-unmatched-queue", "GET", "/api/v1/admin/bookings/unmatched", token=support, params={"limit": 2},
             note="The existing unmatched queue now labels a package slot: `package` carries the order code and the slot (null for an ordinary "
                  "booking). A Support admin: names and phones are masked.")
    rec.call("admin-staffing-queue", "GET", "/api/v1/admin/packages/staffing-queue", token=support, params={"limit": 3},
             note="Every slot of a paid, running order that still needs a caregiver, most urgent first (`unfilled`, then `replacing`, then "
                  "`open`), soonest visit first within each. `booking_id` is what the existing assign action takes.")
    rec.call("admin-staffing-queue-unfilled", "GET", "/api/v1/admin/packages/staffing-queue", token=support, params={"status": "unfilled"})
    rec.call("error-admin-staffing-queue-bad-status", "GET", "/api/v1/admin/packages/staffing-queue", token=support, expect=422,
             params={"status": "done"}, note="Only `unfilled`, `replacing` and `open` are queue states. Plain FastAPI 422 (`detail` is a LIST).")
    c4 = onboard_caregiver(ctx, "cg4", f"nurse-only-{tag}@example.com", "Placeholder Nurse Only", capture=False)
    approve_caregiver(ctx, admin, c4, capture=False)
    (cg4_id,) = db.run("SELECT c.id FROM caregivers c JOIN users u ON u.id = c.user_id WHERE u.email = %s", (c4["email"],))[0]
    db.run("DELETE FROM caregiver_skills WHERE caregiver_id = %s AND service_type = 'caregiver'", (str(cg4_id),))
    queue = quiet.call("q", "GET", "/api/v1/admin/packages/staffing-queue", token=support, params={"status": "unfilled"}).json()["items"]
    target = queue[0]["booking_id"]
    rec.call("error-admin-assign-wrong-skill", "POST", f"/api/v1/admin/bookings/{target}/assign", token=admin, expect=409,
             json_body={"caregiver_id": str(cg4_id), "reason": "Manual assignment", "force": True},
             note="A carer slot needs the `caregiver` skill. This caregiver was approved for nursing only (the capture removed the other skill in "
                  "the database). Refused, forced or not. `detail` is a plain string (the assign action's shape).")
    (cg1_id,) = db.run("SELECT c.id FROM caregivers c JOIN users u ON u.id = c.user_id WHERE u.email = %s", (c1["email"],))[0]
    rec.call("admin-assign-matching-skill", "POST", f"/api/v1/admin/bookings/{target}/assign", token=admin,
             json_body={"caregiver_id": str(cg1_id), "reason": "Manual assignment", "force": False},
             note="A caregiver with the skill: the slot is OFFERED to them (they still accept). `notified_caregivers` is 1.")
    rec.call("caregiver-accepts-assigned-slot", "POST", f"{ACTION}/{target}", token=c1["token"], json_body={"action": "accept"})
    (assigned_order,) = db.run("SELECT s.order_id FROM care_package_slots s WHERE s.booking_id = %s", (target,))[0]
    rec.call("admin-order-detail-after-assign", "GET", f"{ADMIN}/{assigned_order}", token=support,
             note="`staffed_months` lists the months in which a caregiver took a position and `refund_needs_finance_review` is true from then "
                  "on: the console must warn before any refund of this order (there is no order refund endpoint yet).")
    rec.call("admin-order-detail-fully-staffed", "GET", f"{ADMIN}/{o1['id']}", token=support,
             note="The fully staffed order of the first half of this flow: same two fields.")

    # --- the structured package marker (kept at the END so the numbers of the captures above do not move) -------------------------------
    o4 = quiet.call("create-4", "POST", f"{API}/orders", token=patient, expect=201, json_body=order_body()).json()
    pay(o4, "paid-4", "", capture=False)
    rec.call("caregiver-home-open-offers", "GET", "/api/v1/caregiver/home", token=c1["token"],
             note="The home screen. `open_offers` are offers the caregiver holds but has not accepted; `upcoming_visits` (and `today_visits`) are "
                  "jobs they accepted (this caregiver accepted the first slot of two orders). Each package item carries `package`; an ordinary "
                  "offer or visit has `package: null`. `package` has no money, no order id or code and no patient. The whole body is kept: the "
                  "guide shows one item of each list.")
    rec.call("caregiver-accepted-booking-detail", "GET", f"/api/v1/booking/booking/{first['booking_id']}", token=c1["token"],
             note="The caregiver's own booking detail after accepting the first slot of the first order (capture 008). Same `package` object as "
                  "on the offer. The guide trims the body.")
    rec.call("patient-own-booking-detail", "GET", f"/api/v1/booking/booking/{first['booking_id']}", token=patient,
             note="The PATIENT reading the same child booking: the same `package` object, and `total_amount`, `service_fee`, `platform_fee` "
                  "are 0.0 (the provider's share is never shown to the patient). The guide trims the body.")

    stamp = {"generated_by": "scripts/capture_care_package_staffing.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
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
    p.add_argument("--scratch", default="/tmp/oakly-care-package-staffing-setup")
    p.add_argument("--paystack-port", type=int, default=9912)
    run(p.parse_args())


if __name__ == "__main__":
    main()
