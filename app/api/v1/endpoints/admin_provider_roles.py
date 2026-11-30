"""Admin: what each provider role must show to be approved (``/admin/provider-roles``).

Reading needs ``caregivers.read``; changing needs ``caregivers.approve`` (the people who decide applications) and writes an
``admin_audit_log`` row. No new permission. See ``app/services/provider_roles.py``.
"""

from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.api.deps import get_db, require_permission
from app.db.models.admin import AdminUser
from app.db.models.caregiver import SERVICE_TYPES
from app.schemas.admin_caregiver import ProviderRoleOut, ProviderRoleWrite
from app.services import provider_roles

router = APIRouter()


def _out(rule: provider_roles.RoleRule) -> ProviderRoleOut:
    return ProviderRoleOut(service_type=rule.service_type, label=rule.label, licence_required=rule.licence_required,
                           licence_label=rule.licence_label)


@router.get("", response_model=List[ProviderRoleOut])
def list_roles(db: Session = Depends(get_db), _admin: AdminUser = Depends(require_permission("caregivers.read"))):
    return [_out(rule) for rule in provider_roles.rules(db).values()]


@router.put("/{service_type}", response_model=ProviderRoleOut,
            responses={404: {"description": "Unknown role"}})
def update_role(
    service_type: str, body: ProviderRoleWrite, request: Request, db: Session = Depends(get_db),
    admin: AdminUser = Depends(require_permission("caregivers.approve")),
):
    """Replace one role's rule. Idempotent: the same body twice writes one audit row."""
    if service_type not in SERVICE_TYPES:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Unknown role")
    return _out(provider_roles.update_rule(
        db, admin_id=admin.id, service_type=service_type, licence_required=body.licence_required,
        licence_label=body.licence_label, reason=body.reason, request=request))
