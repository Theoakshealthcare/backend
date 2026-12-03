"""Live captures for the 2026-12-03 admin sim-pass leftovers (FE guide ``docs/fe-integration-guide-admin-sim-pass-leftovers.md``).

Run against a running API (its own scratch database; the catalogue capture, if wanted, runs first on a fresh one):

    OAKLY_ENV_FILE=<scratch.env> .venv/bin/python -m scripts.capture_admin_sim_pass_leftovers \
        --env-file <scratch.env> --base-url http://127.0.0.1:8763 --db-url <scratch db url> \
        --out docs/fe-captures/admin-sim-pass-leftovers

Every response saved is a real HTTP answer of that API. What is NOT an API call is labelled ``ORM`` below: the admin users
(``seed_admin_session``, as every capture script does), the patient, caregivers and paid bookings (the test factories, standing
in for the app sign-up + Paystack payment the other capture scripts already cover), the caregivers' fresh locations (standing
in for the caregiver app's location pings) and one ``no_caregiver_found`` notice (standing in for the dispatcher's escalation
window). Placeholder data only. Tokens, passwords and keys are never written to the captures.
"""

import argparse
import json
from datetime import timedelta
from pathlib import Path

from scripts.capture_caregiver_flow import DB, Recorder, read_env, seed_admin_session

ADMIN = "/api/v1/admin"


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
    for old in out.glob("*.json"):
        old.unlink()
    rec = Recorder(args.base_url, out)
    db = DB(args.db_url)

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    from app.core.clock import utcnow
    from app.db.models.booking import BookingStatus, CaregiverLocation, PaymentStatus
    from app.db.models.caregiver import CaregiverSkill
    from app.db.models.whatsapp_booking import BookingEvent
    from app.tests.factories import make_booking, make_caregiver, make_patient

    orm = sessionmaker(bind=create_engine(args.db_url))()
    import uuid
    tag = uuid.uuid4().hex[:6]
    rec.quiet = True  # the admin sign-ins are not part of this guide
    admin = seed_admin_session(rec, db, env, f"capture-admin-{tag}@example.com")  # SQL: the admin row (as every capture script)
    finance = seed_admin_session(rec, db, env, f"capture-finance-{tag}@example.com", role="finance")
    rec.quiet = False

    # --- ORM: a paid nurse visit, and four nearby caregivers with different specializations ----------------------------------------
    patient = make_patient(orm)
    booking = make_booking(orm, patient, status=BookingStatus.PENDING, payment_status=PaymentStatus.PAID)
    now = utcnow()

    def nearby(steps: float, specialization: str):
        cg = make_caregiver(orm, specialization=specialization)
        orm.add(CaregiverSkill(caregiver_id=cg.id, service_type="nurse"))
        orm.add(CaregiverLocation(caregiver_id=cg.id, latitude=booking.patient_latitude + 0.002 * steps,
                                  longitude=booking.patient_longitude, is_active=True, is_available=True,
                                  updated_at=now - timedelta(minutes=2)))
        orm.commit()
        return cg

    nearby(1, "Physiotherapy")
    nearby(2, "General care")
    nearby(4, "Registered nurse")
    chosen = nearby(3, "Nurse")

    # --- ADM-23: candidates, best skill match first, then nearest ---------------------------------------------------------------------
    rec.call("adm23-candidates", "GET", f"{ADMIN}/bookings/{booking.id}/candidates", token=admin,
             note="Sorted by skill_match (exact, partial, none), then distance_km ascending. Every candidate holds the nurse skill.")

    # --- ADM-13: the timeline in words ------------------------------------------------------------------------------------------------
    rec.call("adm13-offer-by-hand", "POST", f"{ADMIN}/bookings/{booking.id}/assign", token=admin,
             json_body={"caregiver_id": str(chosen.id), "reason": "Placeholder: closest nurse", "force": False})
    orm.add(BookingEvent(booking_id=booking.id, event="no_caregiver_found", created_at=utcnow()))  # ORM: stands in for dispatch
    orm.commit()
    rec.call("adm13-cancel", "POST", f"{ADMIN}/bookings/{booking.id}/cancel", token=admin,
             json_body={"reason_code": "duplicate", "reason": "Placeholder: booked twice", "refund": "full"})
    rec.call("adm13-booking-detail", "GET", f"{ADMIN}/bookings/{booking.id}", token=admin,
             note="timeline[].title is the label; timeline[].code is the raw key (null for kinds without one).")

    # --- ADM-14: application history with the admin's name ------------------------------------------------------------------------------
    applicant = make_caregiver(orm, approved=False, profile_status="under_review", specialization="nurse")
    rec.quiet = True
    rec.call("first-view", "GET", f"{ADMIN}/caregivers/{applicant.id}", token=admin)  # writes the caregiver.view row shown next
    rec.quiet = False
    rec.call("adm14-caregiver-detail", "GET", f"{ADMIN}/caregivers/{applicant.id}", token=admin,
             note="audit_history[]: action (raw key), action_label (words), admin_name. The first view of this page is listed.")

    # --- ADM-30: raise a refund with the booking code ---------------------------------------------------------------------------------
    done = make_booking(orm, make_patient(orm), status=BookingStatus.COMPLETED, payment_status=PaymentStatus.PAID)
    typed = f"#{done.booking_code[:4].lower()} {done.booking_code[4:].lower()}"
    rec.call("adm30-raise-by-code", "POST", f"{ADMIN}/refunds", token=finance, expect=201,
             json_body={"booking_code": typed, "amount_naira": 5000, "reason_code": "complaint", "note": "Placeholder complaint"},
             note="The code as typed (any case, spaces and a leading '#' are ignored).")
    rec.call("adm30-raise-unknown-code", "POST", f"{ADMIN}/refunds", token=finance, expect=404,
             json_body={"booking_code": "ZZZZ0000", "amount_naira": 5000, "reason_code": "complaint"})
    rec.call("adm30-raise-both", "POST", f"{ADMIN}/refunds", token=finance, expect=422,
             json_body={"booking_id": str(done.id), "booking_code": done.booking_code, "amount_naira": 5000,
                        "reason_code": "complaint"})
    rec.call("adm30-raise-neither", "POST", f"{ADMIN}/refunds", token=finance, expect=422,
             json_body={"amount_naira": 5000, "reason_code": "complaint"})

    (out / "000-index.json").write_text(json.dumps({"captures": rec.index, "base": "local scratch API"}, indent=2) + "\n")
    print(json.dumps({"booking": str(booking.id), "applicant": str(applicant.id), "refunded_booking": done.booking_code}))


if __name__ == "__main__":
    main()
