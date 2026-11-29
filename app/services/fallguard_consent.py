"""FallGuard consent, enforced at the API layer (handover PDF SR-10, sections 8, 9 and 14).

Three consent types, each a separate decision per patient (``fg_consent``, append-only, newest row wins):

* ``SERVICE``: required. Creating or submitting a FallGuard assessment needs it, at the CURRENT text version (a new version asks
  again). Without it ``FallGuardService.submit_assessment`` refuses with 403 ``fallguard_consent_required``.
* ``SHARING``: optional. ``require(patient_id, "SHARING")`` is the guard that any share or alert to a carer, nurse or family
  member ('Alert my carer', carer notifications for a missed check-in) must call. No such path exists in the code yet; the guard
  is ready for the first one, and a sharing route that skips it is a bug.
* ``RESEARCH_TRAINING``: optional, off by default. A flag only: ``research_training_eligible`` is for the future analytics and
  training export. Nothing else may read it, and declining changes nothing about the result.

The consent wording is data (``fallguard_data/consent_text.json``, version ``text_version``), DRAFT until legal approves it. The
years of retention in the text come from ``settings.FALLGUARD_ASSESSMENT_RETENTION_YEARS`` and are stored on each SERVICE row.
No health data is stored or logged here. ``record`` flushes but does not commit: the endpoint owns the transaction.
"""

import logging
from typing import Any, Dict, Iterable, List, Optional

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models.fallguard import FG_CONSENT_GIVEN_BY, FG_CONSENT_TYPES, FallGuardConsent
from app.services.fallguard_questionnaire import CONSENT_TEXT

log = logging.getLogger(__name__)

TEXT_VERSION: str = CONSENT_TEXT["text_version"]
REQUIRED_TYPES = tuple(t for t in FG_CONSENT_TYPES if CONSENT_TEXT["items"][t]["required"])

# States of one consent type as the app reads them.
GRANTED, OUTDATED, WITHDRAWN, DECLINED, NOT_ANSWERED = "GRANTED", "OUTDATED", "WITHDRAWN", "DECLINED", "NOT_ANSWERED"


class ConsentError(Exception):
    """A consent request the server refuses. ``code`` and ``message`` are stable (the app switches on the code)."""

    def __init__(self, code: str, message: str, http_status: int = 422, fields: Optional[Dict[str, str]] = None):
        super().__init__(message)
        self.code, self.message, self.http_status, self.fields = code, message, http_status, dict(fields or {})


def retention_years() -> int:
    return settings.FALLGUARD_ASSESSMENT_RETENTION_YEARS


def rendered_items() -> List[Dict[str, Any]]:
    years = retention_years()
    return [{"type": t, "required": CONSENT_TEXT["items"][t]["required"],
             "text": CONSENT_TEXT["items"][t]["text"].replace("{retention_years}", str(years))}
            for t in FG_CONSENT_TYPES]


class FallGuardConsentService:
    def __init__(self, db: Session):
        self.db = db

    def _rows(self, patient_id) -> List[FallGuardConsent]:
        return (self.db.query(FallGuardConsent).filter(FallGuardConsent.patient_id == patient_id)
                .order_by(FallGuardConsent.recorded_at, FallGuardConsent.id).all())

    @staticmethod
    def _latest(rows: Iterable[FallGuardConsent]) -> Dict[str, FallGuardConsent]:
        latest: Dict[str, FallGuardConsent] = {}
        for row in rows:  # oldest first, so the last one seen is the newest
            latest[row.consent_type] = row
        return latest

    def states(self, patient_id) -> Dict[str, Dict[str, Any]]:
        """{type: state} for all three types. ``active`` is true only for a grant under the current text version."""
        rows = self._rows(patient_id)
        latest = self._latest(rows)
        ever_granted = {r.consent_type for r in rows if r.granted}
        out: Dict[str, Dict[str, Any]] = {}
        for t in FG_CONSENT_TYPES:
            row = latest.get(t)
            if row is None:
                state = NOT_ANSWERED
            elif row.granted:
                state = GRANTED if row.text_version == TEXT_VERSION else OUTDATED
            else:
                state = WITHDRAWN if t in ever_granted else DECLINED
            out[t] = {"type": t, "state": state, "active": state == GRANTED,
                      "text_version": row.text_version if row else None,
                      "given_by_role": row.given_by_role if row else None,
                      "recorded_at": row.recorded_at if row else None}
        return out

    def is_active(self, patient_id, consent_type: str) -> bool:
        return self.states(patient_id)[consent_type]["active"]

    def require(self, patient_id, consent_type: str) -> None:
        """SR-10: raise 403 ``fallguard_consent_required`` unless the type is active at the current text version."""
        info = self.states(patient_id)[consent_type]
        if info["active"]:
            return
        reason = {OUTDATED: "outdated", WITHDRAWN: "withdrawn"}.get(info["state"], "missing")
        raise ConsentError(
            "fallguard_consent_required",
            "This needs your agreement first." if consent_type == "SERVICE"
            else "Sharing needs your agreement first.",
            http_status=403,
            fields={"consent_type": consent_type, "reason": reason, "text_version": TEXT_VERSION})

    def research_training_eligible(self, patient_id) -> bool:
        """Only the analytics and training export may call this (PDF section 14). Nothing user-facing depends on it."""
        return self.is_active(patient_id, "RESEARCH_TRAINING")

    def record(self, *, patient_id, decisions: List[Dict[str, Any]], text_version: Optional[str], given_by_role: str,
               proxy_attested: bool, user_id=None) -> List[FallGuardConsent]:
        """Append one row per decision that changes the standing answer. A grant must name the current text version (409
        ``fallguard_consent_text_outdated`` otherwise, so the app fetches the new text and asks again); a withdrawal needs no
        version and may be sent at any time. Someone answering for the subject must tick the proxy line. All or none: a refused
        decision adds nothing."""
        if given_by_role not in FG_CONSENT_GIVEN_BY:
            raise ConsentError("fallguard_invalid_role", "Say who is answering.", fields={"given_by_role": "invalid"})
        if given_by_role != "CLIENT" and not proxy_attested:
            raise ConsentError("fallguard_proxy_confirmation_required",
                               "Confirm that you are answering for someone else.", fields={"proxy_attested": "required"})
        types = [d["consent_type"] for d in decisions]
        if not decisions or len(set(types)) != len(types) or any(t not in FG_CONSENT_TYPES for t in types):
            raise ConsentError("fallguard_invalid_consent", "Send each consent type once: SERVICE, SHARING, RESEARCH_TRAINING.")
        if any(d["granted"] for d in decisions) and text_version != TEXT_VERSION:
            raise ConsentError("fallguard_consent_text_outdated",
                               "The consent text has changed. Please read it again.", http_status=409,
                               fields={"text_version": TEXT_VERSION})
        standing = self.states(patient_id)
        rows: List[FallGuardConsent] = []
        for d in decisions:
            t, granted = d["consent_type"], bool(d["granted"])
            current = standing[t]
            if (granted and current["active"]) or (not granted and current["state"] in (WITHDRAWN, DECLINED)):
                continue  # already the standing answer under this text: no noise in the record
            row = FallGuardConsent(
                patient_id=patient_id, consent_type=t, granted=granted, text_version=TEXT_VERSION,
                given_by_role=given_by_role, proxy_attested=given_by_role != "CLIENT",
                recorded_by_user_id=user_id, retention_years=retention_years() if t == "SERVICE" and granted else None)
            self.db.add(row)
            rows.append(row)
            log.info("FallGuard consent recorded type=%s granted=%s", t, granted)  # no ids, no health data
        self.db.flush()
        return rows


def consent_view(db: Session, patient_id) -> Dict[str, Any]:
    states = FallGuardConsentService(db).states(patient_id)
    service_ok = states["SERVICE"]["active"]
    return {
        "text_version": TEXT_VERSION,
        "status": CONSENT_TEXT["status"],
        "language": CONSENT_TEXT["language"],
        "intro": CONSENT_TEXT["intro"],
        "retention_years": retention_years(),
        "items": rendered_items(),
        "proxy_line": CONSENT_TEXT["proxy_line"],
        "answering": CONSENT_TEXT["answering"],
        "consents": [states[t] for t in FG_CONSENT_TYPES],
        "can_use_fallguard": service_ok,
        "needs_consent": not service_ok,
    }
