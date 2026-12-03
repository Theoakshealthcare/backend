"""Admin workflow for caregiver onboarding: decisions, skills, approve/reject/suspend.

Every method locks the caregiver row (SELECT ... FOR UPDATE), checks the state, changes it,
writes the audit row and commits once, so two admins can't both win a decision and an audit
row always matches a committed change.
"""

from datetime import date, datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import Request
from sqlalchemy import and_, func, or_
from sqlalchemy.orm import Session

from app.db.models.admin import AdminUser
from app.db.models.audit import AdminAuditLog
from app.db.models.booking import Booking, BookingStatus
from app.db.models.user import User
from app.db.models.caregiver import SERVICE_TYPE_LABELS, Caregiver, CaregiverDocument, CaregiverSkill
from app.services import admin_labels, fallguard_override, kyc_admin, provider_roles
from app.services.audit import AuditService

PROFILE_STATUSES = (
    "incomplete", "under_review", "changes_requested", "approved", "rejected", "suspended",
)


class CaregiverNotFound(Exception):
    pass


class DocumentNotFound(Exception):
    pass


class InvalidInput(Exception):
    """A semantically invalid request (maps to 422)."""


class StateConflict(Exception):
    """The caregiver is not in a state that allows the action (maps to 409)."""

    def __init__(self, message: str, unmet: Optional[List[Dict[str, str]]] = None):
        super().__init__(message)
        self.message = message
        self.unmet = unmet or []


def _unmet(code: str, message: str) -> Dict[str, str]:
    return {"code": code, "message": message}


def _snapshot(cg: Caregiver) -> Dict[str, Any]:
    return {
        "profile_status": cg.profile_status,
        "identity_verification_status": cg.identity_verification_status,
        "background_check_status": cg.background_check_status,
        "approved_by": cg.approved_by,
        "approved_at": cg.approved_at,
        "suspended_at": cg.suspended_at,
        "suspension_reason": cg.suspension_reason,
        "rejection_reason": cg.rejection_reason,
        "changes_requested": cg.changes_requested,
    }


class CaregiverApprovalService:
    def __init__(self, db: Session):
        self.db = db
        self.audit = AuditService(db)

    # --- reads ---------------------------------------------------------------

    def list_applications(self, profile_status: str, limit: int, offset: int, identity: Optional[str] = None,
                          requested_role: Optional[str] = None, skill: Optional[str] = None) -> Dict[str, Any]:
        """``requested_role``: the caregiver asked to apply as it ("I apply as"). ``skill``: an admin has granted it."""
        doc_counts = (
            self.db.query(CaregiverDocument.caregiver_id, func.count(CaregiverDocument.id).label("n"))
            .group_by(CaregiverDocument.caregiver_id)
            .subquery()
        )
        conditions = [Caregiver.profile_status == profile_status]
        if identity is not None:
            conditions.append(kyc_admin.queue_condition(identity))
        if requested_role is not None:
            conditions.append(Caregiver.applying_as.any(requested_role))
        if skill is not None:
            conditions.append(self.db.query(CaregiverSkill.id).filter(
                CaregiverSkill.caregiver_id == Caregiver.id, CaregiverSkill.service_type == skill).exists())
        total = self.db.query(Caregiver).filter(*conditions).count()
        submitted = func.coalesce(Caregiver.consent_date, Caregiver.created_at)
        rows = (
            self.db.query(Caregiver, func.coalesce(doc_counts.c.n, 0))
            .outerjoin(doc_counts, doc_counts.c.caregiver_id == Caregiver.id)
            .filter(*conditions)
            .order_by(submitted.asc(), Caregiver.id.asc())
            .limit(limit)
            .offset(offset)
            .all()
        )
        now = datetime.utcnow()
        skills_by_cg: Dict[Any, List[str]] = {}
        for caregiver_id, service_type in self.db.query(CaregiverSkill.caregiver_id, CaregiverSkill.service_type).filter(
                CaregiverSkill.caregiver_id.in_([cg.id for cg, _ in rows])).order_by(CaregiverSkill.service_type):
            if service_type not in skills_by_cg.setdefault(caregiver_id, []):
                skills_by_cg[caregiver_id].append(service_type)
        items = []
        for cg, count in rows:
            when = cg.consent_date or cg.created_at
            items.append({
                "id": cg.id,
                "full_name": cg.full_name,
                "state": cg.state,
                "specialization": cg.specialization,
                "years_of_experience": cg.years_of_experience,
                "submitted_at": when,
                "age_in_days": (now - when).days if when else None,
                "document_count": count,
                "identity_verification_status": cg.identity_verification_status,
                "background_check_status": cg.background_check_status,
                "profile_status": cg.profile_status,
                "requested_skills": list(cg.applying_as or []),
                "skills": skills_by_cg.get(cg.id, []),
            })
        return {"items": items, "total": total, "limit": limit, "offset": offset,
                **kyc_admin.queue_counts(self.db, profile_status)}

    def specialties(self, now: Optional[datetime] = None) -> Dict[str, Any]:
        """Per role: approved providers, how many can be matched right now, and applications asking for it."""
        from datetime import timedelta
        from app.core.config import settings
        from app.db.models.booking import CaregiverLocation
        now = now or datetime.utcnow()
        usable_after = now - timedelta(hours=settings.AVAILABLE_LOCATION_MAX_HOURS)
        out = []
        for service_type, label in SERVICE_TYPE_LABELS.items():
            has_skill = self.db.query(CaregiverSkill.id).filter(
                CaregiverSkill.caregiver_id == Caregiver.id, CaregiverSkill.service_type == service_type).exists()
            approved = self.db.query(func.count(Caregiver.id)).filter(
                Caregiver.profile_status == "approved", Caregiver.suspended_at.is_(None), has_skill).scalar()
            available = self.db.query(func.count(Caregiver.id)).join(
                CaregiverLocation, CaregiverLocation.caregiver_id == Caregiver.id).filter(
                Caregiver.profile_status == "approved", Caregiver.suspended_at.is_(None), has_skill,
                CaregiverLocation.is_available.is_(True), CaregiverLocation.updated_at >= usable_after).scalar()
            applications = self.db.query(func.count(Caregiver.id)).filter(
                Caregiver.profile_status == "under_review", Caregiver.applying_as.any(service_type)).scalar()
            out.append({"service_type": service_type, "label": label, "approved": approved,
                        "available_now": available, "applications": applications})
        return {"specialties": out}

    def get_detail(self, caregiver_id: UUID, admin_user_id: UUID, request: Request) -> Dict[str, Any]:
        cg = self.db.get(Caregiver, caregiver_id)
        if cg is None:
            raise CaregiverNotFound()
        docs = (
            self.db.query(CaregiverDocument)
            .filter(CaregiverDocument.caregiver_id == cg.id)
            .order_by(CaregiverDocument.uploaded_at)
            .all()
        )
        skills = (
            self.db.query(CaregiverSkill)
            .filter(CaregiverSkill.caregiver_id == cg.id)
            .order_by(CaregiverSkill.service_type, CaregiverSkill.sub_specialty)
            .all()
        )
        doc_ids = [str(d.id) for d in docs]
        history = (
            self.db.query(AdminAuditLog, AdminUser.full_name)
            .outerjoin(AdminUser, AdminUser.id == AdminAuditLog.admin_user_id)
            .filter(
                ((AdminAuditLog.entity_type == "caregiver") & (AdminAuditLog.entity_id == str(cg.id)))
                | ((AdminAuditLog.entity_type == "caregiver_document") & AdminAuditLog.entity_id.in_(doc_ids))
            )
            .order_by(AdminAuditLog.created_at.desc())
            .limit(100)
            .all()
        )
        detail = {
            "profile": cg,
            "consents": {
                "terms_accepted": cg.terms_accepted,
                "privacy_policy_accepted": cg.privacy_policy_accepted,
                "background_check_consent": cg.background_check_consent,
                "consent_date": cg.consent_date,
            },
            "documents": [
                {
                    "id": d.id,
                    "document_type": d.document_type,
                    "document_name": d.document_name,
                    "mime_type": d.mime_type,
                    "file_size": d.file_size,
                    "verification_status": d.verification_status,
                    "rejection_reason": d.rejection_reason,
                    "expires_on": d.expires_on,
                    "service_type": d.service_type,
                    "issuing_body": d.issuing_body,
                    "reference_number": d.reference_number,
                    "uploaded_at": d.uploaded_at,
                    "verified_at": d.verified_at,
                    "reviewed_by": d.reviewed_by,
                    # the existing authorized download route; no second file-serving path
                    "download_url": f"/api/v1/caregiver/documents/{d.id}/file",
                }
                for d in docs
            ],
            "identity": kyc_admin.identity_block(self.db, cg),
            "background_check": {
                "status": cg.background_check_status,
                "evidence": cg.background_check_evidence,
                "decided_by": cg.background_check_decided_by,
                "decided_at": cg.background_check_decided_at,
            },
            "decision": {
                "approved_by": cg.approved_by,
                "approved_at": cg.approved_at,
                "suspended_at": cg.suspended_at,
                "suspension_reason": cg.suspension_reason,
                "rejection_reason": cg.rejection_reason,
                "changes_requested": cg.changes_requested,
            },
            "skills": [{"service_type": s.service_type, "sub_specialty": s.sub_specialty} for s in skills],
            # What the caregiver asked for ("I apply as"); display only, grants nothing (see set_skills).
            "requested_skills": list(cg.applying_as or []),
            # One line per requested or granted role: is a licence needed, what is it called, where does it stand.
            "licence_checklist": provider_roles.checklist(self.db, cg, skills),
            "fallguard": self.fallguard_block(cg),
            "audit_history": [
                {
                    "id": h.id, "action": h.action, "action_label": admin_labels.action_label(h.action),
                    "admin_user_id": h.admin_user_id, "admin_name": admin_name,
                    "entity_type": h.entity_type, "entity_id": h.entity_id,
                    "reason": h.reason, "created_at": h.created_at,
                }
                for h, admin_name in history
            ],
        }
        # Viewing identity data and documents is itself an auditable read (AD-FR-85).
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.view",
                          entity_type="caregiver", entity_id=cg.id, request=request)
        self.db.commit()
        return detail

    # --- helpers -------------------------------------------------------------

    def _lock(self, caregiver_id: UUID) -> Caregiver:
        cg = (
            self.db.query(Caregiver)
            .filter(Caregiver.id == caregiver_id)
            .with_for_update()
            .populate_existing()
            .first()
        )
        if cg is None:
            raise CaregiverNotFound()
        return cg

    def _finish(self, cg: Caregiver) -> Caregiver:
        cg.updated_at = datetime.utcnow()
        self.db.commit()
        self.db.refresh(cg)
        return cg

    # --- decisions on evidence -------------------------------------------------

    def decide_document(
        self, doc_id: UUID, admin_user_id: UUID, decision: str, reason: Optional[str],
        expires_on: Optional[date], request: Request,
    ) -> tuple[CaregiverDocument, Caregiver, Optional[List[UUID]]]:
        doc = self.db.get(CaregiverDocument, doc_id)
        if doc is None:
            raise DocumentNotFound()
        cg = self._lock(doc.caregiver_id)  # serialise with approve's document checks
        self.db.refresh(doc)
        before = {
            "verification_status": doc.verification_status, "rejection_reason": doc.rejection_reason,
            "expires_on": doc.expires_on, "verified_at": doc.verified_at, "reviewed_by": doc.reviewed_by,
        }
        doc.verification_status = decision
        doc.reviewed_by = admin_user_id
        if decision == "verified":
            doc.verified_at = datetime.utcnow()
            doc.rejection_reason = None
            doc.expires_on = expires_on
        else:
            doc.verified_at = None
            doc.rejection_reason = reason
        self.audit.record(
            admin_user_id=admin_user_id, action=f"caregiver_document.{decision}",
            entity_type="caregiver_document", entity_id=doc.id,
            before=before,
            after={
                "caregiver_id": doc.caregiver_id, "verification_status": doc.verification_status,
                "rejection_reason": doc.rejection_reason, "expires_on": doc.expires_on,
                "verified_at": doc.verified_at, "reviewed_by": doc.reviewed_by,
            },
            reason=reason, request=request,
        )
        affected = None
        if decision == "rejected" and cg.profile_status == "approved":
            self.db.flush()
            if self.unmet_for_approval(cg, check_state=False):
                affected = self._auto_suspend_if_unqualified(cg, admin_user_id, "licence rejected", request)
        cg.updated_at = datetime.utcnow()
        self.db.commit()
        self.db.refresh(doc)
        self.db.refresh(cg)
        return doc, cg, affected

    def decide_identity(self, caregiver_id: UUID, admin_user_id: UUID, decision: str, notes: str,
                        request: Request, expected_status: Optional[str] = None) -> tuple[Caregiver, Optional[List[UUID]]]:
        cg = self._lock(caregiver_id)
        if expected_status is not None and cg.identity_verification_status != expected_status:
            # the case moved (the provider decided it, or another admin did) between the admin's read and this click
            raise StateConflict(
                "The identity case changed since you opened it. Reload and decide again",
                [_unmet("IDENTITY_CASE_CHANGED", f"Identity is now {cg.identity_verification_status}")])
        before = _snapshot(cg)
        cg.identity_verification_status = decision
        closed = kyc_admin.apply_decision(self.db, cg, admin_user_id, decision)  # the attempts and their events (K5)
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.identity_decision",
                          entity_type="caregiver", entity_id=cg.id, before=before,
                          after={**_snapshot(cg), **closed}, reason=notes, request=request)
        affected = None
        if decision == "failed":
            affected = self._auto_suspend_if_unqualified(cg, admin_user_id, "identity failed", request)
        return self._finish(cg), affected

    def reset_identity(self, caregiver_id: UUID, admin_user_id: UUID, notes: str, request: Request) -> Caregiver:
        """Allow another set of attempts to a caregiver whose identity failed or ran out of attempts (design 7.2, 12.3). It does not
        verify, approve or reinstate anyone: the caregiver is ``pending`` again and goes through the check from the start."""
        cg = self._lock(caregiver_id)
        if not kyc_admin.can_reset(cg, kyc_admin.attempts_of(self.db, cg.id)):
            raise StateConflict(
                "Identity can only be reset when it has failed or its attempts ran out",
                [_unmet("IDENTITY_RESET_NOT_ALLOWED", f"Identity is {cg.identity_verification_status}")])
        before = _snapshot(cg)
        wiped = kyc_admin.apply_reset(self.db, cg, admin_user_id)
        cg.identity_verification_status = "pending"
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.identity_reset",
                          entity_type="caregiver", entity_id=cg.id, before=before,
                          after={**_snapshot(cg), **wiped}, reason=notes, request=request)
        return self._finish(cg)

    def decide_background_check(
        self, caregiver_id: UUID, admin_user_id: UUID, decision: str, notes: str,
        provider_reference: Optional[str], document_id: Optional[UUID], request: Request,
    ) -> tuple[Caregiver, Optional[List[UUID]]]:
        cg = self._lock(caregiver_id)
        if document_id is not None:
            doc = self.db.get(CaregiverDocument, document_id)
            if doc is None or doc.caregiver_id != cg.id:
                raise InvalidInput("document_id does not belong to this caregiver")
        before = _snapshot(cg)
        cg.background_check_status = decision
        cg.background_check_evidence = {
            "notes": notes,
            "provider_reference": provider_reference,
            "document_id": str(document_id) if document_id else None,
        }
        cg.background_check_decided_by = admin_user_id
        cg.background_check_decided_at = datetime.utcnow()
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.background_check_decision",
                          entity_type="caregiver", entity_id=cg.id, before=before,
                          after={**_snapshot(cg), "evidence": cg.background_check_evidence},
                          reason=notes, request=request)
        affected = None
        if decision == "failed":
            affected = self._auto_suspend_if_unqualified(
                cg, admin_user_id, "background check failed", request)
        return self._finish(cg), affected

    def set_skills(self, caregiver_id: UUID, admin_user_id: UUID, skills: List[Dict[str, Optional[str]]],
                   request: Request) -> List[CaregiverSkill]:
        cg = self._lock(caregiver_id)
        seen = set()
        for s in skills:
            key = (s["service_type"], s.get("sub_specialty") or "")
            if key in seen:
                raise InvalidInput(f"duplicate skill: {s['service_type']} / {s.get('sub_specialty')}")
            seen.add(key)
        existing = self.db.query(CaregiverSkill).filter(CaregiverSkill.caregiver_id == cg.id).all()
        if cg.profile_status == "approved":
            # An approved provider is matched at once, so a role that needs a licence cannot be added without a verified one
            # (before approval the same rule is checked by approve).
            added = sorted({s["service_type"] for s in skills} - {e.service_type for e in existing})
            lacking = provider_roles.missing_licence_for_roles(self.db, cg, added)
            if lacking:
                rules = provider_roles.rules(self.db)
                raise InvalidInput("A verified licence is needed before granting: " + ", ".join(
                    f"{rules[r].label} ({rules[r].licence_label})" for r in lacking))
        before = [{"service_type": e.service_type, "sub_specialty": e.sub_specialty} for e in existing]
        for e in existing:
            self.db.delete(e)
        self.db.flush()
        new = [
            CaregiverSkill(caregiver_id=cg.id, service_type=s["service_type"],
                           sub_specialty=s.get("sub_specialty") or None, created_by_admin_id=admin_user_id)
            for s in skills
        ]
        self.db.add_all(new)
        self.audit.record(
            admin_user_id=admin_user_id, action="caregiver.skills_set", entity_type="caregiver",
            entity_id=cg.id, before={"skills": before},
            after={"skills": [{"service_type": n.service_type, "sub_specialty": n.sub_specialty} for n in new]},
            request=request,
        )
        cg.updated_at = datetime.utcnow()
        self.db.commit()
        return new

    def fallguard_block(self, cg: Caregiver) -> Dict[str, Any]:
        """The FallGuard training flag and whether, with their role and licence, this person may review a result."""
        state = fallguard_override.state_for(self.db, cg)
        return {"trained": bool(cg.fallguard_trained), "trained_at": cg.fallguard_trained_at,
                "trained_by": cg.fallguard_trained_by, "can_review_results": state["eligible"],
                "clinical_roles": state["roles"], "blocked_by": state["reason"],
                "blocked_message": None if state["eligible"] else fallguard_override.NOT_ELIGIBLE_MESSAGES[state["reason"]]}

    def set_fallguard_trained(self, caregiver_id: UUID, admin_user_id: UUID, trained: bool, reason: Optional[str],
                              request: Request) -> Dict[str, Any]:
        """Set or clear the FallGuard training flag. Audited with who, when and the reason. Idempotent: setting the value it already
        has changes and writes nothing. Does not need the caregiver to be a clinician yet (``can_review_results`` says what is missing)."""
        cg = self._lock(caregiver_id)
        if bool(cg.fallguard_trained) != trained:
            before = {"fallguard_trained": bool(cg.fallguard_trained)}
            cg.fallguard_trained = trained
            cg.fallguard_trained_at = datetime.utcnow() if trained else None
            cg.fallguard_trained_by = admin_user_id if trained else None
            self.audit.record(
                admin_user_id=admin_user_id, action="caregiver.fallguard_training_set" if trained else "caregiver.fallguard_training_cleared",
                entity_type="caregiver", entity_id=cg.id, before=before, after={"fallguard_trained": trained}, reason=reason,
                request=request)
            cg.updated_at = datetime.utcnow()
            self.db.commit()
            self.db.refresh(cg)
        else:
            self.db.rollback()
            cg = self.db.get(Caregiver, caregiver_id)
        return self.fallguard_block(cg)

    # --- lifecycle -------------------------------------------------------------

    def unmet_for_approval(self, cg: Caregiver, check_state: bool = True) -> List[Dict[str, str]]:
        unmet: List[Dict[str, str]] = []
        if check_state and cg.profile_status != "under_review":
            unmet.append(_unmet("INVALID_STATE", f"Application is '{cg.profile_status}', not 'under_review'"))
        # Licences are asked per GRANTED role (a carer needs none by default; the owner can change it per role).
        for item in provider_roles.unmet_licences(self.db, cg):
            unmet.append(_unmet(item["code"], item["message"]))
        if cg.identity_verification_status != "verified":
            unmet.append(_unmet("IDENTITY_NOT_VERIFIED", "Identity must be verified"))
        if cg.background_check_status != "cleared":
            unmet.append(_unmet("BACKGROUND_CHECK_NOT_CLEARED", "The background check must be cleared"))
        has_skill = self.db.query(CaregiverSkill.id).filter(CaregiverSkill.caregiver_id == cg.id).first()
        if not has_skill:
            message = "At least one service skill must be set"
            if cg.applying_as:
                # Text only: the rule is unchanged (a request is not a skill; an admin must still confirm one).
                labels = ", ".join(SERVICE_TYPE_LABELS.get(t, t) for t in cg.applying_as)
                message += f" (the caregiver requested: {labels})"
            unmet.append(_unmet("NO_SKILLS", message))
        if not (cg.terms_accepted and cg.privacy_policy_accepted and cg.background_check_consent):
            unmet.append(_unmet(
                "CONSENTS_NOT_ACCEPTED",
                "Terms, privacy policy and background-check consent must all be accepted",
            ))
        return unmet

    def approve(self, caregiver_id: UUID, admin_user_id: UUID, request: Request) -> Caregiver:
        cg = self._lock(caregiver_id)
        unmet = self.unmet_for_approval(cg)
        if unmet:
            raise StateConflict("Cannot approve: preconditions not met", unmet)
        before = _snapshot(cg)
        cg.profile_status = "approved"
        cg.approved_by = admin_user_id
        cg.approved_at = datetime.utcnow()
        cg.rejection_reason = None
        cg.changes_requested = None
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.approve", entity_type="caregiver",
                          entity_id=cg.id, before=before, after=_snapshot(cg), request=request)
        return self._finish(cg)

    def reject(self, caregiver_id: UUID, admin_user_id: UUID, reason: str, request: Request) -> Caregiver:
        cg = self._lock(caregiver_id)
        if cg.profile_status not in ("under_review", "changes_requested"):
            raise StateConflict(f"Cannot reject an application that is '{cg.profile_status}'")
        before = _snapshot(cg)
        cg.profile_status = "rejected"
        cg.rejection_reason = reason
        cg.changes_requested = None
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.reject", entity_type="caregiver",
                          entity_id=cg.id, before=before, after=_snapshot(cg), reason=reason, request=request)
        return self._finish(cg)

    def request_changes(self, caregiver_id: UUID, admin_user_id: UUID, items: List[str], note: str,
                        request: Request) -> Caregiver:
        cg = self._lock(caregiver_id)
        if cg.profile_status != "under_review":
            raise StateConflict(f"Cannot request changes on an application that is '{cg.profile_status}'")
        before = _snapshot(cg)
        cg.profile_status = "changes_requested"
        cg.changes_requested = {"items": items, "note": note}
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.request_changes",
                          entity_type="caregiver", entity_id=cg.id, before=before, after=_snapshot(cg),
                          reason=note, request=request)
        return self._finish(cg)

    def _apply_suspend(self, cg: Caregiver, admin_user_id: UUID, reason: str, request: Request,
                       action: str = "caregiver.suspend") -> List[UUID]:
        """Suspend an approved caregiver inside the caller's transaction (no commit)."""
        before = _snapshot(cg)
        cg.profile_status = "suspended"
        cg.suspended_at = datetime.utcnow()
        cg.suspension_reason = reason
        # Upcoming accepted bookings and any already en route need reassignment by ops. There is no ops queue yet, so
        # they are listed in the response and the audit row.
        affected = [
            row.id for row in self.db.query(Booking.id)
            .filter(Booking.caregiver_id == cg.id,
                    or_(Booking.status == BookingStatus.EN_ROUTE,
                        and_(Booking.status == BookingStatus.ACCEPTED,
                             Booking.scheduled_date > datetime.utcnow())))
            .order_by(Booking.scheduled_date).all()
        ]
        self.audit.record(admin_user_id=admin_user_id, action=action, entity_type="caregiver",
                          entity_id=cg.id, before=before,
                          after={**_snapshot(cg), "affected_bookings": affected}, reason=reason,
                          request=request)
        return affected

    def _auto_suspend_if_unqualified(self, cg: Caregiver, admin_user_id: UUID, trigger: str,
                                     request: Request) -> Optional[List[UUID]]:
        """A negative decision on an approved caregiver must not leave them bookable."""
        if cg.profile_status != "approved":
            return None
        return self._apply_suspend(cg, admin_user_id, f"{trigger} after approval", request,
                                   action="caregiver.auto_suspend")

    def suspend(self, caregiver_id: UUID, admin_user_id: UUID, reason: str,
                request: Request) -> tuple[Caregiver, List[UUID]]:
        cg = self._lock(caregiver_id)
        if cg.profile_status != "approved":
            raise StateConflict(f"Cannot suspend a caregiver that is '{cg.profile_status}'")
        affected = self._apply_suspend(cg, admin_user_id, reason, request)
        return self._finish(cg), affected

    def reinstate(self, caregiver_id: UUID, admin_user_id: UUID, request: Request) -> Caregiver:
        cg = self._lock(caregiver_id)
        if cg.profile_status != "suspended":
            raise StateConflict(f"Cannot reinstate a caregiver that is '{cg.profile_status}'")
        owner_active = self.db.query(User.is_active).filter(User.id == cg.user_id).scalar()
        if not owner_active or cg.suspension_reason == "account_erased":
            raise StateConflict("Cannot reinstate: the account was deleted by its owner")
        unmet = self.unmet_for_approval(cg, check_state=False)
        if unmet:
            raise StateConflict("Cannot reinstate: preconditions not met", unmet)
        before = _snapshot(cg)
        cg.profile_status = "approved"
        cg.suspended_at = None
        cg.suspension_reason = None
        self.audit.record(admin_user_id=admin_user_id, action="caregiver.reinstate", entity_type="caregiver",
                          entity_id=cg.id, before=before, after=_snapshot(cg), request=request)
        return self._finish(cg)
