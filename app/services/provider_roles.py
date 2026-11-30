"""What each provider role must show to be approved, and the licence checklist the admin works through.

The platform names NO regulator or registry. A role's rule is only: is a licence document required, and what is it called
(a generic label such as "Nursing practising licence"). The caregiver types the issuing body on the document; the owner
changes the requirement or the label per role with ``PUT /admin/provider-roles/{role}`` (a row in ``provider_role_rules``;
no row = the defaults below).

A licence document belongs to a role through ``CaregiverDocument.service_type``. One with no role (a legacy upload, or an
older app build) counts for every role the caregiver is granted, so nobody already approved loses anything.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi import Request
from sqlalchemy.orm import Session

from app.db.models.caregiver import SERVICE_TYPE_LABELS, SERVICE_TYPES, Caregiver, CaregiverDocument, CaregiverSkill
from app.db.models.provider_role import ProviderRoleRule
from app.services.audit import AuditService

LICENCE_DOCUMENT_TYPE = "license"  # the stored value is unchanged; only the wording is per role
ISSUING_BODY_LABEL = "Issuing body"
REFERENCE_NUMBER_LABEL = "Licence number"


@dataclass(frozen=True)
class RoleRule:
    service_type: str
    label: str  # the role, e.g. "Physiotherapist"
    licence_required: bool
    licence_label: str  # the document asked for, e.g. "Physiotherapy practising licence"


_DEFAULTS: Dict[str, Dict[str, Any]] = {
    "nurse": dict(licence_required=True, licence_label="Nursing practising licence"),
    "doctor": dict(licence_required=True, licence_label="Medical practising licence"),
    "physiotherapist": dict(licence_required=True, licence_label="Physiotherapy practising licence"),
    "nutritionist": dict(licence_required=True, licence_label="Dietetics / nutrition practising licence"),
    # A carer is not a licensed profession. Identity and the background check still apply; a certificate may be uploaded.
    "caregiver": dict(licence_required=False, licence_label="Care certificate or reference (optional)"),
}
assert set(_DEFAULTS) == set(SERVICE_TYPES)


def rules(db: Session) -> Dict[str, RoleRule]:
    """Every role's rule: the defaults with the owner's overrides applied, in SERVICE_TYPES order."""
    overrides = {r.service_type: r for r in db.query(ProviderRoleRule).all()}
    out: Dict[str, RoleRule] = {}
    for service_type in SERVICE_TYPES:
        base = _DEFAULTS[service_type]
        row = overrides.get(service_type)
        out[service_type] = RoleRule(
            service_type=service_type, label=SERVICE_TYPE_LABELS[service_type],
            licence_required=row.licence_required if row else base["licence_required"],
            licence_label=row.licence_label if row else base["licence_label"])
    return out


def licence_documents(db: Session, caregiver_id: UUID) -> List[CaregiverDocument]:
    return db.query(CaregiverDocument).filter(
        CaregiverDocument.caregiver_id == caregiver_id, CaregiverDocument.document_type == LICENCE_DOCUMENT_TYPE).all()


def _status_for(docs: List[CaregiverDocument]) -> str:
    """verified wins; else pending; else rejected; else missing."""
    statuses = {d.verification_status for d in docs}
    for wanted in ("verified", "pending", "rejected"):
        if wanted in statuses:
            return wanted
    return "missing"


def checklist(db: Session, caregiver: Caregiver, skills: Optional[List[CaregiverSkill]] = None) -> List[Dict[str, Any]]:
    """One line per role the caregiver asked for or was granted: what is needed and where the licence stands.

    ``status`` is verified | pending | rejected | missing | not_required. ``granted`` says an admin has confirmed the skill.
    """
    skills = skills if skills is not None else db.query(CaregiverSkill).filter(CaregiverSkill.caregiver_id == caregiver.id).all()
    granted = {s.service_type for s in skills}
    roles = [t for t in SERVICE_TYPES if t in granted or t in (caregiver.applying_as or [])]
    all_rules = rules(db)
    licences = licence_documents(db, caregiver.id)
    items = []
    for role in roles:
        rule = all_rules[role]
        mine = [d for d in licences if d.service_type in (None, role)]
        items.append({
            "service_type": role, "label": rule.label, "granted": role in granted,
            "licence_required": rule.licence_required, "licence_label": rule.licence_label,
            "status": _status_for(mine) if rule.licence_required else "not_required",
            "document_ids": [d.id for d in mine],
        })
    return items


def unmet_licences(db: Session, caregiver: Caregiver) -> List[Dict[str, str]]:
    """The approval conditions about licences.

    The roles that count are the GRANTED ones (a request grants nothing). While nothing is granted yet, the roles asked for
    are shown instead, so the admin sees the checklist before choosing skills (approval is blocked by NO_SKILLS anyway). With
    neither, the old blanket rule applies: one verified licence document.
    """
    granted = {s.service_type for s in db.query(CaregiverSkill).filter(CaregiverSkill.caregiver_id == caregiver.id)}
    roles = [t for t in SERVICE_TYPES if t in (granted or set(caregiver.applying_as or []))]
    all_rules = rules(db)
    licences = licence_documents(db, caregiver.id)
    unmet: List[Dict[str, str]] = []
    if not roles and not any(d.verification_status == "verified" for d in licences):
        unmet.append({"code": "LICENSE_NOT_VERIFIED", "message": "At least one licence document must be verified"})
    for role in roles:
        rule = all_rules[role]
        if not rule.licence_required:
            continue
        if not any(d.verification_status == "verified" for d in licences if d.service_type in (None, role)):
            unmet.append({"code": "LICENSE_NOT_VERIFIED",
                          "message": f"{rule.licence_label} must be verified (for {rule.label})"})
    if any(d.verification_status == "pending" for d in licences):
        unmet.append({"code": "LICENSE_PENDING", "message": "A licence document is still pending review"})
    return unmet


def missing_licence_for_roles(db: Session, caregiver: Caregiver, roles: List[str]) -> List[str]:
    """Of ``roles``, those that need a licence the caregiver has no verified document for (used when granting a skill)."""
    all_rules = rules(db)
    licences = licence_documents(db, caregiver.id)
    return [r for r in roles if all_rules[r].licence_required
            and not any(d.verification_status == "verified" for d in licences if d.service_type in (None, r))]


def update_rule(db: Session, *, admin_id: UUID, service_type: str, licence_required: bool, licence_label: str,
                reason: Optional[str] = None, request: Optional[Request] = None) -> RoleRule:
    """Set one role's rule. Commits. Idempotent: the same values twice leave one audit row."""
    before = rules(db)[service_type]
    row = db.query(ProviderRoleRule).filter(ProviderRoleRule.service_type == service_type).with_for_update().first()
    if licence_required == before.licence_required and licence_label == before.licence_label:
        db.rollback()
        return before
    if row is None:
        row = ProviderRoleRule(service_type=service_type, licence_required=licence_required, licence_label=licence_label)
        db.add(row)
    row.licence_required, row.licence_label = licence_required, licence_label
    row.updated_at, row.updated_by = datetime.utcnow(), admin_id
    AuditService(db).record(
        admin_user_id=admin_id, action="provider_role.update", entity_type="provider_role", entity_id=service_type,
        before={"licence_required": before.licence_required, "licence_label": before.licence_label},
        after={"licence_required": licence_required, "licence_label": licence_label}, reason=reason, request=request)
    db.commit()
    return rules(db)[service_type]
