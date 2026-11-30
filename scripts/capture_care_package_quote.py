"""Capture the care package catalogue and quote shapes against a RUNNING Oakly API into docs/fe-captures/patient-care-packages/.

``docs/fe-integration-guide-patient-care-packages.md`` is copied from these files (``render_fe_guide``), never from the schemas.
Every call is a real HTTP call; the patient is registered through the endpoints (the OTP is read from the database because no
email is configured). Nothing is mocked and nothing is written by hand: the catalogue is the one the migration seeded. Light
local stack, never ``backend/.env``:

    OAKLY_ENV_FILE=/path/scratch.env poetry run alembic upgrade head
    OAKLY_ENV_FILE=/path/scratch.env poetry run uvicorn app.main:app --port 8001
    OAKLY_ENV_FILE=/path/scratch.env poetry run python -m scripts.capture_care_package_quote \\
        --base-url http://127.0.0.1:8001 --db-url postgresql://oakly:oakly@127.0.0.1:5433/oakly --env-file /path/scratch.env

Re-running replaces this script's own files (every ``*.json`` in the folder).
"""

import argparse
import json
import uuid
from datetime import datetime
from pathlib import Path

from scripts.capture_caregiver_flow import DB, Ctx, Recorder, read_env, register_verify_login

API = "/api/v1/packages"
DEFAULT_OUT = "docs/fe-captures/patient-care-packages"


def run(args) -> None:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("*.json"):
        old.unlink()
    env = read_env(args.env_file)
    scratch = Path(args.scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    quiet = Recorder(args.base_url, scratch)
    rec = Recorder(args.base_url, out)
    db = DB(args.db_url)
    tag = uuid.uuid4().hex[:6]
    ctx = Ctx(quiet, db, env, None, tag)  # type: ignore[arg-type]
    quiet.quiet = True
    token = register_verify_login(ctx, "p", f"patient-{tag}@example.com", "Placeholder Patient", "patient")["access_token"]

    rec.call("catalogue", "GET", f"{API}/catalogue", token=token,
             note="Everything the questionnaire and the package screen need: three families with their tiers (monthly prices "
                  "in kobo), the 12 carer and 12 nurse tasks, the 33 conditions, the monthly add-ons, the upfront-term "
                  "discounts and the VIP WhatsApp contact. The app never chooses a provider category.")
    rec.call("catalogue-no-token", "GET", f"{API}/catalogue", expect=401)

    # --- selection: which family? -------------------------------------------------------------------------------------------
    rec.call("quote-carer-only", "POST", f"{API}/quote", token=token,
             json_body={"task_codes": ["bathing_grooming", "companionship", "laundry"]},
             note="Only carer tasks: the Carers family. No tier sent, so all three tiers are priced (one month).")
    rec.call("quote-nurse-only", "POST", f"{API}/quote", token=token,
             json_body={"task_codes": ["wound_dressing", "vital_signs"], "tier": "gold", "term_months": 1},
             note="Only nurse tasks: the Nurses family; `selected` is the Gold option.")
    rec.call("quote-combo-special-condition", "POST", f"{API}/quote", token=token,
             json_body={"task_codes": ["bathing_grooming", "injections_iv"], "condition_codes": ["stroke", "diabetes"],
                        "tier": "gold", "term_months": 3},
             note="Both categories and a special condition (stroke): the Combo. `final_price_at_checkout` is true, "
                  "`choices_required` lists the either/or visit the patient must choose at checkout.")
    rec.call("quote-both-no-condition", "POST", f"{API}/quote", token=token,
             json_body={"task_codes": ["bathing_grooming", "injections_iv"]},
             note="Both categories and NO special condition: the PDF offers the Combo only with a condition, so the "
                  "default rule gives the Nurses family. The app shows `selection_message` to explain it.")
    rec.call("quote-both-plain-condition", "POST", f"{API}/quote", token=token,
             json_body={"task_codes": ["bathing_grooming", "injections_iv"], "condition_codes": ["diabetes"]},
             note="A condition that is not one of the twelve triggers changes nothing.")

    # --- price: term, add-ons, discount ---------------------------------------------------------------------------------------
    rec.call("quote-six-months-with-addons", "POST", f"{API}/quote", token=token,
             json_body={"task_codes": ["laundry"], "tier": "premium", "term_months": 6,
                        "addon_codes": ["doctor_visit", "nurse_visit"]},
             note="Carers Premium for 6 months with both add-ons: (270,000 + 50,000 + 30,000) x 6 less the N10,000 discount, in kobo.")
    for months in (2, 3, 9):
        rec.call(f"quote-term-{months}-months", "POST", f"{API}/quote", token=token,
                 json_body={"task_codes": ["laundry"], "tier": "basic", "term_months": months},
                 note="Discount boundary: none below 3 months, N5,000 at 3, N15,000 from 9.")

    # --- refusals --------------------------------------------------------------------------------------------------------------
    for label, body, note in (
        ("error-no-tasks", {"task_codes": ["laundry"][:0], "condition_codes": ["stroke"]}, None),
        ("error-unknown-task", {"task_codes": ["wizardry"]}, "A task code the catalogue does not have."),
        ("error-unknown-condition", {"task_codes": ["laundry"], "condition_codes": ["gout"]}, None),
        ("error-nurse-addon-on-nurse-family", {"task_codes": ["wound_dressing"], "addon_codes": ["nurse_visit"]},
         "The nurse-visit add-on is for the Carers family only."),
        ("error-unknown-addon", {"task_codes": ["laundry"], "addon_codes": ["spa_day"]}, None),
        ("error-unknown-tier", {"task_codes": ["laundry"], "tier": "platinum"}, None),
        ("error-term-13", {"task_codes": ["laundry"], "term_months": 13}, "At most 12 months."),
        ("error-term-0", {"task_codes": ["laundry"], "term_months": 0}, None),
    ):
        expect = 422
        rec.call(label, "POST", f"{API}/quote", token=token, expect=expect, json_body=body,
                 note=note or "Refused with `detail = {code, message}`.")
    rec.call("error-body-validation", "POST", f"{API}/quote", token=token, expect=422,
             json_body={"task_codes": "laundry", "term_months": "6"},
             note="A malformed body is FastAPI's standard 422: `detail` is a LIST of {type, loc, msg, input}, not an object.")
    rec.call("quote-no-token", "POST", f"{API}/quote", expect=401, json_body={"task_codes": ["laundry"]})

    stamp = {"generated_by": "scripts/capture_care_package_quote.py", "run_tag": tag,
             "captured_at": datetime.utcnow().isoformat() + "Z"}
    (out / "000-index.json").write_text(json.dumps({**stamp, "captures": rec.index}, indent=2) + "\n")
    print(f"wrote {len(rec.index)} captures to {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8001")
    p.add_argument("--db-url", default="postgresql://oakly:oakly@127.0.0.1:5433/oakly")
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--scratch", default="/tmp/oakly-care-package-setup")
    run(p.parse_args())


if __name__ == "__main__":
    main()
