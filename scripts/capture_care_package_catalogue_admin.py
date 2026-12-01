"""Capture the care package CATALOGUE ADMIN flow against a RUNNING Oakly API into docs/fe-captures/admin-care-package-catalogue/.

``docs/fe-integration-guide-admin-care-package-catalogue.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every API call is a real HTTP call. The admins are seeded (MFA already enrolled) and sign in through the real login endpoints; the
patient registers through the endpoints (the OTP is read from the database because no email is configured). Paystack is a LOCAL FAKE
(``app/tests/fake_meta.py``) the API reaches through ``PAYSTACK_BASE_URL``; it is only used to create one unpaid order whose price
must NOT move when the plan is edited. Run on a FRESH database (the script edits the seeded catalogue). Light local stack, never
``backend/.env``; see ``scripts/capture_care_package_orders.py`` for the scratch env file.

    OAKLY_ENV_FILE=/path/scratch.env poetry run alembic upgrade head
    OAKLY_ENV_FILE=/path/scratch.env poetry run uvicorn app.main:app --port 8001
    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_catalogue_admin \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5432/<db> --env-file /path/scratch.env

Re-running replaces this script's own files (every ``*.json`` in the folder).
"""

import argparse
import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict

from scripts.capture_care_package_orders import base_body
from scripts.capture_caregiver_flow import (
    DB, Ctx, FakePaystack, Recorder, read_env, register_verify_login, seed_admin_session, serve_fake_paystack)

ADMIN = "/api/v1/admin/packages"
PKG = "/api/v1/packages"
DEFAULT_OUT = "docs/fe-captures/admin-care-package-catalogue"


def find(items, **match):
    return next(i for i in items if all(i[k] == v for k, v in match.items()))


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
    server = serve_fake_paystack(FakePaystack(), port=args.paystack_port)
    ctx = Ctx(quiet, db, env, None, tag, None)  # type: ignore[arg-type]

    patient = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]
    admin = seed_admin_session(quiet, db, env, f"admin-{tag}@example.com", "super_admin")
    ops = seed_admin_session(quiet, db, env, f"ops-{tag}@example.com", "operations")

    def get(token: str = admin) -> Dict[str, Any]:
        return quiet.call("read", "GET", f"{ADMIN}/catalogue", token=token).json()

    # --- the read -----------------------------------------------------------------------------------------------------------------
    cat = rec.call("get-catalogue", "GET", f"{ADMIN}/catalogue", token=admin,
                   note="Everything an admin can edit, including what is switched off, each part with the `version` to send back. A reader "
                        "(`bookings.read`) gets the same body.").json()
    plan = find(cat["plans"], family="carer", tier="basic")

    # --- an unpaid order made before the edit keeps its price ----------------------------------------------------------------------
    order = rec.call("create-order-before-edit", "POST", f"{PKG}/orders", token=patient, expect=201,
                     json_body=base_body(task_codes=["laundry"], expected_total_kobo=17_000_000, patient_latitude=6.4474, patient_longitude=3.4723),
                     note="Carers Basic, one month, bought BEFORE the price edit below. SIMULATED Paystack (a local fake).").json()

    # --- plan edit ----------------------------------------------------------------------------------------------------------------
    body = {"display_name": plan["display_name"], "description": plan["description"], "monthly_price_kobo": 18_000_000,
            "enabled": True, "sort_order": plan["sort_order"], "version": plan["version"], "reason": "Owner raised the Carers Basic price"}
    edited = rec.call("put-plan", "PUT", f"{ADMIN}/plans/{plan['id']}", token=admin, json_body=body,
                      note="Price edit: N170,000 to N180,000 a month. The reply is the plan with its NEW `version`, `updated_at` and "
                           "`updated_by_name`. One audit-log row is written.").json()
    rec.call("put-plan-retry", "PUT", f"{ADMIN}/plans/{plan['id']}", token=admin, json_body=body,
             note="The SAME request again (a retry after a timeout carries the old `version`): it is already the current state, so it succeeds "
                  "with the same body and writes no second audit row.")
    rec.call("error-stale-version", "PUT", f"{ADMIN}/plans/{plan['id']}", token=admin, expect=409,
             json_body={**body, "monthly_price_kobo": 19_000_000, "reason": "Somebody else, same starting version"},
             note="Another admin edits from the same starting `version`: 409. Show the message, reload (`GET /catalogue`), let them re-apply. "
                  "`current_version` is the version of what is stored now.")
    rec.call("error-price-order", "PUT", f"{ADMIN}/plans/{find(cat['plans'], family='carer', tier='gold')['id']}", token=admin, expect=422,
             json_body={"display_name": "Carers Gold", "description": None, "monthly_price_kobo": 17_000_000, "enabled": True,
                        "sort_order": find(cat["plans"], family="carer", tier="gold")["sort_order"],
                        "version": find(cat["plans"], family="carer", tier="gold")["version"], "reason": "Typo test"},
             note="Carers Gold must cost more than Carers Basic (and at one tier carers < nurses < combo).")
    rec.call("error-validation-float-price", "PUT", f"{ADMIN}/plans/{plan['id']}", token=admin, expect=422,
             json_body={**body, "monthly_price_kobo": 180000.5, "version": edited["version"]},
             note="A price must be a whole number of kobo. NOTE the shape: pydantic's own `detail` LIST (not `{code, message}`).")
    rec.call("error-validation-no-reason", "PUT", f"{ADMIN}/plans/{plan['id']}", token=admin, expect=422,
             json_body={**body, "monthly_price_kobo": 18_500_000, "reason": "", "version": edited["version"]}, note="A price edit needs a reason.")
    rec.call("get-order-after-edit", "GET", f"{PKG}/orders/{order['id']}", token=patient,
             note="The order made before the edit still says 17,000,000 kobo: an order keeps the price it was sold with.")
    rec.call("patient-quote-after-edit", "POST", f"{PKG}/quote", token=patient,
             json_body={"task_codes": ["laundry"], "condition_codes": [], "term_months": 1, "tier": "basic", "addon_codes": []},
             note="A NEW quote uses the new price.")

    # --- add-on -------------------------------------------------------------------------------------------------------------------
    addon = find(cat["addons"], code="nurse_visit")
    rec.call("put-addon", "PUT", f"{ADMIN}/addons/nurse_visit", token=admin,
             json_body={"display_name": addon["display_name"], "description": addon["description"], "monthly_price_kobo": 3_500_000,
                        "families": ["nurse", "carer"], "enabled": True, "sort_order": addon["sort_order"], "version": addon["version"],
                        "reason": "Nurse visit add-on up to N35,000; also offered with Nurses"},
             note="`families` is stored in one fixed order (carer, nurse, combo) whatever order it was sent in.")

    # --- discounts ----------------------------------------------------------------------------------------------------------------
    d = cat["discounts"]
    ladder = [{"min_months": 3, "discount_kobo": 500_000}, {"min_months": 6, "discount_kobo": 1_200_000}, {"min_months": 12, "discount_kobo": 2_500_000}]
    rec.call("put-discounts", "PUT", f"{ADMIN}/discounts", token=admin,
             json_body={"tiers": ladder, "version": d["version"], "reason": "Bigger discount for 6 and 12 months"},
             note="The whole ladder is replaced at once: 9 months is gone, 12 months is new. The largest `min_months` not above the term applies.")
    fresh = get()["discounts"]
    rec.call("error-discount-order", "PUT", f"{ADMIN}/discounts", token=admin, expect=422,
             json_body={"tiers": [{"min_months": 3, "discount_kobo": 900_000}, {"min_months": 6, "discount_kobo": 800_000}],
                        "version": fresh["version"], "reason": "Typo test"},
             note="A longer term never gets a smaller discount.")

    # --- tasks and conditions ------------------------------------------------------------------------------------------------------
    carer_tasks = [t for t in cat["tasks"] if t["category"] == "carer"]
    rec.call("put-task", "PUT", f"{ADMIN}/tasks/laundry", token=admin,
             json_body={"label": "Laundry and ironing", "enabled": True, "sort_order": find(carer_tasks, code="laundry")["sort_order"],
                        "version": find(carer_tasks, code="laundry")["version"]},
             note="Tasks and conditions: `reason` is optional.")
    for t in get()["tasks"]:
        if t["category"] == "carer" and t["code"] != "laundry":
            quiet.call("t", "PUT", f"{ADMIN}/tasks/{t['code']}", token=admin,
                       json_body={"label": t["label"], "enabled": False, "sort_order": t["sort_order"], "version": t["version"]})
    laundry = find(get()["tasks"], code="laundry")
    rec.call("error-last-enabled-task", "PUT", f"{ADMIN}/tasks/laundry", token=admin, expect=422,
             json_body={"label": laundry["label"], "enabled": False, "sort_order": laundry["sort_order"], "version": laundry["version"],
                        "reason": "Last one"},
             note="Every other carer task is switched off (the capture did that first), so this one cannot go.")
    cond = next(c for c in cat["conditions"] if c["triggers_combo"])
    rec.call("put-condition", "PUT", f"{ADMIN}/conditions/{cond['code']}", token=admin,
             json_body={"label": cond["label"], "triggers_combo": False, "enabled": True, "sort_order": cond["sort_order"],
                        "version": cond["version"], "reason": "Clinical advice: no longer routes to the Combo"},
             note="`triggers_combo` decides whether this condition, chosen with tasks of both kinds, routes to the Combo.")

    # --- pay weights --------------------------------------------------------------------------------------------------------------
    pay = get()["pay"]
    proposal = {"carer": "1", "nurse": "1.5", "nutritionist": "1", "physiotherapist": "1", "doctor": "2"}
    rec.call("preview-pay-weights", "POST", f"{ADMIN}/pay-weights/preview", token=ops, json_body={"weights": proposal},
             note="What these weights WOULD pay per plan, per month. Changes nothing; a reader may call it (an Operations admin does here). "
                  "An either/or plan has one row per choice.")
    rec.call("put-pay-weights", "PUT", f"{ADMIN}/pay-weights", token=admin,
             json_body={"weights": proposal, "version": pay["version"], "reason": "Nurses weigh 1.5, doctor visits 2"},
             note="All five weights at once. Applies to NEW orders only; an order keeps the weights it was priced with.")
    rec.call("error-weights-incomplete", "PUT", f"{ADMIN}/pay-weights", token=admin, expect=422,
             json_body={"weights": {"carer": "1"}, "version": get()["pay"]["version"], "reason": "Typo test"},
             note="All five kinds are required.")
    rec.call("error-weight-too-precise", "PUT", f"{ADMIN}/pay-weights", token=admin, expect=422,
             json_body={"weights": {**proposal, "carer": "1.2345"}, "version": get()["pay"]["version"], "reason": "Typo test"},
             note="At most 3 decimal places, more than 0 and at most 100. pydantic's `detail` list shape.")

    # --- who may ------------------------------------------------------------------------------------------------------------------
    rec.call("get-catalogue-as-operations", "GET", f"{ADMIN}/catalogue", token=ops, note="Operations holds `bookings.read`: reads are allowed. "
             "(Body not repeated: identical in shape to the first capture.)")
    rec.call("error-put-as-operations", "PUT", f"{ADMIN}/plans/{plan['id']}", token=ops, expect=403, json_body={**body, "version": edited["version"]},
             note="Writing needs `pricing.write` (Super Admin only today). `detail` is a plain string here (the console-wide permission shape).")
    rec.call("error-no-token", "GET", f"{ADMIN}/catalogue", expect=401, note="No token.")

    stamp = {"generated_by": "scripts/capture_care_package_catalogue_admin.py", "run_tag": tag,
             "captured_at": datetime.utcnow().isoformat() + "Z", "paystack": "LOCAL FAKE (app/tests/fake_meta.py)"}
    (out / "000-index.json").write_text(json.dumps({**stamp, "captures": rec.index}, indent=2) + "\n")
    server.shutdown()
    print(f"wrote {len(rec.index)} captures to {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8001")
    p.add_argument("--db-url", required=True)
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--scratch", default="/tmp/oakly-care-package-catalogue-admin-setup")
    p.add_argument("--paystack-port", type=int, default=9913)
    run(p.parse_args())


if __name__ == "__main__":
    main()
