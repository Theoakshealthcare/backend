"""Medication history and the AI check: ``care_plan_medication_revisions`` and ``care_plan_medication_checks``.

Revision ID: 0036_medication_history
Revises: 0034_booking_reschedule
Create Date: 2026-11-29

Clinician pack s2: caregivers may add and edit medications, so every write is kept as a before/after revision, and an
optional background AI check stores advisory text for a clinician.

Numbering: 0035 (care alerts, PR #88) is open and not merged; this migration is pointed at 0034, the single head on
``develop`` when it was written. The lead re-points ``down_revision`` at merge time so ``alembic heads`` stays single.

* ``care_plan_medication_revisions``: append-only; ``before_encrypted`` / ``after_encrypted`` are Fernet-sealed JSON snapshots
  (health text), ``changed_fields`` holds field names only.
* ``care_plan_medication_checks``: one row per AI check run; written only when ``MEDICATION_AI_CHECK_ENABLED`` is on.

Existing medications get no revision row (their history before this change was the event trail only). Downgrade drops both
tables and the history in them.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0036_medication_history'
down_revision: Union[str, None] = '0034_booking_reschedule'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'care_plan_medication_revisions',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('plan_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_plans.id'), nullable=False),
        sa.Column('medication_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_plan_medications.id'), nullable=False),
        sa.Column('action', sa.String(), nullable=False),
        sa.Column('actor_type', sa.String(), nullable=False),
        sa.Column('actor_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('supervisor_confirmed', sa.Boolean(), nullable=True),
        sa.Column('changed_fields', postgresql.ARRAY(sa.String()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column('before_encrypted', sa.Text(), nullable=True),
        sa.Column('after_encrypted', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("action IN ('add', 'update', 'stop')", name='ck_care_plan_medication_revisions_action'),
        sa.CheckConstraint("actor_type IN ('caregiver', 'admin', 'system')", name='ck_care_plan_medication_revisions_actor'),
    )
    op.create_index('ix_care_plan_medication_revisions_plan_created', 'care_plan_medication_revisions',
                    ['plan_id', 'created_at'])
    op.create_index('ix_care_plan_medication_revisions_medication', 'care_plan_medication_revisions', ['medication_id'])

    op.create_table(
        'care_plan_medication_checks',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('plan_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_plans.id'), nullable=False),
        sa.Column('status', sa.String(), nullable=False),
        sa.Column('provider', sa.String(), nullable=False),
        sa.Column('medication_count', sa.Integer(), nullable=False),
        sa.Column('findings_encrypted', sa.Text(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("status IN ('clear', 'flagged')", name='ck_care_plan_medication_checks_status'),
    )
    op.create_index('ix_care_plan_medication_checks_plan_created', 'care_plan_medication_checks', ['plan_id', 'created_at'])


def downgrade() -> None:
    op.drop_index('ix_care_plan_medication_checks_plan_created', table_name='care_plan_medication_checks')
    op.drop_table('care_plan_medication_checks')
    op.drop_index('ix_care_plan_medication_revisions_medication', table_name='care_plan_medication_revisions')
    op.drop_index('ix_care_plan_medication_revisions_plan_created', table_name='care_plan_medication_revisions')
    op.drop_table('care_plan_medication_revisions')
