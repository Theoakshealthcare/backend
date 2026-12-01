"""Red-flag events (handover PDF section 6): the record that an Urgent or prompt-attention outcome was shown, which of R1 to R7 were
yes, and what the person did next. The phone evaluates the red flags itself (offline, SR-1) and queues these events for later; the
server never decides what the person sees. It only records, and it derives ``urgent`` and ``prompt_attention`` with the reference
library's own ``evaluate_red_flags`` rather than trusting a flag from the client, so a client cannot record a lower outcome than the
answers it names.

What is stored: item ids (R1 to R7), the two booleans, the action, two times. What is NEVER stored or logged: answers, free text,
the date of birth, the C5 value (it is used to derive the outcome and dropped). No rate limit (PDF section 17: "Red-flag events: no
limit"); the body is bounded by the seven fixed ids.
"""

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models.fallguard import FG_RED_FLAG_ACTIONS, FallGuardRedFlagEvent
from app.services import fallguard_scoring as scoring
from app.services import offline_entries
from app.services.fallguard_errors import FallGuardSubmissionError
from app.services.fallguard_questionnaire import ITEMS, RED_FLAG_IDS

log = logging.getLogger(__name__)

C5_CODES = tuple(o["code"] for o in ITEMS["C5"]["options"])  # 0 no, 1 yes, 9 not sure


def _refuse(code: str, message: str, **fields: str) -> FallGuardSubmissionError:
    return FallGuardSubmissionError(code, message, fields=fields or None)


def event_view(row: FallGuardRedFlagEvent, replayed: bool = False) -> Dict[str, Any]:
    return {"id": row.id, "client_event_id": row.client_event_id, "triggered": list(row.triggered), "urgent": row.urgent,
            "prompt_attention": row.prompt_attention, "action": row.action, "occurred_at": row.occurred_at,
            "recorded_at": row.recorded_at, "replayed": replayed}


def _find(db: Session, patient_id, client_event_id: UUID) -> Optional[FallGuardRedFlagEvent]:
    return (db.query(FallGuardRedFlagEvent).filter(
        FallGuardRedFlagEvent.patient_id == patient_id, FallGuardRedFlagEvent.client_event_id == client_event_id).first())


def record_event(db: Session, patient_id, *, triggered: List[str], c5: Optional[int], action: Optional[str],
                 occurred_at: Optional[datetime], client_event_id: Optional[UUID], on_demand: bool = False):
    """Store one event. Returns ``(row, created)``: ``created`` is False for a retry of an event already stored. Commits."""
    if not isinstance(triggered, list) or not all(isinstance(t, str) for t in triggered):
        raise _refuse("fallguard_invalid_red_flag", "List the red-flag items that were yes.", triggered="invalid")
    unknown = sorted(set(triggered) - set(RED_FLAG_IDS))
    if unknown or len(set(triggered)) != len(triggered):
        raise _refuse("INVALID_RED_FLAG", "That is not a red-flag item.", triggered="INVALID_RED_FLAG")
    if c5 is not None and (isinstance(c5, bool) or c5 not in C5_CODES):
        raise _refuse("INVALID_ANSWER", "That answer is not one of the choices for the question.", c5="INVALID_ANSWER")
    if action is not None and action not in FG_RED_FLAG_ACTIONS:
        raise _refuse("fallguard_invalid_action", "The action is CALL_TAPPED, CARER_ALERTED or DISMISSED.", action="invalid")
    if not triggered and not on_demand:
        raise _refuse("fallguard_red_flag_event_empty", "Nothing to record: no red-flag item was yes.", triggered="empty")
    outcome = scoring.evaluate_red_flags({rid: True for rid in triggered}, c5)
    urgent = bool(outcome["urgent"] or on_demand)  # the 'I need help now' button opens the Urgent screen with no item yes
    now = utcnow()
    # The phone's clock is believed only when plausible (not ahead of the server, not older than the offline allowance); else
    # the event is filed at the server's own time. ``recorded_at`` is the server's in every case.
    occurred = offline_entries.plausible_client_time(None, occurred_at, now) or now
    ordered = [rid for rid in RED_FLAG_IDS if rid in triggered]
    if client_event_id is not None:
        existing = _find(db, patient_id, client_event_id)
        if existing is not None:
            return _same_or_refuse(existing, ordered, urgent, action), False
    row = FallGuardRedFlagEvent(
        patient_id=patient_id, client_event_id=client_event_id, triggered=ordered, urgent=urgent,
        prompt_attention=bool(outcome["prompt_attention"]), action=action, occurred_at=occurred, recorded_at=now)
    db.add(row)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = _find(db, patient_id, client_event_id) if client_event_id is not None else None
        if winner is None:
            raise
        return _same_or_refuse(winner, ordered, urgent, action), False
    log.info("FallGuard red-flag event recorded urgent=%s items=%d action=%s", urgent, len(ordered), action)  # no ids
    return row, True


def _same_or_refuse(existing: FallGuardRedFlagEvent, ordered: List[str], urgent: bool, action: Optional[str]):
    if list(existing.triggered) != ordered or existing.urgent != urgent or existing.action != action:
        raise FallGuardSubmissionError(
            "idempotency_key_reused", "This event id was already used for a different event. Use a new id.", http_status=409)
    return existing


def get_event(db: Session, patient_id, event_id) -> Optional[FallGuardRedFlagEvent]:
    return (db.query(FallGuardRedFlagEvent).filter(
        FallGuardRedFlagEvent.id == event_id, FallGuardRedFlagEvent.patient_id == patient_id).first())
