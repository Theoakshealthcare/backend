import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, Column, DateTime, ForeignKey, String

from sqlalchemy.dialects.postgresql import UUID

from app.db.base import Base


class ProviderRoleRule(Base):
    """An owner override of what a provider role must show to be approved (``services/provider_roles``).

    The defaults live in code; a row exists only once an admin has changed a role, so an empty table means "defaults".
    ``licence_label`` is the generic name of the licence document asked for (the platform names no regulator).
    """
    __tablename__ = "provider_role_rules"
    __table_args__ = (
        CheckConstraint(
            "service_type IN ('nurse','doctor','physiotherapist','caregiver','nutritionist')",
            name="ck_provider_role_rules_service_type",
        ),
    )

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    service_type = Column(String, nullable=False, unique=True)
    licence_required = Column(Boolean, nullable=False)
    licence_label = Column(String, nullable=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)
    updated_by = Column(UUID(as_uuid=True), ForeignKey("admin_users.id", ondelete="SET NULL"), nullable=True)
