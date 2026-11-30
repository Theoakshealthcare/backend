"""Care plan observations: visit notes (slice B2).

Append-only. There is no update and no delete here, on purpose (a correction is a new note), and no database trigger,
because account erasure must be able to blank the body. The body is Fernet ciphertext opened only when a response is built.
Any caregiver assigned to the client may add a note during their in-progress visit (assumption A4), not only a nurse. Notes
never bump the plan's version and never go to a family member in v1 (``family_visible`` defaults to false and nothing sets it).
"""

from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from sqlalchemy import and_, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models.admin import AdminUser
from app.db.models.care_plan import CarePlan, CarePlanObservation
from app.db.models.caregiver import Caregiver
from app.schemas.care_plan import ObservationIn
from app.db.models.booking import Booking, BookingStatus
from app.services import offline_entries as offline
from app.services import visit_windows
from app.services.care_plan_access import PlanAccess, is_care_plan_author, post_visit_note_grace
from app.services.care_plan_tasks import lock_active_plan
from app.services.care_plans import AdminActor, VisitNotInProgress, actor_event, seal, unseal

DEFAULT_LIMIT = 20
MAX_LIMIT = 50


def _out(obs: CarePlanObservation, plan_id: UUID, names: Dict[str, str]) -> Dict[str, Any]:
    if obs.author_caregiver_id is not None:
        author = {"name": names.get(f"c:{obs.author_caregiver_id}", "Caregiver"), "kind": "caregiver"}
    else:
        author = {"name": names.get(f"a:{obs.author_admin_id}", "Clinical Reviewer"), "kind": "admin"}
    return {"id": obs.id, "category": obs.category, "author": author, "created_at": obs.created_at,
            "client_created_at": obs.client_created_at, "addendum_to_id": obs.addendum_to_id,
            "body": unseal(obs.body_encrypted, plan_id, "care_plan_observations.body_encrypted") or ""}


def _names(db: Session, rows: List[CarePlanObservation]) -> Dict[str, str]:
    caregivers = {r.author_caregiver_id for r in rows if r.author_caregiver_id}
    admins = {r.author_admin_id for r in rows if r.author_admin_id}
    names = {f"c:{i}": n for i, n in db.query(Caregiver.id, Caregiver.full_name).filter(Caregiver.id.in_(caregivers))} \
        if caregivers else {}
    if admins:
        names.update({f"a:{i}": n for i, n in db.query(AdminUser.id, AdminUser.full_name).filter(AdminUser.id.in_(admins))})
    return names


def require_note_window(db: Session, caregiver: Caregiver, booking_id: UUID, now: Optional[datetime] = None,
                        client_created_at: Optional[datetime] = None) -> Booking:
    """Re-read the booking under a share lock and refuse unless a note may be added now: the caller's visit is in progress, or
    (the nurse's grace) it was completed no more than ``VOICE_NOTE_POST_VISIT_GRACE_MINUTES`` ago and the caller is an approved
    nurse. A visit the caregiver clocked out of earlier than the grace, or anyone else's, is ``visit_not_in_progress``."""
    now = now or utcnow()
    booking = db.query(Booking).filter(Booking.id == booking_id).populate_existing().with_for_update(read=True).first()
    if booking is None or booking.caregiver_id != caregiver.id:
        raise VisitNotInProgress()
    if booking.status == BookingStatus.IN_PROGRESS:
        return booking
    if (booking.status == BookingStatus.COMPLETED and caregiver.profile_status == "approved"
            and is_care_plan_author(db, caregiver)
            and now <= visit_windows.ended_at(booking) + post_visit_note_grace()):
        return booking
    if client_created_at is not None and booking.status == BookingStatus.COMPLETED:
        nurse = is_care_plan_author(db, caregiver)  # the post-visit grace belongs to the nurse; during the visit anyone may
        if offline.late_entry_allowed(caregiver, booking, client_created_at, now, after_end_ok=nurse):
            return booking
    raise VisitNotInProgress()


def _replay(db: Session, caregiver: Caregiver, plan: CarePlan, payload: ObservationIn) -> Optional[CarePlanObservation]:
    """The note this caregiver already saved under ``payload.client_entry_id`` (same plan, text, category, addendum), else None.
    The same id with other content is ``409 client_entry_id_reused``."""
    row = (db.query(CarePlanObservation).filter(CarePlanObservation.author_caregiver_id == caregiver.id,
                                                CarePlanObservation.client_entry_id == payload.client_entry_id).first())
    if row is None:
        return None
    same = (row.plan_id == plan.id and row.category == payload.category and row.addendum_to_id == payload.addendum_to_id
            and unseal(row.body_encrypted, plan.id, "care_plan_observations.body_encrypted") == payload.body)
    if not same:
        raise offline.id_reused()
    return row


def existing_note(db: Session, caregiver: Caregiver, plan: CarePlan, payload: ObservationIn,
                  client_entry_id: Optional[UUID]) -> Optional[Dict[str, Any]]:
    """The stored note for a retry (so the route can answer 200 before any access check), else None."""
    if client_entry_id is None:
        return None
    row = _replay(db, caregiver, plan, payload.model_copy(update={"client_entry_id": client_entry_id}))
    return _out(row, plan.id, {f"c:{caregiver.id}": caregiver.full_name}) if row is not None else None


def add_observation(db: Session, caregiver: Caregiver, access: PlanAccess, plan: CarePlan, payload: ObservationIn,
                    client_entry_id: Optional[UUID] = None) -> Tuple[Dict[str, Any], bool]:
    """Save one note; returns ``(note, created)``. ``created`` is False for a replay of ``client_entry_id`` (the stored note
    comes back, even if the visit window has closed since). ``client_entry_id`` overrides the body field (it is the
    ``Idempotency-Key`` header resolved by the route)."""
    names = {f"c:{caregiver.id}": caregiver.full_name}
    entry_id = client_entry_id or payload.client_entry_id
    payload = payload.model_copy(update={"client_entry_id": entry_id})
    try:
        lock_active_plan(db, plan.id)
        if entry_id is not None:
            existing = _replay(db, caregiver, plan, payload)
            if existing is not None:
                return _out(existing, plan.id, names), False
        booking = require_note_window(db, caregiver, access.booking.id, client_created_at=payload.client_created_at)
        if payload.addendum_to_id is not None:
            target = db.get(CarePlanObservation, payload.addendum_to_id)
            if target is None or target.plan_id != plan.id:
                raise offline.addendum_invalid()
        obs = CarePlanObservation(plan_id=plan.id, booking_id=booking.id, author_caregiver_id=caregiver.id,
                                  category=payload.category, body_encrypted=seal(payload.body),
                                  client_entry_id=entry_id, client_created_at=offline.plausible_client_time(booking, payload.client_created_at, utcnow()),
                                  addendum_to_id=payload.addendum_to_id)
        db.add(obs)
        db.flush()
        actor_event(db, plan.id, caregiver, "observation.add",
                    {"observation_id": str(obs.id), "category": obs.category})
        db.commit()
    except IntegrityError:
        db.rollback()
        winner = _replay(db, caregiver, plan, payload) if entry_id is not None else None
        if winner is None:
            raise
        return _out(winner, plan.id, names), False
    except Exception:
        db.rollback()
        raise
    db.refresh(obs)
    return _out(obs, plan.id, names), True


def add_admin_observation(db: Session, actor: AdminActor, plan_id: UUID, payload: ObservationIn) -> Dict[str, Any]:
    """A note from a Clinical Reviewer (slice B4): no visit, so no booking. The plan must still be active. Audited."""
    try:
        plan = lock_active_plan(db, plan_id)
        obs = CarePlanObservation(plan_id=plan.id, booking_id=None, author_admin_id=actor.admin.id,
                                  category=payload.category, body_encrypted=seal(payload.body))
        db.add(obs)
        db.flush()
        actor_event(db, plan.id, actor, "observation.add", {"observation_id": str(obs.id), "category": obs.category})
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(obs)
    return _out(obs, plan.id, {f"a:{actor.admin.id}": actor.admin.full_name})


def list_observations(db: Session, plan: CarePlan, before: Optional[datetime], before_id: Optional[UUID], limit: int,
                      category: Optional[str]) -> Dict[str, Any]:
    """Newest first, keyset paged on (``created_at``, ``id``): pass the previous page's ``next_before`` and
    ``next_before_id`` back as ``before`` and ``before_id``. ``before`` alone pages on time (notes with exactly the same
    timestamp as ``before`` are then skipped)."""
    query = db.query(CarePlanObservation).filter(CarePlanObservation.plan_id == plan.id)
    if category is not None:
        query = query.filter(CarePlanObservation.category == category)
    if before is not None and before_id is not None:
        query = query.filter(or_(CarePlanObservation.created_at < before,
                                 and_(CarePlanObservation.created_at == before, CarePlanObservation.id < before_id)))
    elif before is not None:
        query = query.filter(CarePlanObservation.created_at < before)
    rows = query.order_by(CarePlanObservation.created_at.desc(), CarePlanObservation.id.desc()).limit(limit + 1).all()
    more, rows = len(rows) > limit, rows[:limit]
    names = _names(db, rows)
    return {"items": [_out(r, plan.id, names) for r in rows], "next_before": rows[-1].created_at if more else None,
            "next_before_id": rows[-1].id if more else None}
