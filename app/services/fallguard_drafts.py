"""Server drafts of an in-progress FallGuard assessment (handover PDF sections 8, 10 and 17): save after every answer, read it back
on another phone, discard it. At most one per patient. Nothing is scored here; the draft is only what the app needs to put the person
back where they were (the answers so far, the date of birth, the step and the way they came).

* Consent: saving health answers on the server needs the SERVICE consent (SR-10), at the current text version. Reading and discarding
  never need it (a person may always read and delete their own data).
* Sealed (Fernet) like a stored result; the plain columns hold only ids, the questionnaire version and times.
* Expires 30 days after the LAST save (``FALLGUARD_DRAFT_EXPIRY_DAYS``): a read after that finds nothing and deletes the row, and the
  ``purge_expired`` job deletes the rest. Deleted, not kept as ABANDONED: an unfinished health record nobody asked us to keep has no
  reason to stay, and only the answers (not a status) are health data.
* Deleted in the same transaction as the submit that replaces it (``FallGuardService.submit_assessment``).
* Last write wins: each save replaces the whole draft. The app autosaves the full state, so there is no merge to get wrong.
"""

import logging
import re
from datetime import date, datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.core.config import settings
from app.db.models.fallguard import FallGuardDraft
from app.services import fallguard_questionnaire as questionnaire
from app.services.fallguard_consent import ConsentError, FallGuardConsentService
from app.services.fallguard_errors import FallGuardSubmissionError

log = logging.getLogger(__name__)

MAX_ANSWERS = 60  # 34 items plus 7 red flags is the most a real assessment has
MAX_TRAIL = 120
MAX_TEXT = 500  # a C7 free-text entry
MAX_LIST = 40
_STEP = re.compile(r"^[A-Za-z0-9_.:-]{1,24}$")  # the app's step ids: "dob", "item:A3", "redflags", "review"


def _bad(message: str, **fields: str) -> FallGuardSubmissionError:
    return FallGuardSubmissionError("fallguard_invalid_draft", message, fields=fields or None)


def _major(version: Optional[str]) -> str:
    return (version or "").split(".")[0]


def _clean_answers(answers: Any) -> List[Dict[str, Any]]:
    if not isinstance(answers, list) or len(answers) > MAX_ANSWERS:
        raise _bad("Too many answers for one draft.", answers="invalid")
    seen, out = set(), []
    for entry in answers:
        qid = entry.get("question_id") if isinstance(entry, dict) else None
        value = entry.get("answer") if isinstance(entry, dict) else None
        item = questionnaire.ITEMS.get(qid) if isinstance(qid, str) else None
        if qid in seen or (qid not in questionnaire.RED_FLAG_IDS and (item is None or item["type"] == "derived")):
            raise _bad("One of the answers is not part of the assessment.", question_id=str(qid)[:16])
        seen.add(qid)
        if qid in questionnaire.RED_FLAG_IDS:
            if not isinstance(value, bool):
                raise _bad("A red-flag answer is true or false.", question_id=qid)
        elif not _plain(value):
            raise _bad("That answer cannot be saved.", question_id=qid)
        out.append({"question_id": qid, "answer": value})
    return out


def _plain(value: Any) -> bool:
    """A number, a bool, a short string, a short list of those, or a flat object of them (demographics): what an answer can be."""
    if value is None or isinstance(value, (bool, int, float)):
        return True
    if isinstance(value, str):
        return len(value) <= MAX_TEXT
    if isinstance(value, list):
        return len(value) <= MAX_LIST and all(isinstance(v, (bool, int, float, str)) and _plain(v) for v in value)
    if isinstance(value, dict):
        return (len(value) <= MAX_LIST and all(isinstance(k, str) and len(k) <= 40 for k in value)
                and all(isinstance(v, (bool, int, float, str)) and _plain(v) for v in value.values()))
    return False


def draft_view(row: FallGuardDraft) -> Dict[str, Any]:
    body = row.draft_json
    return {
        "questionnaire_version": row.questionnaire_version,
        # A draft made under another questionnaire MAJOR version cannot be resumed: the items may differ. The app drops it.
        "compatible": _major(row.questionnaire_version) == _major(questionnaire.QUESTIONNAIRE_VERSION),
        "date_of_birth": body.get("date_of_birth"),
        "answers": body.get("answers", []),
        "step": body.get("step"),
        "trail": body.get("trail", []),
        "updated_at": row.updated_at,
        "expires_at": row.expires_at,
    }


def _live(db: Session, patient_id, now: datetime) -> Optional[FallGuardDraft]:
    row = db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient_id).first()
    if row is not None and row.expires_at <= now:
        db.delete(row)
        db.commit()
        return None
    return row


def get_draft(db: Session, patient_id) -> Optional[Dict[str, Any]]:
    row = _live(db, patient_id, utcnow())
    return draft_view(row) if row is not None else None


def save_draft(db: Session, patient_id, *, questionnaire_version: str, date_of_birth: Optional[date],
               answers: Any, step: Optional[str], trail: Optional[List[str]]) -> Dict[str, Any]:
    """Create or replace the patient's draft. Commits."""
    try:
        FallGuardConsentService(db).require(patient_id, "SERVICE")
    except ConsentError as exc:
        raise FallGuardSubmissionError(exc.code, exc.message, fields=exc.fields, http_status=exc.http_status) from exc
    now = utcnow()
    if date_of_birth is not None and date_of_birth > date.today() + timedelta(days=1):
        raise _bad("Date of birth is in the future.", date_of_birth="future")
    if not isinstance(questionnaire_version, str) or not 1 <= len(questionnaire_version) <= 20:
        raise _bad("Say which questionnaire version the answers are for.", questionnaire_version="invalid")
    trail = trail or []
    if (step is not None and not _STEP.match(step)) or len(trail) > MAX_TRAIL or not all(
            isinstance(t, str) and _STEP.match(t) for t in trail):
        raise _bad("The saved position is not valid.", step="invalid")
    body = {"date_of_birth": date_of_birth.isoformat() if date_of_birth else None, "answers": _clean_answers(answers),
            "step": step, "trail": trail}
    for attempt in (1, 2):
        row = db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient_id).first()
        if row is None:
            row = FallGuardDraft(patient_id=patient_id, created_at=now)
            db.add(row)
        row.questionnaire_version, row.updated_at = questionnaire_version, now
        row.expires_at = now + timedelta(days=settings.FALLGUARD_DRAFT_EXPIRY_DAYS)
        row.draft_json = body
        try:
            db.commit()
            break
        except IntegrityError:  # two first saves at once (two phones, two autosaves): the other won, so update its row instead
            db.rollback()
            if attempt == 2:
                raise
    log.info("FallGuard draft saved answers=%d", len(body["answers"]))  # no ids, no answers
    return draft_view(row)


def discard_draft(db: Session, patient_id) -> bool:
    """Delete the draft. True when there was one. Never refused (no consent needed to delete your own data). Commits."""
    deleted = db.query(FallGuardDraft).filter(FallGuardDraft.patient_id == patient_id).delete(synchronize_session=False)
    db.commit()
    return bool(deleted)


def purge_expired(db: Session, now: Optional[datetime] = None) -> int:
    """Delete every draft past its expiry (the worker runs this daily). Returns how many. Commits."""
    deleted = db.query(FallGuardDraft).filter(FallGuardDraft.expires_at <= (now or utcnow())).delete(
        synchronize_session=False)
    db.commit()
    if deleted:
        log.info("FallGuard drafts purged count=%d", deleted)
    return deleted
