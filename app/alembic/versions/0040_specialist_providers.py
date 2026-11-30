"""Specialist providers: role-specific licence documents, owner-editable role rules, visit lengths for the specialist services.

Revision ID: 0040_specialist_providers
Revises: 0039_care_notes_append_only
Create Date: 2026-11-30

* ``caregiver_documents`` gains ``service_type`` (which role a licence is for; NULL = unspecified, a legacy upload that counts
  for every role), ``issuing_body`` and ``reference_number`` (both free text, as typed; the platform keeps no list of bodies).
* ``provider_role_rules``: an owner override of the licence requirement and its wording per role. EMPTY by default (the defaults
  are in code, ``app/services/provider_roles.py``), so nothing is seeded.
* ``service_catalog``: doctor, physiotherapist and nutritionist get the 30-minute step, a 60-minute shortest visit (the
  nutritionist keeps the 30-minute shortest booking the owner set in 0027) and their package names. The maximum stays
  1440: no cap the owner never chose, so pricing and enabling one later never silently shortens it. NO price is set and none is enabled: they stay "not bookable on their own" so a care package can create
  their visits. The nurse row is untouched (it is the hourly service). Rows are upserted so a database without them still ends
  with them. An admin can change every value afterwards.

Downgrade drops the two additions and puts the three catalogue rows back as 0026/0027 left them (60/30/1440; nutritionist
30/30/1440, "Nutrition consult").
"""
import uuid
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0040_specialist_providers'
down_revision: Union[str, None] = '0039_care_notes_append_only'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLES = "'nurse','doctor','physiotherapist','caregiver','nutritionist'"
# (service_type, display_name, sort_order, min_minutes)
SPECIALISTS = (
    ("doctor", "Doctor visit", 20, 60),
    ("physiotherapist", "Physiotherapy visit", 30, 60),
    ("nutritionist", "Nutritionist / Dietitian visit", 50, 30),
)
OLD = {
    "doctor": ("Doctor visit", 60), "physiotherapist": ("Physiotherapy visit", 60), "nutritionist": ("Nutrition consult", 30),
}


def upgrade() -> None:
    op.add_column('caregiver_documents', sa.Column('service_type', sa.String(), nullable=True))
    op.add_column('caregiver_documents', sa.Column('issuing_body', sa.String(), nullable=True))
    op.add_column('caregiver_documents', sa.Column('reference_number', sa.String(), nullable=True))
    op.create_check_constraint(
        'ck_caregiver_documents_service_type', 'caregiver_documents',
        f"service_type IS NULL OR service_type IN ({ROLES})")

    op.create_table(
        'provider_role_rules',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('service_type', sa.String(), nullable=False),
        sa.Column('licence_required', sa.Boolean(), nullable=False),
        sa.Column('licence_label', sa.String(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('updated_by', postgresql.UUID(as_uuid=True),
                  sa.ForeignKey('admin_users.id', ondelete='SET NULL'), nullable=True),
        sa.UniqueConstraint('service_type', name='uq_provider_role_rules_service_type'),
        sa.CheckConstraint(f"service_type IN ({ROLES})", name='ck_provider_role_rules_service_type'),
    )

    conn = op.get_bind()
    now = datetime.utcnow()
    for service_type, name, order, minimum in SPECIALISTS:
        conn.execute(sa.text(
            "INSERT INTO service_catalog (id, service_type, enabled, display_name, mode, min_minutes, step_minutes, "
            "max_minutes, sort_order, created_at, updated_at) "
            "VALUES (:id, :st, false, :name, 'home', :min, 30, 1440, :ord, :now, :now) "
            "ON CONFLICT (service_type) DO UPDATE SET display_name = :name, min_minutes = :min, step_minutes = 30, "
            "max_minutes = 1440, updated_at = :now"),
            {"id": uuid.uuid4(), "st": service_type, "name": name, "ord": order, "min": minimum, "now": now})


def downgrade() -> None:
    conn = op.get_bind()
    for service_type, (name, minimum) in OLD.items():
        conn.execute(sa.text(
            "UPDATE service_catalog SET display_name = :name, min_minutes = :min, step_minutes = 30, max_minutes = 1440 "
            "WHERE service_type = :st"), {"name": name, "min": minimum, "st": service_type})
    op.drop_table('provider_role_rules')
    op.drop_constraint('ck_caregiver_documents_service_type', 'caregiver_documents', type_='check')
    op.drop_column('caregiver_documents', 'reference_number')
    op.drop_column('caregiver_documents', 'issuing_body')
    op.drop_column('caregiver_documents', 'service_type')
