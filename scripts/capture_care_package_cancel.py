"""Capture the care package CANCEL and REFUND against a RUNNING Oakly API into docs/fe-captures/patient-care-package-cancel/.

``docs/fe-integration-guide-patient-care-package-cancel.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints; caregivers are onboarded and approved through the real
caregiver and admin endpoints; the refund is approved by real admin calls. Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``); a payment is
settled with a correctly signed webhook, and the refund's ``refund.processed`` webhook is signed the way Paystack signs it.
Light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the commands and the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_cancel \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

What is SIMULATED and labelled so in the captures: Paystack (the fake) including the refund's processed webhook; the passing of time (the
order's term is moved back with a database update so that "today" falls in month 2 of 3, and the real rollover job is then run in this
process to staff the months the way the worker would have); the send of the approved refund (the real ``refunds.dispatch_due`` the
worker runs every minute, run in this process).
"""

import argparse
import hashlib
import hmac
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List

from scripts.capture_care_package_orders import CHOICE, base_body, webhook
from scripts.capture_caregiver_flow import (
    DB, LAT, LON, Ctx, FakePaystack, Recorder, approve_caregiver, onboard_caregiver, post_location, read_env,
    register_verify_login, seed_admin_session, serve_fake_paystack)

API = "/api/v1/packages"
ADMIN = "/api/v1/admin/packages/orders"
REFUNDS = "/api/v1/admin/refunds"
ACTION = "/api/v1/booking/caregiver/action"
WEBHOOK = "/api/v1/payment/paystack/webhook"
DEFAULT_OUT = "docs/fe-captures/patient-care-package-cancel"
GOLD_3 = 65_500_000  # Carers Gold, three months: 22,000,000 x 3 less the N5,000 discount for three months upfront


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
    paystack._refund_seq = 1000 + (uuid.uuid4().int % 10**7)  # Paystack refund ids are unique in the database: a re-run must not reuse an earlier run's
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, paystack)  # type: ignore[arg-type]

    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    stranger = register_verify_login(ctx, "s", f"stranger-{tag}@example.com", "Placeholder Stranger", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    admin2 = seed_admin_session(quiet, db, env, f"admin2-{tag}@example.com", "super_admin")
    support = seed_admin_session(quiet, db, env, f"support-{tag}@example.com", "support")
    people: List[Dict[str, Any]] = []
    for i, name in enumerate(("Placeholder Carer One", "Placeholder Carer Two")):
        cg = onboard_caregiver(ctx, f"cg{i}", f"carer{i}-{tag}@example.com", name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        post_location(ctx, f"cg{i}-location", cg["token"], True, offset=0.002 * (i + 1))
        people.append(cg)
    c1, c2 = people
    gold = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="gold", term_months=3,
                     specialist_choices=[CHOICE], expected_total_kobo=GOLD_3)
    basic = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="basic", term_months=1, expected_total_kobo=17_000_000)

    def new_order(label: str, body: Dict[str, Any], total: int, capture: bool, pay: bool = True) -> Dict[str, Any]:
        r = rec if capture else quiet
        o = r.call(f"create-order-{label}", "POST", f"{API}/orders", token=patient, expect=201, json_body={**body, "idempotency_key": uuid.uuid4().hex},
                   note="SIMULATED Paystack (a local fake)." if capture else None).json()
        if pay:
            webhook(r, f"webhook-paid-{label}", secret, o["paystack_reference"], total, "The right amount: paid, active, month 1 staffed.", fees=25_000)
            paystack.paid.add(o["paystack_reference"])
        return o

    def staff(order: Dict[str, Any]) -> None:
        team = quiet.call("t", "GET", f"{API}/orders/{order['id']}", token=patient).json()["care_team"]
        quiet.call("a1", "POST", f"{ACTION}/{team[0]['booking_id']}", token=c1["token"], json_body={"action": "accept"})
        quiet.call("a2", "POST", f"{ACTION}/{team[1]['booking_id']}", token=c2["token"], json_body={"action": "accept"})

    # --- before the start: everything is refunded ------------------------------------------------------------------------------------
    a = new_order("a", gold, GOLD_3, True)
    staff(a)
    rec.call("preview-before-the-start", "GET", f"{API}/orders/{a['id']}/cancellation-preview", token=patient,
             note="A package that has not started: nothing is used, so the whole payment is the suggested refund and the upfront discount is not taken back.")
    rec.call("cancel-other-patient", "POST", f"{API}/orders/{a['id']}/cancel", token=stranger, expect=404, json_body={},
             note="Another patient's order is not found (never a 403).")
    rec.call("cancel-before-the-start", "POST", f"{API}/orders/{a['id']}/cancel", token=patient, json_body={"reason": "Changed my mind"},
             note="Cancelled before the start. A refund REQUEST is created for Oakly to approve: nothing is refunded by this call.")
    rec.call("cancel-again", "POST", f"{API}/orders/{a['id']}/cancel", token=patient, json_body={},
             note="The same call again changes nothing: `outcome` is `already_cancelled` and the first request's record stands.")
    rec.call("preview-of-a-cancelled-order", "GET", f"{API}/orders/{a['id']}/cancellation-preview", token=patient)

    # --- mid-term: month 2 of 3 is running --------------------------------------------------------------------------------------------
    b = new_order("b", gold, GOLD_3, True)
    staff(b)
    today = date.today()
    starts = today - timedelta(days=56)  # month 2 began 25 days ago; month 3 starts in five days
    db.run("UPDATE care_package_orders SET starts_on = %s, ends_on = %s WHERE id = %s", (starts, starts + timedelta(days=89), b["id"]))
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.services import care_package_rollover, refunds

    session = sessionmaker(bind=create_engine(args.db_url))()
    made = care_package_rollover.rollover_due_orders(session)
    rec.save("rollover-job", {
        "request": {"method": "IN-PROCESS", "path": "app.services.care_package_rollover.rollover_due_orders", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"orders_rolled": made}},
        "note": "SIMULATED time: this order's term was moved back (database update) so that today is in month 2 of 3, then the real rollover job "
                "(the worker runs it twice an hour) was run so that months 2 and 3 exist, as they would after a month of running."})
    rec.call("order-before-cancel", "GET", f"{API}/orders/{b['id']}", token=patient, note="Months 1 to 3 have their positions.")
    rec.call("preview-in-month-two", "GET", f"{API}/orders/{b['id']}/cancellation-preview", token=patient,
             note="Two months have started. The refund is the one unused month at the monthly price (22,000,000) less the upfront discount "
                  "(500,000) that no longer applies. `effective_on` is the last day of care.")
    rec.call("cancel-in-month-two", "POST", f"{API}/orders/{b['id']}/cancel", token=patient, json_body={"reason": "Moving abroad"},
             note="Months 1 and 2 keep running; month 3's positions and visits are cancelled and their carers released.")
    rec.call("order-after-cancel", "GET", f"{API}/orders/{b['id']}", token=patient, note="`care_team` month 3 is `void`; `cancellation.refund` waits for Oakly.")
    rec.call("visits-after-cancel", "GET", f"{API}/orders/{b['id']}/visits", token=patient,
             note="Month 3's visit is `skipped` (the package was cancelled); months 1 and 2 are untouched.")

    # --- Finance approves, Paystack sends, the order records it -----------------------------------------------------------------------
    queue = rec.call("admin-refund-queue", "GET", REFUNDS, token=admin, params={"order_id": b["id"]},
                     note="The refund request is in the existing refund queue, keyed to the ORDER (`booking_id` is null, `order_id` and `order_code` are set).").json()
    refund_id = queue["items"][0]["id"]
    rec.call("admin-refund-detail", "GET", f"{REFUNDS}/{refund_id}", token=admin,
             note="`order` replaces `booking` for a package refund: what the order paid, months used, what is refundable, and the months a carer worked.")
    rec.call("admin-approve", "POST", f"{REFUNDS}/{refund_id}/approve", token=admin, json_body={},
             note="Approved at the suggested amount (above the Finance limit, so a Super Admin). No caregiver take-back and no wallet for a package.")
    sent = refunds.dispatch_due(session)
    session.close()
    rec.save("send-job", {
        "request": {"method": "IN-PROCESS", "path": "app.services.refunds.dispatch_due", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"refunds_sent_to_paystack": sent, "refunds_on_the_fake_paystack": len(paystack.refunds)}},
        "note": "SIMULATED: the real send job (the worker runs it every minute) run in this process against the local fake Paystack; the refund is sent once."})
    pid = next(iter(paystack.refunds))
    event = paystack.settle_refund(pid, "processed")
    raw = json.dumps(event).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
    r = rec.http.post(WEBHOOK, content=raw, headers={"x-paystack-signature": sig, "Content-Type": "application/json"})
    rec.save("webhook-refund-processed", {
        "request": {"method": "POST", "path": WEBHOOK, "auth": "x-paystack-signature: <HMAC-SHA512 of the raw body with the Paystack secret>", "body": event},
        "response": {"status_code": r.status_code, "headers": {}, "body": r.json()},
        "note": "SIMULATED: the `refund.processed` event is sent by this script, signed like Paystack signs it."})
    rec.call("order-refunded", "GET", f"{API}/orders/{b['id']}", token=patient,
             note="The refund succeeded: `cancellation.refund.status` is `succeeded` and `refunded_kobo` is what really left.")
    rec.call("notifications", "GET", "/api/v1/patient/notifications", token=patient, params={"limit": 6},
             note="The in-app notices: cancelled, refund started, refund complete. Each `data.target` is `package_order`.")

    # --- a last month, an unpaid order, an admin cancel -----------------------------------------------------------------------------------
    c = new_order("c", basic, 17_000_000, False)
    rec.call("cancel-unpaid", "POST", f"{API}/orders/{c['id']}/cancel", token=patient, json_body={},
             note="An unpaid order is just closed: no refund, no charge, and its payment link no longer works.")
    d = new_order("d", basic, 17_000_000, False)
    webhook(quiet, "pay-d", secret, d["paystack_reference"], 17_000_000, "paid")
    db.run("UPDATE care_package_orders SET starts_on = %s, ends_on = %s WHERE id = %s", (today - timedelta(days=3), today + timedelta(days=27), d["id"]))
    rec.call("cancel-last-month", "POST", f"{API}/orders/{d['id']}/cancel", token=patient, expect=409, json_body={},
             note="A one-month package that has started is in its last month: nothing is left to cancel.")
    e = new_order("e", gold, GOLD_3, False)
    rec.call("admin-cancel-without-permission", "POST", f"{ADMIN}/{e['id']}/cancel", token=support, expect=403, json_body={"reason": "Patient phoned"})
    rec.call("admin-cancel-needs-a-reason", "POST", f"{ADMIN}/{e['id']}/cancel", token=admin, expect=422, json_body={})
    rec.call("admin-cancel", "POST", f"{ADMIN}/{e['id']}/cancel", token=admin, json_body={"reason": "Patient phoned to cancel"},
             note="An admin cancels on the patient's behalf (`bookings.cancel`, audited). The refund request is raised as STAFF.")
    queue2 = quiet.call("q2", "GET", REFUNDS, token=admin, params={"order_id": e["id"]}).json()
    rid2 = queue2["items"][0]["id"]
    rec.call("admin-approve-own-request", "POST", f"{REFUNDS}/{rid2}/approve", token=admin, expect=403, json_body={},
             note="The admin who raised it cannot approve it (RF-D11).")
    rec.call("admin-approve-by-another", "POST", f"{REFUNDS}/{rid2}/approve", token=admin2, json_body={"amount_naira": 600000},
             note="Another admin approves, and may approve less than suggested (never more than what is left to refund).")

    stamp = {"generated_by": "scripts/capture_care_package_cancel.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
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
    p.add_argument("--scratch", default="/tmp/oakly-care-package-cancel-setup")
    p.add_argument("--paystack-port", type=int, default=9919)
    run(p.parse_args())


if __name__ == "__main__":
    main()
