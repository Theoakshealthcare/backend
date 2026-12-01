"""Append one row to the FallGuard audit trail (``fg_audit_log``). The caller owns the transaction (``record`` only adds)."""

from typing import Optional

from sqlalchemy.orm import Session

from app.core.clock import utcnow
from app.db.models.fallguard import FallGuardAuditLog

EXPORT_PDF = "RESULT_PDF_EXPORTED"
VIEWED_BY_CLINICIAN = "RESULT_VIEWED_BY_CLINICIAN"  # a clinician read a client's result (a non-subject read of health data)
OVERRIDES_READ_BY_ADMIN = "OVERRIDES_READ_BY_ADMIN"  # an admin read the reviews and their notes of a result
OVERRIDDEN = "TIER_OVERRIDDEN"  # a clinician reviewed the tier (the tier itself is not written here)


def record(db: Session, *, action: str, object_type: str, object_id, actor_id=None, actor_role: Optional[str] = None,
           subject_id=None) -> FallGuardAuditLog:
    """Ids and an action word only. Never a name, an answer, a tier or any text from the person."""
    row = FallGuardAuditLog(actor_id=actor_id, actor_role=actor_role, action=action, object_type=object_type,
                            object_id=str(object_id), subject_id=subject_id, occurred_at=utcnow())
    db.add(row)
    return row
