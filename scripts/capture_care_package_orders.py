"""Capture the care package ORDER flow against a RUNNING Oakly API into docs/fe-captures/patient-care-package-orders/.

``docs/fe-integration-guide-patient-care-package-orders.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. Accounts are registered through the endpoints (the OTP is read from the database because no email is
configured). Paystack is a LOCAL FAKE (``app/tests/fake_meta.py``) the API reaches through ``PAYSTACK_BASE_URL``: nothing here proves a
live Paystack account. A payment is settled with a correctly signed ``charge.success`` webhook sent to the API's own webhook route.
Light local stack, never ``backend/.env``:

    OAKLY_ENV_FILE=/path/scratch.env poetry run alembic upgrade head
    OAKLY_ENV_FILE=/path/scratch.env poetry run uvicorn app.main:app --port 8001
    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_orders \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

The scratch env needs DATABASE_URL, SECRET_KEY, VITALS_ENCRYPTION_KEY, a placeholder PAYSTACK_SECRET_KEY and
``PAYSTACK_BASE_URL=http://127.0.0.1:<--paystack-port>``. Re-running replaces this script's own files (every ``*.json`` in the folder).

What is SIMULATED and labelled so in the captures: Paystack itself (the fake), "Paystack cannot start the payment" and "Paystack cannot be
asked" (the fake is told to refuse or to go offline), and the passing of the payment window (the order's expiry time is moved back in the
database; the real expiry sweep is then run in this process, as the worker's cron does).
"""

import argparse
import hashlib
import hmac
import json
import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict

from scripts.capture_caregiver_flow import (
    DB, Ctx, FakePaystack, Recorder, read_env, register_verify_login, seed_admin_session, serve_fake_paystack)

API = "/api/v1/packages"
ADMIN = "/api/v1/admin/packages/orders"
WEBHOOK = "/api/v1/payment/paystack/webhook"
DEFAULT_OUT = "docs/fe-captures/patient-care-package-orders"
CHOICE = {"kinds": ["nutritionist", "physiotherapist"], "kind": "physiotherapist"}


def base_body(**kw: Any) -> Dict[str, Any]:
    body: Dict[str, Any] = {
        "idempotency_key": uuid.uuid4().hex, "task_codes": ["bathing_grooming", "laundry"], "condition_codes": [],
        "term_months": 1, "tier": "basic", "addon_codes": [], "specialist_choices": [],
        "patient_address": "12 Placeholder Street, Ikeja", "patient_latitude": 6.6018, "patient_longitude": 3.3515,
        "patient_city": "Lagos", "patient_state": "Lagos", "booking_for": "Myself"}
    body.update(kw)
    return body


def webhook(rec: Recorder, label: str, secret: str, reference: str, amount: Any, note: str, event: str = "charge.success",
            **data: Any) -> None:
    """Send a signed Paystack webhook (the signature is HMAC-SHA512 of the raw body) and save the exchange."""
    payload = {"event": event, "data": {"reference": reference, "amount": amount, "currency": "NGN", "status": "success", **data}}
    raw = json.dumps(payload).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
    r = rec.http.post(WEBHOOK, content=raw, headers={"content-type": "application/json", "x-paystack-signature": sig})
    rec.save(label, {
        "request": {"method": "POST", "path": WEBHOOK, "auth": "x-paystack-signature: <HMAC-SHA512 of the raw body with the Paystack secret>",
                    "body": payload},
        "response": {"status_code": r.status_code, "headers": {}, "body": r.json()},
        "note": note + " SIMULATED: the event is sent by this script, signed like Paystack signs it."})
    if r.status_code != 200:
        sys.exit(f"capture '{label}': webhook answered {r.status_code}")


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
    ta = register_verify_login(ctx, "a", f"patient-a-{tag}@example.com", "Placeholder Patient A", "patient")["access_token"]
    tb = register_verify_login(ctx, "b", f"patient-b-{tag}@example.com", "Placeholder Patient B", "patient")["access_token"]
    tc = register_verify_login(ctx, "c", f"caregiver-{tag}@example.com", "Placeholder Caregiver", "caregiver")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "support")
    analyst = seed_admin_session(quiet, db, env, f"analyst-{tag}@example.com", "read_only_analyst")
    start = (date.today() + timedelta(days=7)).isoformat()

    # --- create ---------------------------------------------------------------------------------------------------------------------
    first = base_body(expected_total_kobo=17_000_000)
    o1 = rec.call("create-carers-basic", "POST", f"{API}/orders", token=ta, expect=201, json_body=first,
                  note="Carers Basic, one month. The server re-prices with the live catalogue and starts the Paystack payment "
                       "(SIMULATED Paystack: a local fake). `expected_total_kobo` is the total the patient was shown: a guard, never the price.").json()
    rec.call("create-replay-same-key", "POST", f"{API}/orders", token=ta, expect=200, json_body=first,
             note="The same `idempotency_key` and request again (a retry after a timeout): 200 and the SAME order, never a second one.")
    rec.call("error-key-reused", "POST", f"{API}/orders", token=ta, expect=409, json_body={**first, "term_months": 3, "expected_total_kobo": None},
             note="The same key with a different request.")
    rec.call("error-price-changed", "POST", f"{API}/orders", token=ta, expect=409, json_body=base_body(expected_total_kobo=16_000_000),
             note="`expected_total_kobo` is not the server's total (the price changed since the quote): nothing is created.")
    rec.call("create-gold-six-months-addon", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(
        tier="gold", term_months=6, addon_codes=["doctor_visit"], starts_on=start, specialist_choices=[CHOICE], channels=["bank_transfer"],
        condition_codes=["diabetes"], expected_total_kobo=161_000_000),
        note="Carers Gold for six months with the doctor add-on, the either/or visit chosen, a start date and a bank-transfer-only "
             "checkout. (22,000,000 + 5,000,000) x 6 = 162,000,000 less the 1,000,000 six-month discount = 161,000,000.")
    rec.call("error-choice-required", "POST", f"{API}/orders", token=ta, expect=422, json_body=base_body(tier="gold"),
             note="Gold has an either/or specialist visit and the patient did not choose one.")
    rec.call("error-unknown-task", "POST", f"{API}/orders", token=ta, expect=422, json_body=base_body(task_codes=["wizardry"]),
             note="The quote's own refusals come back from the order with the same `code`.")
    rec.call("error-start-date", "POST", f"{API}/orders", token=ta, expect=422,
             json_body=base_body(starts_on=(date.today() + timedelta(days=90)).isoformat()), note="More than 60 days ahead.")
    rec.call("error-extra-field", "POST", f"{API}/orders", token=ta, expect=422, json_body=base_body(total_kobo=1),
             note="There is no price field: any field not listed is a plain FastAPI 422 (`detail` is a LIST).")
    rec.call("error-caregiver-token", "POST", f"{API}/orders", token=tc, expect=403, json_body=base_body())
    rec.call("error-no-token", "POST", f"{API}/orders", expect=401, json_body=base_body())

    # --- reads ----------------------------------------------------------------------------------------------------------------------
    rec.call("get-order", "GET", f"{API}/orders/{o1['id']}", token=ta)
    rec.call("list-orders", "GET", f"{API}/orders", token=ta, params={"limit": 20, "offset": 0})
    rec.call("error-other-patient-order", "GET", f"{API}/orders/{o1['id']}", token=tb, expect=404,
             note="Patient B asks for patient A's order: the same 404 as an id that does not exist.")

    # --- the pay-link and the reconcile call -----------------------------------------------------------------------------------------
    rec.call("payment-link", "POST", f"{API}/orders/{o1['id']}/payment-link", token=ta,
             note="The stored link comes back (same `payment_url` as create); Paystack is asked first whether the order was already paid.")
    rec.call("verify-payment-pending", "POST", f"{API}/orders/{o1['id']}/verify-payment", token=ta,
             note="The patient came back from the checkout page but nothing was paid yet.")
    om = quiet.call("create-mismatch", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(task_codes=["laundry"])).json()
    webhook(rec, "webhook-wrong-amount", secret, om["paystack_reference"], 16_999_999,
            "A charge for the wrong amount (on a second order, so the paid order below stays clean): the order is NOT marked paid.")
    rec.call("get-order-after-wrong-amount", "GET", f"{API}/orders/{om['id']}", token=ta,
             note="Still pending, but `refund_required` is true (money arrived that matches nothing) and the link is gone: show "
                  "\"we received a payment we could not match; support will contact you\". Support sees the reason in the admin read.")
    o1b = quiet.call("create-1b", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(task_codes=["laundry"])).json()
    webhook(rec, "webhook-wrong-currency", secret, o1b["paystack_reference"], 17_000_000, "The right number in the wrong currency (USD): also not paid.", currency="USD")
    webhook(rec, "webhook-paid", secret, o1["paystack_reference"], 17_000_000, "The right amount: the order is paid and active.", fees=25_000)
    paid = rec.call("get-order-paid", "GET", f"{API}/orders/{o1['id']}", token=ta).json()
    webhook(rec, "webhook-replay", secret, o1["paystack_reference"], 17_000_000, "The same event again (Paystack retries): nothing changes.", fees=25_000)
    again = rec.call("get-order-after-replay", "GET", f"{API}/orders/{o1['id']}", token=ta,
                     note="Identical to the paid order above: a replayed webhook is not processed twice.").json()
    assert paid == again, "a replayed webhook changed the order"
    rec.call("verify-payment-already-paid", "POST", f"{API}/orders/{o1['id']}/verify-payment", token=ta)
    rec.call("error-payment-link-already-paid", "POST", f"{API}/orders/{o1['id']}/payment-link", token=ta, expect=409)

    # --- verify settles a payment whose webhook never came ---------------------------------------------------------------------------
    o2 = quiet.call("create-2", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(task_codes=["laundry"])).json()
    paystack.paid.add(o2["paystack_reference"])
    rec.call("verify-payment-settles", "POST", f"{API}/orders/{o2['id']}/verify-payment", token=ta,
             note="Paystack says this order was paid (SIMULATED: the fake is told so) but no webhook arrived: the same settlement runs.")

    # --- expiry ----------------------------------------------------------------------------------------------------------------------
    o3 = quiet.call("create-3", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(task_codes=["laundry"])).json()
    db.run("UPDATE care_package_orders SET payment_expires_at = now() - interval '1 minute' WHERE id = %s", (o3["id"],))
    rec.call("error-payment-link-window-expired", "POST", f"{API}/orders/{o3['id']}/payment-link", token=ta, expect=409,
             note="SIMULATED: the payment window was moved back in the database. Past it, before the sweep has run.")
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.services.care_package_payment import expire_unpaid_orders

    session = sessionmaker(bind=create_engine(args.db_url))()  # the app's own SessionLocal points at this script's placeholder URL
    swept = expire_unpaid_orders(session)
    session.close()
    rec.save("sweep-expired", {"request": {"method": "IN-PROCESS", "path": "app.services.care_package_payment.expire_unpaid_orders", "auth": None,
                                           "body": None}, "response": {"status_code": None, "headers": {}, "body": {"expired": swept}},
                               "note": "The real expiry sweep (the worker runs it every five minutes), run in this process."})
    rec.call("get-order-expired", "GET", f"{API}/orders/{o3['id']}", token=ta)
    rec.call("error-payment-link-expired", "POST", f"{API}/orders/{o3['id']}/payment-link", token=ta, expect=409)
    webhook(rec, "webhook-paid-after-expiry", secret, o3["paystack_reference"], 17_000_000,
            "The patient paid on an old checkout page after the order expired.")
    rec.call("get-order-paid-after-expiry", "GET", f"{API}/orders/{o3['id']}", token=ta,
             note="Not reinstated: `status` stays `expired`, `payment_status` is `paid` and `refund_required` is true. Nothing is refunded "
                  "automatically; tell the patient support will contact them.")
    rec.call("verify-payment-paid-after-expiry", "POST", f"{API}/orders/{o3['id']}/verify-payment", token=ta)

    # --- paystack trouble (SIMULATED) ----------------------------------------------------------------------------------------------------
    paystack.fail_init = "Paystack is unavailable"
    o4 = rec.call("create-paystack-refuses", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(task_codes=["laundry"]),
                  note="SIMULATED: the fake Paystack refuses to start the payment. The order IS created (pending) with no link and "
                       "`payment_error` set: ask for the link again.").json()
    rec.call("error-payment-link-unavailable", "POST", f"{API}/orders/{o4['id']}/payment-link", token=ta, expect=503,
             note="SIMULATED: Paystack still refuses.")
    paystack.fail_init = None
    rec.call("payment-link-after-recovery", "POST", f"{API}/orders/{o4['id']}/payment-link", token=ta, json_body={"channels": ["card"]},
             note="Paystack is back: the link is made now (with the channels asked for) and kept.")
    paystack.offline = True
    rec.call("error-verify-paystack-unreachable", "POST", f"{API}/orders/{o4['id']}/verify-payment", token=ta, expect=503,
             note="SIMULATED: the fake Paystack is offline. Not knowing is never treated as unpaid.")
    paystack.offline = False

    # --- admin read ------------------------------------------------------------------------------------------------------------------
    rec.call("admin-list", "GET", ADMIN, token=admin, params={"limit": 3, "offset": 0}, note="A Support admin (`bookings.read`).")
    rec.call("admin-list-refund-required", "GET", ADMIN, token=admin, params={"refund_required": "true"},
             note="The orders that took money they could not accept.")
    rec.call("admin-detail", "GET", f"{ADMIN}/{o1['id']}", token=admin,
             note="Includes `pay_terms` (the platform cut, the weights and each provider's computed monthly pay as snapshotted). Health data "
                  "(conditions) is not in the admin read.")
    o5 = quiet.call("create-5", "POST", f"{API}/orders", token=ta, expect=201, json_body=base_body(task_codes=["laundry"])).json()
    webhook(quiet, "mismatch-5", secret, o5["paystack_reference"], 100, "unused")
    rec.call("admin-detail-amount-mismatch", "GET", f"{ADMIN}/{o5['id']}", token=admin,
             note="An order whose charge arrived for the wrong amount (the webhook is not captured here; see `webhook-wrong-amount`): "
                  "still `pending`, with the reason in `payment_failure_reason`.")
    rec.call("error-admin-forbidden", "GET", ADMIN, token=analyst, expect=403, note="A Read-only Analyst has no `bookings.read`.")
    rec.call("error-admin-patient-token", "GET", ADMIN, token=ta, expect=401, note="An app (patient) token is not an admin token.")
    rec.call("error-admin-no-token", "GET", ADMIN, expect=401)

    stamp = {"generated_by": "scripts/capture_care_package_orders.py", "run_tag": tag, "captured_at": datetime.utcnow().isoformat() + "Z",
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
    p.add_argument("--scratch", default="/tmp/oakly-care-package-orders-setup")
    p.add_argument("--paystack-port", type=int, default=9912)
    run(p.parse_args())


if __name__ == "__main__":
    main()
