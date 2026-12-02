"""Live captures for the 2026-12-02 sim-pass decisions (FE guide ``docs/fe-integration-guide-sim-pass-decisions.md``).

Run against a running API whose database was seeded by the caregiver sim-pass driver
(``docs/captures/sim-pass-caregiver/tools/sc_driver.py`` in the monorepo, with its control API on :9943):

    OAKLY_ENV_FILE=<scratch.env> PYTHONPATH=. .venv/bin/python -m scripts.capture_sim_pass_decisions \
        --env-file <scratch.env> --base-url http://127.0.0.1:8051 --db-url <scratch db url> --out docs/fe-captures/sim-pass-decisions

Every response saved is a real HTTP answer of that API. What is NOT an API call is labelled ``SQL`` below: the admin users
(``seed_admin_session``, as every capture script does) and moving a booking's ``dispatch_state`` to ``unmatched`` (the real
dispatcher does that after its escalation window; waiting 30 minutes is what the SQL stands in for). The control API makes the
paid bookings through the real create + verify-payment endpoints against the driver's fake Paystack.
Placeholder data only. Tokens, passwords and keys are never written to the captures.
"""

import argparse
import json
import urllib.request
from pathlib import Path

from scripts.capture_caregiver_flow import DB, PLACEHOLDER_PASSWORD, Recorder, read_env, seed_admin_session

CTL = "http://127.0.0.1:9943/ctl"
ADA_PHONE = "+2348031230001"


def ctl(action: str, **q: str) -> dict:
    query = "&".join(f"{k}={v}" for k, v in q.items())
    with urllib.request.urlopen(f"{CTL}/{action}?{query}", timeout=60) as r:  # noqa: S310 (local control API)
        return json.loads(r.read())


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--env-file", required=True)
    p.add_argument("--base-url", required=True)
    p.add_argument("--db-url", required=True)
    p.add_argument("--out", required=True)
    args = p.parse_args()
    env = read_env(args.env_file)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    rec = Recorder(args.base_url, out)
    db = DB(args.db_url)

    def login(who: str) -> str:
        return rec.http.post("/api/v1/auth/login/mobile", json={"email_or_phone": who, "password": PLACEHOLDER_PASSWORD}).json()["access_token"]

    grace, chidi, ada = login("grace@example.com"), login("chidi@example.com"), login(ADA_PHONE)
    import uuid
    tag = uuid.uuid4().hex[:6]
    rec.quiet = True  # the admin sign-ins are not part of this guide
    admin = seed_admin_session(rec, db, env, f"capture-admin-{tag}@example.com")  # SQL: the admin row (as every capture script)
    support = seed_admin_session(rec, db, env, f"capture-support-{tag}@example.com", role="support")
    analyst = seed_admin_session(rec, db, env, f"capture-analyst-{tag}@example.com", role="read_only_analyst")
    rec.quiet = False

    # --- ADM-11: the Read-only Analyst ----------------------------------------------------------------------------------------------
    rec.call("adm11-analyst-me", "GET", "/api/v1/admin/me", token=analyst)
    rec.call("adm11-analyst-bookings", "GET", "/api/v1/admin/bookings", token=analyst, params={"limit": 2})
    rec.call("adm11-analyst-caregivers-refused", "GET", "/api/v1/admin/caregivers", token=analyst, expect=403)
    rec.call("adm11-analyst-payouts-refused", "GET", "/api/v1/admin/payouts", token=analyst, expect=403)

    # --- SP-18: the condition label -------------------------------------------------------------------------------------------------
    rec.call("sp18-catalogue", "GET", "/api/v1/packages/catalogue", token=ada)

    # --- CG-AB: KYC state with no Dojah widget configured ----------------------------------------------------------------------------
    rec.call("cgab-identity-state-unconfigured", "GET", "/api/v1/caregiver/identity-verification", token=grace)

    # --- CG-N: a held slot drops its sibling from open_offers -------------------------------------------------------------------------
    slots = ctl("ids")["package_slot_offers"]
    rec.call("cgn-home-before", "GET", "/api/v1/caregiver/home", token=grace)
    ctl("cgloc", cg="grace")
    rec.call("cgn-accept-first-slot", "POST", f"/api/v1/booking/caregiver/action/{slots[0]}", token=grace, json_body={"action": "accept"})
    rec.call("cgn-home-after", "GET", "/api/v1/caregiver/home", token=grace)

    # --- ADM-12: an offer by hand, pending on three reads -----------------------------------------------------------------------------
    db.run("UPDATE bookings SET dispatch_state = 'unmatched' WHERE id = %s", (slots[1],))  # SQL: stands in for the dispatch window
    chidi_id = db.run("SELECT c.id FROM caregivers c JOIN users u ON u.id = c.user_id WHERE u.email = 'chidi@example.com'")[0][0]
    order_id = db.run("SELECT s.order_id FROM care_package_slots s JOIN bookings b ON b.package_slot_id = s.id WHERE b.id = %s",
                      (slots[1],))[0][0]
    rec.call("adm12-offer-by-hand", "POST", f"/api/v1/admin/bookings/{slots[1]}/assign", token=admin,
             json_body={"caregiver_id": str(chidi_id), "reason": "Placeholder: Chidi is free that month", "force": False})
    rec.call("adm12-staffing-queue", "GET", "/api/v1/admin/packages/staffing-queue", token=admin)
    rec.call("adm12-staffing-queue-support-masked", "GET", "/api/v1/admin/packages/staffing-queue", token=support)
    rec.call("adm12-order-detail", "GET", f"/api/v1/admin/packages/orders/{order_id}", token=admin)
    rec.call("adm12-unmatched", "GET", "/api/v1/admin/bookings/unmatched", token=admin)
    ctl("decline", cg="chidi", id=slots[1])
    rec.call("adm12-unmatched-after-decline", "GET", "/api/v1/admin/bookings/unmatched", token=admin)

    # --- SP-09: a paid booking nobody was found for, cancelled for a full refund --------------------------------------------------------
    nobody = ctl("offer", who="ada", h="50")["created"]
    keep = ctl("offer", who="ada", h="74")["created"]  # left unmatched for the simulator check
    for bid in (nobody, keep):
        db.run("UPDATE bookings SET dispatch_state = 'unmatched' WHERE id = %s", (bid,))  # SQL: stands in for the dispatch window
    rec.call("sp09-detail-unmatched", "GET", f"/api/v1/booking/booking/{nobody}", token=ada)
    rec.call("sp09-cancel-terms", "GET", f"/api/v1/booking/{nobody}/cancel-terms", token=ada)
    rec.call("sp09-cancel", "POST", f"/api/v1/booking/{nobody}/cancel", token=ada, json_body={"accepted_fee_kobo": 0})

    # --- SP-07: the clinician's review carries the score -------------------------------------------------------------------------------
    patient_id = db.run("SELECT p.id FROM patients p JOIN users u ON u.id = p.user_id WHERE u.email = 'ada@example.com'")[0][0]
    rec.call("sp07-clinician-latest", "GET", f"/api/v1/fallguard/clinician/patients/{patient_id}/latest", token=grace)

    # --- CG-X: the PDF payslip (headers and the first bytes only; the PDF itself is saved beside the captures) --------------------------
    month = db.run("SELECT to_char(max(created_at), 'YYYY-MM') FROM caregiver_transactions")[0][0]
    r = rec.http.get("/api/v1/caregiver/wallet/payslip", params={"month": month, "format": "pdf"},
                     headers={"Authorization": f"Bearer {grace}"})
    (out / "cgx-payslip.pdf").write_bytes(r.content)
    rec.save("cgx-payslip-pdf", {"request": {"method": "GET", "path": "/api/v1/caregiver/wallet/payslip", "params": {"month": month, "format": "pdf"}},
                                 "response": {"status_code": r.status_code, "headers": {k: r.headers[k] for k in ("content-type", "content-disposition", "cache-control")},
                                              "body_first_bytes": r.content[:8].decode("latin-1"), "body_bytes": len(r.content)}})
    rec.call("cgx-payslip-bad-format", "GET", "/api/v1/caregiver/wallet/payslip", token=grace, params={"month": month, "format": "doc"}, expect=422)
    print(json.dumps({"kept_unmatched_for_sim": keep, "order": str(order_id)}))


if __name__ == "__main__":
    main()
