"""Capture the care package RENEWAL against a RUNNING Oakly API into docs/fe-captures/patient-care-package-renewal/.

``docs/fe-integration-guide-patient-care-package-renewal.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints; caregivers are onboarded and approved through the real
caregiver and admin endpoints. Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``); a payment is settled with a correctly signed webhook.
Light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the commands and the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_renewal \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

What is SIMULATED and labelled so in the captures: Paystack (the fake); the passing of time (the real renewal job, which the worker runs
twice an hour, is run IN THIS PROCESS with a clock set to the lead window, seven days before the term ends, because the real window is weeks
away; the real expiry sweep is run with a clock after the old term's last day); an order whose term is moved so that it ends in three days
(a database update) for the patient's own renewal through the checkout; and the e-mail (no mail provider is configured, so the e-mail's
words are recorded from the function that composes them and the sender is replaced by a recorder).
"""

import argparse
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
ADMIN = "/api/v1/admin/packages"
ACTION = "/api/v1/booking/caregiver/action"
DEFAULT_OUT = "docs/fe-captures/patient-care-package-renewal"
TOTAL = 17_000_000  # Carers Basic, one month
RAISED = 18_000_000  # the owner raises the Carers Basic monthly price between the first purchase and the renewal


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
    db.run("UPDATE caregiver_locations SET is_available = false")  # earlier runs' caregivers must not be offered these orders
    tag = uuid.uuid4().hex[:6]
    paystack = FakePaystack()
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, paystack)  # type: ignore[arg-type]

    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    stranger = register_verify_login(ctx, "s", f"stranger-{tag}@example.com", "Placeholder Stranger", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    support = seed_admin_session(quiet, db, env, f"support-{tag}@example.com", "support")
    people: List[Dict[str, Any]] = []
    for i, name in enumerate(("Placeholder Carer One", "Placeholder Carer Two")):
        cg = onboard_caregiver(ctx, f"cg{i}", f"carer{i}-{tag}@example.com", name, capture=False)
        approve_caregiver(ctx, admin, cg, capture=False)
        post_location(ctx, f"cg{i}-location", cg["token"], True, offset=0.002 * (i + 1))
        people.append(cg)
    c1, c2 = people

    body = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, tier="basic", term_months=1)

    def new_paid_order(label: str, capture: bool) -> Dict[str, Any]:
        r = rec if capture else quiet
        o = r.call(f"create-order-{label}", "POST", f"{API}/orders", token=patient, expect=201,
                   json_body={**body, "idempotency_key": uuid.uuid4().hex, "expected_total_kobo": TOTAL},
                   note="Carers Basic for ONE month (two carers). SIMULATED Paystack (a local fake)." if capture else None).json()
        webhook(r, f"webhook-paid-{label}", secret, o["paystack_reference"], TOTAL, "The right amount: paid, active, month 1 staffed.", fees=25_000)
        return o

    # --- the running package, fully staffed -------------------------------------------------------------------------------------------
    a = new_paid_order("a", True)
    team = quiet.call("t", "GET", f"{API}/orders/{a['id']}", token=patient).json()["care_team"]
    quiet.call("c1-accepts", "POST", f"{ACTION}/{team[0]['booking_id']}", token=c1["token"], json_body={"action": "accept"})
    quiet.call("c2-accepts", "POST", f"{ACTION}/{team[1]['booking_id']}", token=c2["token"], json_body={"action": "accept"})
    rec.call("order-before-the-window", "GET", f"{API}/orders/{a['id']}", token=patient,
             note="A paid, running order. `renewal` is null and `renewal_opens_on` says the first day its renewal can exist (7 days before `ends_on`).")

    b = new_paid_order("b", False)  # a second order nobody renews: it expires unpaid

    # --- the owner raises the price, through the real admin endpoint -----------------------------------------------------------------------
    cat = quiet.call("cat", "GET", f"{ADMIN}/catalogue", token=admin).json()
    plan = next(p for p in cat["plans"] if p["family"] == "carer" and p["tier"] == "basic")
    original = TOTAL  # the seeded Carers Basic monthly price; restored right after the renewal is paid

    def set_price(price: int, why: str) -> None:
        current = next(p for p in quiet.call("cat2", "GET", f"{ADMIN}/catalogue", token=admin).json()["plans"] if p["id"] == plan["id"])
        quiet.call("price", "PUT", f"{ADMIN}/plans/{plan['id']}", token=admin, json_body={
            "display_name": current["display_name"], "description": current["description"], "monthly_price_kobo": price,
            "enabled": True, "sort_order": current["sort_order"], "version": current["version"], "reason": why})

    set_price(RAISED, "Owner raised the Carers Basic price (renewal capture)")

    # --- the clock reaches the lead window: the real job runs ----------------------------------------------------------------------------
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.db.models.care_package_order import CarePackageOrder
    from app.services import care_package_orders, care_package_payment, care_package_renewal

    session = sessionmaker(bind=create_engine(args.db_url))()  # the app's own SessionLocal points at this script's placeholder URL
    sent: List[Dict[str, Any]] = []
    care_package_renewal.email_service.send_email = lambda to, subject, html: sent.append({"to": to, "subject": subject}) or True  # type: ignore[assignment]
    order_a = session.get(CarePackageOrder, uuid.UUID(a["id"]))
    clock = datetime.combine(order_a.ends_on - timedelta(days=7), datetime.min.time()) + timedelta(hours=9)
    early = care_package_renewal.renew_due_orders(session, clock - timedelta(days=1))
    made = care_package_renewal.renew_due_orders(session, clock)
    again = care_package_renewal.renew_due_orders(session, clock)
    rec.save("renewal-job", {
        "request": {"method": "IN-PROCESS", "path": "app.services.care_package_renewal.renew_due_orders", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {
            "renewals_made_a_day_before_the_window": early, "renewals_made_in_the_window": made, "renewals_made_on_a_second_run": again}},
        "note": f"SIMULATED clock: the real renewal job (the worker runs it twice an hour) run in this process with the clock at {clock.isoformat()}Z, "
                "seven days before the term ends. A day earlier nothing is due; in the window it makes the renewal of every running order that has "
                "none, with a payment link, and tells the patient; run again it makes and sends nothing. (`renewals_made_in_the_window` counts every "
                "running order of the database, including earlier runs of this script.)"})
    session.expire_all()
    renewal_a = session.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == order_a.id).one()
    words = care_package_renewal.notice_text(session, renewal_a)
    rec.save("renewal-notice-words", {
        "request": {"method": "IN-PROCESS", "path": "app.services.care_package_renewal.notice_text", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {
            "push": {"title": words["push_title"], "body": words["push_body"], "data": {"type": "package_renewal", "order_id": str(renewal_a.id)}},
            "email": {"subject": f"Oakly - {words['subject']}", "heading": words["heading"],
                      "paragraphs": words["paragraphs"] + ["Pay here: <the Paystack checkout link>"], "facts": words["facts"],
                      "sent_to_a_verified_address": len(sent) >= 1}}},
        "note": "SIMULATED sender: no mail provider is configured here, so the e-mail is not delivered; these are the words the composing function "
                "returned for this renewal (the push is lock-screen safe: no amount, no address). The Expo push goes to registered devices only."})

    rec.call("order-with-its-renewal", "GET", f"{API}/orders/{a['id']}", token=patient,
             note="The running order now carries its latest renewal in `renewal` (any status), with the pay link while it can still be paid.")
    rec.call("renewal-order", "GET", f"{API}/orders/{renewal_a.id}", token=patient,
             note="The renewal: a new order that starts the day after the old one ends, priced at TODAY's catalogue (the owner raised the monthly "
                  "price). `renewal_of` shows what moved so the app can say so before the patient pays.")
    rec.call("notifications", "GET", "/api/v1/patient/notifications", token=patient, params={"limit": 3},
             note="The in-app notice. Its `data.target` is `package_order`: open that order.")
    rec.call("admin-renewals", "GET", f"{ADMIN}/orders", token=support, params={"is_renewal": "true", "limit": 3},
             note="The console list, filtered to renewals. `renews_order_id` and `ends_on` are on every row.")

    # --- the patient pays the renewal before the old term ends ----------------------------------------------------------------------------
    webhook(rec, "webhook-paid-renewal", secret, renewal_a.paystack_reference, RAISED,
            "The renewal is paid (here before the old term ended): active, and its first month is staffed.", fees=25_000)
    rec.call("renewal-paid", "GET", f"{API}/orders/{renewal_a.id}", token=patient,
             note="`starts_on` is the day after the old term. `care_team`: each position is `filled` by the SAME carer as last term (pre-assigned).")
    rec.call("carer-notifications", "GET", "/api/v1/booking/caregiver/notifications", token=c1["token"], params={"limit": 3},
             note="The carer who continues gets one notice (`Your care package continues`, `response` `continued`): nothing to accept.")

    # --- an unpaid renewal expires when the old term ends; nothing is charged ------------------------------------------------------------
    renewal_b = session.query(CarePackageOrder).filter(CarePackageOrder.renews_order_id == uuid.UUID(b["id"])).one()
    end_of_term = care_package_orders.renewal_expiry(session.get(CarePackageOrder, uuid.UUID(b["id"])))
    care_package_payment.expire_unpaid_orders(session, end_of_term + timedelta(seconds=1))
    session.expire_all()
    rec.save("expiry-sweep", {
        "request": {"method": "IN-PROCESS", "path": "app.services.care_package_payment.expire_unpaid_orders", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": {"renewal_status_after": renewal_b.status, "paid_kobo": renewal_b.paid_kobo,
                                                                    "old_order_status": session.get(CarePackageOrder, uuid.UUID(b["id"])).status}},
        "note": f"SIMULATED clock: the real expiry sweep (every five minutes in the worker) with the clock one second after the old term ended "
                f"({end_of_term.isoformat()}Z). The unpaid renewal is `expired`, nothing was charged, and the old order is untouched: the package "
                "simply ends with its last month."})
    rec.call("order-with-its-expired-renewal", "GET", f"{API}/orders/{b['id']}", token=patient,
             note="The old order shows the expired renewal: `renewal.payment_url` is null. The job never makes a second one for this order.")

    set_price(original, "Restore the Carers Basic price (renewal capture)")

    # --- the patient renews through the checkout with another tier and term ----------------------------------------------------------------
    c = new_paid_order("c", False)
    end_in_three = date.today() + timedelta(days=3)
    db.run("UPDATE care_package_orders SET starts_on = %s, ends_on = %s WHERE id = %s", (end_in_three - timedelta(days=29), end_in_three, c["id"]))
    renew = {**body, "task_codes": ["laundry"], "term_months": 3, "tier": "gold", "specialist_choices": [CHOICE], "renews_order_id": c["id"]}
    rec.call("checkout-renewal-wrong-start", "POST", f"{API}/orders", token=patient, expect=422,
             json_body={**renew, "idempotency_key": uuid.uuid4().hex, "starts_on": date.today().isoformat()},
             note="SIMULATED: this order's term was moved (database update) to end in three days. A renewal starts the day after it ends, or the date is left out.")
    rec.call("checkout-renewal-other-patient", "POST", f"{API}/orders", token=stranger, expect=404,
             json_body={**renew, "idempotency_key": uuid.uuid4().hex}, note="Another patient's order is not found (never a 403).")
    d = new_paid_order("d", False)
    rec.call("checkout-renewal-too-early", "POST", f"{API}/orders", token=patient, expect=409,
             json_body={**renew, "renews_order_id": d["id"], "idempotency_key": uuid.uuid4().hex},
             note="A package that ends in a month cannot be renewed yet: `detail.opens_on` is the first day.")
    key = uuid.uuid4().hex
    rec.call("checkout-renewal", "POST", f"{API}/orders", token=patient, expect=201, json_body={**renew, "idempotency_key": key},
             note="The patient renews THIS order as Gold for 3 months through the normal checkout (`renews_order_id`). It starts the day the old term "
                  "ends and its link works until then.")
    rec.call("checkout-renewal-replay", "POST", f"{API}/orders", token=patient, expect=200, json_body={**renew, "idempotency_key": key},
             note="The same key and body again: the first renewal comes back (200), never a second.")
    mine = quiet.call("m", "POST", f"{API}/orders", token=patient, expect=200, json_body={**renew, "idempotency_key": key}).json()
    webhook(quiet, "pay", secret, mine["paystack_reference"], mine["price"]["total_kobo"], "paid")
    rec.call("checkout-renewal-already-renewed", "POST", f"{API}/orders", token=patient, expect=409,
             json_body={**renew, "idempotency_key": uuid.uuid4().hex}, note="Once the renewal is paid, another one is refused.")

    session.close()
    stamp = {"generated_by": "scripts/capture_care_package_renewal.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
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
    p.add_argument("--scratch", default="/tmp/oakly-care-package-renewal-setup")
    p.add_argument("--paystack-port", type=int, default=9918)
    run(p.parse_args())


if __name__ == "__main__":
    main()
