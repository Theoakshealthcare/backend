"""Capture the FallGuard result summary PDF endpoint against a RUNNING Oakly API into docs/fe-captures/fallguard-pdf/*.json, for
docs/fe-integration-guide-fallguard-pdf.md (copied from these files, never from schemas).

    OAKLY_ENV_FILE=/path/to/scratch.env poetry run alembic upgrade head
    OAKLY_ENV_FILE=/path/to/scratch.env poetry run uvicorn app.main:app --port 8000
    poetry run python -m scripts.capture_fallguard_pdf --env-file /path/to/scratch.env --db-url postgresql://...

Real: every call is real HTTP; accounts are registered and verified through the endpoints; consent and the submit go through the endpoints.
The PDF is binary, so its capture holds the status, the headers, the size, whether it starts with ``%PDF-``, and the text read back from it
with ``pdftotext`` (poppler) when that is installed: the text is what the PDF really contains, not what the code meant to put in it.
Direct database read (labelled): the audit rows. Placeholder data only (example.com).
"""

import argparse
import json
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime
from pathlib import Path

from scripts.capture_caregiver_flow import DB, Ctx, Recorder, read_env, register_verify_login  # noqa: E402
from scripts.capture_patient_fallguard import APPENDIX_A, PART_A_ZERO  # noqa: E402

API = "/api/v1/fallguard"


def run(args) -> None:
    out = Path(args.out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    env = read_env(args.env_file)
    rec = Recorder(args.base_url, out)
    db = DB(args.db_url)
    tag = uuid.uuid4().hex[:6]
    ctx = Ctx(rec, db, env, None, tag, None)  # type: ignore[arg-type]
    mail = lambda who: f"{who}-{tag}@example.com"  # noqa: E731

    rec.quiet = True
    tp = register_verify_login(ctx, "p", mail("patient"), "Ada Placeholder", "patient")["access_token"]
    tp2 = register_verify_login(ctx, "p2", mail("patient2"), "Other Placeholder", "patient")["access_token"]
    tc = register_verify_login(ctx, "c", mail("carer"), "Placeholder Carer", "caregiver")["access_token"]
    version = rec.call("consents", "GET", f"{API}/consents", token=tp).json()["text_version"]
    rec.call("consent", "POST", f"{API}/consents", token=tp, json_body={
        "decisions": [{"consent_type": "SERVICE", "granted": True}], "text_version": version})
    rec.quiet = False

    made = rec.call("p-submit-appendix-a", "POST", f"{API}/submit", token=tp, json_body={"answers": APPENDIX_A, "date_of_birth": "1946-05-20"},
                    note="The result the PDF is made from (the handover PDF's Appendix A example).").json()
    under60 = rec.call("p-submit-under-60", "POST", f"{API}/submit", token=tp, json_body={
        "answers": PART_A_ZERO, "date_of_birth": "1990-01-01"}, note="An under-60 result: the summary has no tier.").json()

    def pdf(label, aid, token, expect=200, note=None):
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        r = rec.http.get(f"{API}/assessments/{aid}/pdf", headers=headers)
        body = {"bytes": len(r.content), "starts_with": r.content[:5].decode("latin-1")}
        if r.headers.get("content-type", "").startswith("application/pdf") and shutil.which("pdftotext"):
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "r.pdf"
                path.write_bytes(r.content)
                body["text_read_back_with_pdftotext"] = subprocess.run(
                    ["pdftotext", "-layout", str(path), "-"], capture_output=True, text=True, check=True).stdout.splitlines()
        elif not r.headers.get("content-type", "").startswith("application/pdf"):
            body = r.json()
        rec.save(label, {
            "request": {"method": "GET", "path": f"{API}/assessments/<id>/pdf", "auth": "Bearer <ACCESS_TOKEN_JWT>" if token else None, "body": None},
            "response": {"status_code": r.status_code, "headers": {k: v for k, v in r.headers.items() if k.lower() in (
                "content-type", "content-disposition", "cache-control")}, "body": body},
            **({"note": note} if note else {})})
        assert r.status_code == expect, (label, r.status_code)

    pdf("p-pdf", made["id"], tp, note="The PDF itself is binary; `text_read_back_with_pdftotext` is what is printed in it (a direct read of the "
        "downloaded file).")
    pdf("p-pdf-under-60", under60["id"], tp, note="An under-60 summary: the referral sentence and no tier.")
    pdf("p2-pdf-other-patient", made["id"], tp2, expect=404, note="Another patient's id: 404, the same answer as an id that does not exist.")
    pdf("p-pdf-unknown-id", uuid.uuid4(), tp, expect=404)
    pdf("c-pdf-as-carer", made["id"], tc, expect=403)
    pdf("none-pdf-no-token", made["id"], None, expect=401)
    rows = db.run("SELECT action, object_type, actor_role, (subject_id IS NOT NULL), (actor_id IS NOT NULL) FROM fg_audit_log ORDER BY id")
    rec.save("db-audit-rows", {
        "request": {"method": "SQL", "path": "SELECT action, object_type, actor_role, ... FROM fg_audit_log ORDER BY id", "auth": None, "body": None},
        "response": {"status_code": None, "headers": {}, "body": [dict(zip(["action", "object_type", "actor_role", "has_subject", "has_actor"], r))
                                                               for r in rows]},
        "note": "A direct read of the append-only audit table: one row per download that succeeded (the 404s and 403 leave none)."})

    (out / "000-index.json").write_text(json.dumps({
        "generated_by": "scripts/capture_fallguard_pdf.py", "run_tag": tag,
        "captured_at": datetime.utcnow().isoformat() + "Z", "captures": rec.index}, indent=2) + "\n")
    print(f"wrote {len(rec.index)} captures to {out}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--base-url", default="http://127.0.0.1:8000")
    p.add_argument("--db-url", required=True)
    p.add_argument("--env-file", required=True)
    p.add_argument("--out", default="docs/fe-captures/fallguard-pdf")
    run(p.parse_args())


if __name__ == "__main__":
    main()
