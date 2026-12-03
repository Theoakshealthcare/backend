"""Live captures for the 2026-12-03 console role scope and server text fixes (FE guide ``docs/fe-integration-guide-role-scope-server-text.md``):

* ADM2-03: the package catalogue and the pay-weights preview need ``pricing.read`` (Super Admin, Operations, Finance); Support, the
  Clinical Reviewer and the Read-only Analyst are refused; Support still reads Prices (service catalogue, booking settings);
* L-5: the caregiver's "Visit day moved" notice names the client and the new date; the push carries the new date, never the name;
* ADM2-08: a care package refund's note (what Finance reads) is in naira, never raw kobo.

Run against a RUNNING API on a scratch database (light local stack, never ``backend/.env``; see ``scripts/capture_care_package_orders.py``).
The scratch env needs ``PAYSTACK_BASE_URL=http://127.0.0.1:<--paystack-port>`` and ``EXPO_PUSH_URL=http://127.0.0.1:<--expo-port>/push``
(local fakes served by this script, so no push or payment leaves the machine):

    OAKLY_ENV_FILE=/path/scratch.env poetry run uvicorn app.main:app --port 8072
    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_role_scope_server_text \\
        --base-url http://127.0.0.1:8072 --db-url <scratch db url> --env-file /path/scratch.env

Every response saved is a real HTTP answer of that API, except what is labelled: the admin users are seeded (SQL, as in every capture
script) and the push is what the local fake Expo RECEIVED from the API. The payslip PDF (L-2) is not JSON and is not captured here.
Placeholder data only. Re-running replaces every ``*.json`` in the output folder.
"""

import argparse
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict

from scripts.capture_care_package_orders import base_body, webhook
from scripts.capture_caregiver_flow import (
    DB, LAT, LON, Ctx, FakeExpo, FakePaystack, Recorder, approve_caregiver, onboard_caregiver, post_location, read_env,
    register_verify_login, seed_admin_session, serve_fake_paystack)

PACKAGES = "/api/v1/packages"
DEFAULT_OUT = "docs/fe-captures/role-scope-server-text"


def next_tuesday() -> date:
    """A Tuesday start keeps the first visit on the start day (the slots visit on weekdays only)."""
    tomorrow = date.today() + timedelta(days=1)
    return tomorrow + timedelta(days=(1 - tomorrow.weekday()) % 7)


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
    paystack, expo = FakePaystack(), FakeExpo(args.expo_port)
    server = serve_fake_paystack(paystack, port=args.paystack_port)
    ctx = Ctx(quiet, db, env, expo, tag, paystack)
    admins = {role: seed_admin_session(quiet, db, env, f"{role}-{tag}@example.com", role)
              for role in ("super_admin", "operations", "finance", "support", "clinical_reviewer", "read_only_analyst")}

    # --- ADM2-03 -----------------------------------------------------------------------------------------------------------------
    rec.call("adm203-operations-catalogue", "GET", "/api/v1/admin/packages/catalogue", token=admins["operations"],
             note="Operations holds pricing.read: the catalogue (plans, add-ons, discounts, tasks, conditions, carer pay weights).")
    rec.call("adm203-finance-catalogue", "GET", "/api/v1/admin/packages/catalogue", token=admins["finance"],
             note="Finance holds pricing.read too. The body is the same as for Operations (not repeated in the guide).")
    for role in ("support", "clinical_reviewer", "read_only_analyst"):
        rec.call(f"adm203-{role.replace('_', '-')}-catalogue-refused", "GET", "/api/v1/admin/packages/catalogue", token=admins[role],
                 expect=403, note=f"{role}: refused since 2026-12-03 (ADM2-03). Before, bookings.read was enough.")
    rec.call("adm203-support-pay-weights-preview-refused", "POST", "/api/v1/admin/packages/pay-weights/preview",
             token=admins["support"], expect=403, json_body={"weights": {}},
             note="The pay-weights preview needs pricing.read too (the request body is never looked at: the permission is checked first).")
    rec.call("adm203-support-prices-service-catalog", "GET", "/api/v1/admin/service-catalog", token=admins["support"],
             note="Support keeps the read-only Prices page: the service catalogue (bookings.read).")
    rec.call("adm203-support-prices-booking-settings", "GET", "/api/v1/booking-settings/", token=admins["support"],
             note="...and the booking settings (bookings.read). An empty list on a fresh database.")
    me = rec.call("adm203-support-me", "GET", "/api/v1/admin/me", token=admins["support"],
                  note="The console hides the Package catalogue and Provider pay weights pages when `permissions` lacks pricing.read.")
    assert "pricing.read" not in me.json().get("permissions", []), "support holds pricing.read"
    rec.call("adm203-operations-me", "GET", "/api/v1/admin/me", token=admins["operations"])

    # --- people for the two flows (not captured) ----------------------------------------------------------------------------------
    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Client Adaeze", "patient")["access_token"]
    cg = onboard_caregiver(ctx, "cg", f"carer-{tag}@example.com", "Placeholder Carer", capture=False)
    approve_caregiver(ctx, admins["super_admin"], cg, capture=False)
    post_location(ctx, "cg-location", cg["token"], True)
    quiet.call("push-token", "POST", "/api/v1/devices/push-token", token=cg["token"],
               json_body={"token": f"ExponentPushToken[placeholder-{tag}]", "platform": "ios"})

    def paid_order(term: int) -> Dict[str, Any]:
        body = base_body(task_codes=["laundry"], patient_latitude=LAT, patient_longitude=LON, term_months=term,
                         starts_on=next_tuesday().isoformat())
        order = quiet.call(f"order-{term}", "POST", f"{PACKAGES}/orders", token=patient, expect=201, json_body=body).json()
        webhook(quiet, "pay", env["PAYSTACK_SECRET_KEY"], order["paystack_reference"], order["price"]["total_kobo"], "", fees=25_000)
        return order

    # --- L-5: the client moves one visit day ------------------------------------------------------------------------------------
    order = paid_order(1)
    slot = quiet.call("order", "GET", f"{PACKAGES}/orders/{order['id']}", token=patient).json()["care_team"][0]["booking_id"]
    quiet.call("accept", "POST", f"/api/v1/booking/caregiver/action/{slot}", token=cg["token"], json_body={"action": "accept"})
    days = quiet.call("days", "GET", f"/api/v1/booking/{slot}/visit-days", token=patient).json()
    day = next(d for d in days["visit_days"] if d["day_index"] == 3)
    new = (datetime.fromisoformat(day["starts_at"]) + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M:%S")
    expo.received.clear()
    rec.call("l5-patient-moves-visit-day-3", "POST", f"/api/v1/booking/{slot}/visit-days/{day['id']}/reschedule", token=patient,
             json_body={"new_scheduled_date": new, "request_id": str(uuid.uuid4())},
             note="The client moves visit day 3 two hours later (same date, a free time).")
    rec.call("l5-caregiver-notifications", "GET", "/api/v1/booking/caregiver/notifications", token=cg["token"],
             note="FIXED (L-5): the `booking_update` notice names the client and both times (the series' own time zone) and the "
                  "booking code. Before: \"The patient moved one visit day of this booking from ... to ...\".")
    pushes = [m for batch in expo.received for m in batch["body"]]
    rec.save("l5-push-received-by-fake-expo", {
        "request": {"method": "PUSH", "path": "what the local fake Expo received from the API", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": [{k: m.get(k) for k in ("title", "body", "data")} for m in pushes]},
        "note": "NOT an API response: the push the API sent (the device token is left out). FIXED (L-5): it carries the new time and "
                "the booking code, never the client's name (a lock screen is not private)."})

    # --- ADM2-08: a package cancelled by the client; Finance reads the refund note ---------------------------------------------
    three = paid_order(3)
    rec.call("adm208-patient-cancels-3-month-package", "POST", f"{PACKAGES}/orders/{three['id']}/cancel", token=patient,
             json_body={"reason": "Placeholder reason"}, note="A 3-month package cancelled by the client before it started.")
    refunds = rec.call("adm208-finance-refund-queue", "GET", "/api/v1/admin/refunds", token=admins["finance"],
                       note="FIXED (ADM2-08): `note` is written in naira. Before, raw kobo (the sim pass quoted \"Paid 17000000 - 1 x 0 ... "
                            "suggested 17000000 kobo\").").json()
    items = refunds.get("items", refunds) if isinstance(refunds, dict) else refunds
    rec.call("adm208-finance-refund-detail", "GET", f"/api/v1/admin/refunds/{items[0]['id']}", token=admins["finance"])

    (out / "000-index.json").write_text(json.dumps(rec.index, indent=2) + "\n")
    server.shutdown()
    expo.stop()
    print(f"captured {len(rec.index)} files into {out}")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base-url", required=True)
    p.add_argument("--db-url", required=True)
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--scratch", default="/tmp/oakly-capture-scratch")
    p.add_argument("--paystack-port", type=int, default=9972)
    p.add_argument("--expo-port", type=int, default=9973)
    run(p.parse_args())


if __name__ == "__main__":
    main()
