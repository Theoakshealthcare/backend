"""Writes the live captures behind docs/fe-integration-guide-medication-changes.md.

Skipped in normal runs. Run it against the real app and a real Postgres (the test harness):

    CAPTURE_MEDICATION=1 poetry run pytest app/tests/test_capture_medication_changes.py -q

Every body in the guide is one of these files, byte for byte. Names and ids are placeholders made up here; the tokens are
replaced by a placeholder. The one thing not captured from a live service is the AI check's *findings*: the provider is a
stand-in that returns one fixed finding, because no outside AI service is called in a capture (the setting is off by default).
"""

import json
import os
from pathlib import Path

import pytest

from app.core.config import settings
from app.services import medication_ai_check
from app.tests.care_plan_helpers import BASE, colleague, h, make_nurse, plan_body, self_visit
from app.tests.factories import auth_headers, make_admin, make_caregiver

pytestmark = pytest.mark.skipif(not os.environ.get("CAPTURE_MEDICATION"), reason="capture run only")
OUT = Path(__file__).resolve().parents[2] / "docs" / "fe-captures" / "medication-changes"
ADMIN = "/api/v1/admin"


def _save(name, r, method="GET", body=None, note=None):
    OUT.mkdir(parents=True, exist_ok=True)
    doc = {"request": {"method": method, "path": r.request.url.path, "auth": "Bearer <ACCESS_TOKEN_JWT>", "body": body},
           "response": {"status_code": r.status_code, "body": r.json() if r.content else None}}
    if note:
        doc["note"] = note
    (OUT / name).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n")
    return r


class _Stand_in:
    provider = "gemini"

    async def check(self, medicines):
        return [{"kind": "interaction", "medications": ["Placeholder medicine A", "Placeholder medicine B"],
                 "text": "Placeholder finding: these two medicines may interact."}]


def test_capture(db, client, monkeypatch):
    nurse = make_nurse(db, full_name="Placeholder Nurse Ngozi")
    patient, booking = self_visit(db, nurse)
    hn = h(nurse)
    plan = client.post(f"{BASE}/bookings/{booking.id}/care-plan", headers=hn, json=plan_body(tasks=[])).json()
    helper = colleague(db, patient)
    helper.full_name = "Placeholder Caregiver Chidi"
    db.commit()
    hc = h(helper)
    pid = plan["id"]

    _save("001-caregiver-plan-capabilities.json", client.get(f"{BASE}/care-plans/{pid}", headers=hc),
          note="A caregiver without the nurse skill: `can_edit_medications` true, `can_stop_medications` false, "
               "`medication_supervisor_required` true. The whole body.")

    med = {"name": "Placeholder medicine A", "strength": "500 mg", "dose_amount": "1", "dose_unit": "tablet", "route": "oral",
           "frequency": "twice_daily", "times_of_day": ["08:00", "20:00"], "start_date": "2026-11-29"}
    _save("010-caregiver-add-without-liaison.json", client.post(f"{BASE}/care-plans/{pid}/medications", headers=hc, json=med),
          "POST", med, note="A non-nurse caregiver who does not send `supervisor_confirmed: true`.")
    body = {**med, "supervisor_confirmed": True}
    added = _save("011-caregiver-add.json", client.post(f"{BASE}/care-plans/{pid}/medications", headers=hc, json=body), "POST", body)
    mid, v = added.json()["medication"]["id"], added.json()["plan_version"]

    patch = {"expected_version": v, "dose_amount": "2", "supervisor_confirmed": True}
    edited = _save("012-caregiver-edit.json", client.patch(f"{BASE}/care-plan-medications/{mid}", headers=hc, json=patch), "PATCH", patch)
    v = edited.json()["plan_version"]
    stop = {"expected_version": v}
    _save("013-caregiver-stop-refused.json", client.post(f"{BASE}/care-plan-medications/{mid}/stop", headers=hc, json=stop),
          "POST", stop, note="Stopping stays nurse-only.")
    stopped = _save("014-nurse-stop.json", client.post(f"{BASE}/care-plan-medications/{mid}/stop", headers=hn, json=stop), "POST", stop)
    late = {"expected_version": stopped.json()["plan_version"], "dose_amount": "3", "supervisor_confirmed": True}
    _save("015-edit-stopped-refused.json", client.patch(f"{BASE}/care-plan-medications/{mid}", headers=hc, json=late), "PATCH", late)
    # a second, nurse-entered medicine so the history shows both actors
    nurse_med = {"name": "Placeholder medicine B", "frequency": "once_daily", "start_date": "2026-11-29"}
    _save("016-nurse-add-no-liaison-needed.json", client.post(f"{BASE}/care-plans/{pid}/medications", headers=hn, json=nurse_med),
          "POST", nurse_med, note="A nurse is not asked for `supervisor_confirmed`.")

    # --- admin console ---------------------------------------------------------------------------------------------
    reviewer = make_admin(db, ["clinical_reviewer"], password=None, full_name="Placeholder Reviewer")
    hr = auth_headers(reviewer)
    _save("020-admin-record-ai-off.json", client.get(f"{ADMIN}/care-plans/{pid}/medication-record", headers=hr),
          note="`MEDICATION_AI_CHECK_ENABLED` is off (the default): `ai_check_enabled` false, `ai_check` null.")
    monkeypatch.setattr(settings, "MEDICATION_AI_CHECK_ENABLED", True)
    monkeypatch.setitem(medication_ai_check.PROVIDERS, "gemini", _Stand_in)
    import asyncio

    asyncio.new_event_loop().run_until_complete(medication_ai_check.check_plan(db, plan["id"]))
    _save("021-admin-record-ai-on.json", client.get(f"{ADMIN}/care-plans/{pid}/medication-record", headers=hr),
          note="Setting on. NOT LIVE: the finding comes from a stand-in provider (no outside AI service is called in a capture); "
               "the shape is the real one.")
    support = make_admin(db, ["support"], password=None)
    _save("022-admin-record-forbidden.json", client.get(f"{ADMIN}/care-plans/{pid}/medication-record", headers=auth_headers(support)),
          note="A role without `careplans.read`.")
