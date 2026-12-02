"""Capture the care package SLOT NOBODY FILLS against a RUNNING Oakly API into docs/fe-captures/care-package-unfilled-slot/.

``docs/fe-integration-guide-care-package-unfilled-slot.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints; the caregiver is onboarded and approved through the real
caregiver and admin endpoints and accepts through the real action route. Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``); a payment is
settled with a correctly signed webhook. Light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the
commands and the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_unfilled \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

What is SIMULATED and labelled so in the captures: Paystack (the fake); the passing of time (each order's term, its child bookings' visit
days and the time the carer accepted are moved back by whole weeks with a database update, so the weekday pattern is unchanged, then the
real sweep ``care_package_unfilled.sweep`` the worker runs twice an hour is run in this process); the admin e-mail (no mail provider is
configured, so it is logged, not sent).
"""

import argparse
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict

from scripts.capture_care_package_orders import base_body, webhook
from scripts.capture_caregiver_flow import (
    DB, LAT, LON, Ctx, FakePaystack, Recorder, approve_caregiver, onboard_caregiver, post_location, read_env,
    register_verify_login, seed_admin_session, serve_fake_paystack)

API = "/api/v1/packages"
ADMIN = "/api/v1/admin/packages/orders"
QUEUE = "/api/v1/admin/packages/staffing-queue"
REFUNDS = "/api/v1/admin/refunds"
ACTION = "/api/v1/booking/caregiver/action"
DEFAULT_OUT = "docs/fe-captures/care-package-unfilled-slot"
BASIC_3 = 50_500_000  # Carers Basic, three months: 17,000,000 x 3 less the N5,000 discount for three months upfront
BASIC_1 = 17_000_000


def shift_back(db: DB, order_id: str, days: int) -> None:
    """SIMULATED time: move an order's term, its slot children (recurrence, visit days, window) and any acceptance ``days`` earlier."""
    assert days % 7 == 0, "whole weeks only: the weekday pattern of the visit days must not change"
    db.run("UPDATE care_package_orders SET starts_on = starts_on - %s, ends_on = ends_on - %s WHERE id = %s", (days, days, order_id))
    rows = db.run("SELECT b.id, b.recurrence FROM bookings b JOIN care_package_slots s ON s.booking_id = b.id WHERE s.order_id = %s", (order_id,))
    for booking_id, recipe in rows:
        recipe = dict(recipe)
        for key in ("start_date", "end_date"):
            recipe[key] = (date.fromisoformat(recipe[key]) - timedelta(days=days)).isoformat()
        db.run("UPDATE bookings SET recurrence = %s, scheduled_date = scheduled_date - make_interval(days => %s), "
               "scheduled_end_date = scheduled_end_date - make_interval(days => %s) WHERE id = %s",
               (json.dumps(recipe), days, days, booking_id))
        db.run("UPDATE booking_visit_days SET day_date = day_date - %s, starts_at = starts_at - make_interval(days => %s), "
               "ends_at = ends_at - make_interval(days => %s) WHERE booking_id = %s", (days, days, days, booking_id))
    db.run("UPDATE care_package_slots SET filled_at = filled_at - make_interval(days => %s), "
           "first_filled_at = first_filled_at - make_interval(days => %s) WHERE order_id = %s AND filled_at IS NOT NULL",
           (days, days, order_id))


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
    db.run("UPDATE caregiver_locations SET is_available = false")
    tag = uuid.uuid4().hex[:6]
    paystack = FakePaystack()
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, paystack)  # type: ignore[arg-type]

    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    stranger = register_verify_login(ctx, "s", f"stranger-{tag}@example.com", "Placeholder Stranger", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    support = seed_admin_session(quiet, db, env, f"support-{tag}@example.com", "support")
    carer = onboard_caregiver(ctx, "cg0", f"carer0-{tag}@example.com", "Placeholder Carer One", capture=False)
    approve_caregiver(ctx, admin, carer, capture=False)
    post_location(ctx, "cg0-location", carer["token"], True, offset=0.002)
    basic3 = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="basic", term_months=3,
                       expected_total_kobo=BASIC_3)
    basic1 = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="basic", term_months=1,
                       expected_total_kobo=BASIC_1)

    def new_order(label: str, body: Dict[str, Any], total: int) -> Dict[str, Any]:
        o = quiet.call(f"create-order-{label}", "POST", f"{API}/orders", token=patient, expect=201,
                       json_body={**body, "idempotency_key": uuid.uuid4().hex}).json()
        webhook(quiet, f"webhook-paid-{label}", secret, o["paystack_reference"], total, "paid", fees=25_000)
        paystack.paid.add(o["paystack_reference"])
        return o

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.services import care_package_unfilled

    session = sessionmaker(bind=create_engine(args.db_url))()

    def sweep(name: str, note: str) -> None:
        processed = care_package_unfilled.sweep(session)
        rec.save(name, {
            "request": {"method": "IN-PROCESS", "path": "app.services.care_package_unfilled.sweep", "auth": None, "body": None},
            "response": {"status_code": None, "headers": {}, "body": {"orders_processed": processed}},
            "note": note})

    # --- A: Carers Basic, 3 months; carer 1 takes place 1 on day one, nobody ever takes place 2 ------------------------------------------
    a = new_order("a", basic3, BASIC_3)
    team = quiet.call("team-a", "GET", f"{API}/orders/{a['id']}", token=patient).json()["care_team"]
    place1 = team[0]
    quiet.call("accept-a1", "POST", f"{ACTION}/{place1['booking_id']}", token=carer["token"], json_body={"action": "accept"})
    shift_back(db, a["id"], 21)
    sweep("sweep-a", "SIMULATED time: order A's term, its child bookings and the carer's acceptance were moved back 21 days (database update), "
                     "so today is day 21 of month 1 and place 2 has waited 20 whole days. Then the real sweep (the worker runs it twice an hour) "
                     "ran here: it counted the days, moved the end date, sent the alert and the refund-option notices once.")
    rec.call("patient-order-extended", "GET", f"{API}/orders/{a['id']}", token=patient,
             note="`extension_days` 20: `ends_on` moved 20 days past the term as bought. Nothing was charged or refunded.")
    view = rec.call("patient-unfilled-slots", "GET", f"{API}/orders/{a['id']}/unfilled-slots", token=patient,
                    note="Place 1 was filled (`slot_filled`); place 2 was never filled and has waited past `cancel_opens_on`: it can be cancelled "
                         "for `refund_kobo` (a suggestion). Not every place is empty, so the whole-order option is blocked.").json()
    slot1 = next(p["slot_id"] for p in view["positions"] if p["ordinal"] == 1)
    slot2 = next(p["slot_id"] for p in view["positions"] if p["ordinal"] == 2)
    rec.call("patient-notices", "GET", "/api/v1/patient/notifications", token=patient, params={"limit": 4},
             note="The in-app notices of the sweep, newest first: the refund option and the alert (`type` `package_staffing`, `data.target` `package_order`).")
    rec.call("admin-queue-overdue", "GET", QUEUE, token=admin, params={"overdue": "true"},
             note="The admin staffing queue, only the places the alert fired for: `overdue`, `unstaffed_days`, `refund_option_open`.")
    rec.call("admin-order-detail", "GET", f"{ADMIN}/{a['id']}", token=admin,
             note="Trimmed in the guide to `extension_days`, `ends_on` and the month-1 slots with their new fields.")
    rec.call("admin-unfilled-slots", "GET", f"{ADMIN}/{a['id']}/unfilled-slots", token=admin, note="The same view as the patient's (`bookings.read`).")
    rec.call("cancel-filled-place", "POST", f"{API}/orders/{a['id']}/slots/{slot1}/cancel", token=patient, expect=409, json_body={},
             note="A place someone took cannot be cancelled this way.")
    rec.call("cancel-other-patient", "POST", f"{API}/orders/{a['id']}/slots/{slot2}/cancel", token=stranger, expect=404, json_body={},
             note="Another patient's order is not found (never a 403).")
    rec.call("cancel-place", "POST", f"{API}/orders/{a['id']}/slots/{slot2}/cancel", token=patient, json_body={"reason": "Waited too long"},
             note="Place 2 is cancelled for the rest of the package and a refund REQUEST is raised for Oakly to approve. Its waiting days no longer "
                  "extend the package (`extension_days` back to 0: place 1 lost none).")
    rec.call("cancel-place-again", "POST", f"{API}/orders/{a['id']}/slots/{slot2}/cancel", token=patient, json_body={},
             note="The same call again changes nothing.")
    rec.call("admin-refund-queue", "GET", REFUNDS, token=admin, params={"order_id": a["id"]},
             note="The request is in the existing refund queue, keyed to the order, reason `no_caregiver_found`.")

    # --- B: Carers Basic, 1 month; nobody ever takes either place -------------------------------------------------------------------------
    b = new_order("b", basic1, BASIC_1)
    shift_back(db, b["id"], 21)
    sweep("sweep-b", "SIMULATED time: order B moved back 21 days (database update), then the real sweep ran here.")
    view_b = rec.call("patient-unfilled-every-place", "GET", f"{API}/orders/{b['id']}/unfilled-slots", token=patient,
                      note="Every place is empty past `cancel_opens_on`: each place may be cancelled, or the whole package (`whole_order`).").json()
    rec.call("cancel-whole-order", "POST", f"{API}/orders/{b['id']}/cancel-unfilled", token=patient, json_body={"reason": "Nobody came"},
             note="The whole package is cancelled; the refund request is everything paid less the started month at the price without the carer "
                  "places (a Carers Basic package is only carers, so everything).")
    rec.call("cancel-whole-order-again", "POST", f"{API}/orders/{b['id']}/cancel-unfilled", token=patient, json_body={})

    # --- C: Carers Basic, 1 month, one week in: alerted and extended, the refund option not open yet ----------------------------------
    c = new_order("c", basic1, BASIC_1)
    shift_back(db, c["id"], 7)
    sweep("sweep-c", "SIMULATED time: order C moved back 7 days (database update), then the real sweep ran here.")
    view_c = rec.call("patient-unfilled-first-week", "GET", f"{API}/orders/{c['id']}/unfilled-slots", token=patient,
                      note="One week in: alerted, `extension_days` 6, the option opens on `cancel_opens_on`.").json()
    rec.call("cancel-place-too-early", "POST", f"{API}/orders/{c['id']}/slots/{view_c['positions'][0]['slot_id']}/cancel", token=patient,
             expect=409, json_body={}, note="Before `cancel_opens_on`: refused with the day it opens.")
    rec.call("cancel-whole-too-early", "POST", f"{API}/orders/{c['id']}/cancel-unfilled", token=patient, expect=409, json_body={})
    rec.call("admin-order-detail-makeup", "GET", f"{ADMIN}/{c['id']}", token=admin,
             note="A one-month package: each unfilled place's own child booking carries the make-up days (`makeup_days`), no top-up.")

    # --- E: an admin cancels a place for the patient -----------------------------------------------------------------------------------
    e = new_order("e", basic3, BASIC_3)
    shift_back(db, e["id"], 21)
    sweep("sweep-e", "SIMULATED time: order E moved back 21 days (database update), then the real sweep ran here.")
    slot_e = quiet.call("ve", "GET", f"{ADMIN}/{e['id']}/unfilled-slots", token=admin).json()["positions"][0]["slot_id"]
    rec.call("admin-cancel-place-without-permission", "POST", f"{ADMIN}/{e['id']}/slots/{slot_e}/cancel", token=support, expect=403,
             json_body={"reason": "Patient phoned"})
    rec.call("admin-cancel-place-needs-a-reason", "POST", f"{ADMIN}/{e['id']}/slots/{slot_e}/cancel", token=admin, expect=422, json_body={})
    rec.call("admin-cancel-place", "POST", f"{ADMIN}/{e['id']}/slots/{slot_e}/cancel", token=admin, json_body={"reason": "Patient phoned to cancel the place"},
             note="An admin cancels a place for the patient (`bookings.cancel`, audited). The refund request is raised as STAFF, so another admin approves it.")
    session.close()

    stamp = {"generated_by": "scripts/capture_care_package_unfilled.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
             "paystack": "LOCAL FAKE (app/tests/fake_meta.py)", "simulated": "time (database update + the real sweep in-process)"}
    (out / "000-index.json").write_text(json.dumps({**stamp, "captures": rec.index}, indent=2) + "\n")
    server.shutdown()
    print(f"wrote {len(rec.index)} captures to {out} ({len(view_b['positions'])} places on order B)")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8001")
    p.add_argument("--db-url", default="postgresql://oakly:oakly@127.0.0.1:5433/oakly")
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--scratch", default="/tmp/oakly-care-package-unfilled-setup")
    p.add_argument("--paystack-port", type=int, default=9921)
    run(p.parse_args())


if __name__ == "__main__":
    main()
