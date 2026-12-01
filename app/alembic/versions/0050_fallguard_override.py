"""FallGuard tier override: the append-only ``fg_override`` table and the ``fallguard_trained`` flag on the caregiver.

Revision ID: 0050_fallguard_override
Revises: 0047_fallguard_audit_log
Create Date: 2026-12-01

``fg_override`` (handover PDF section 9): one row per review of a result's tier by a trained clinician. The stored result is never
edited; the latest override of an assessment is the tier shown. A trigger refuses DELETE and every UPDATE except one that changes
only ``note_encrypted`` (key rotation re-seals it; erasure of the person's data sets it NULL). A CHECK keeps ``lowered_below_gate``
false: the service refuses a review below the safety gate's floor, and the table agrees.

``caregivers.fallguard_trained`` (false for everyone) with who set it and when; only an admin writes it.

Chain: written on 0047 (the develop head at the time). Backend #112 and #113 (0048, 0049) were about to merge; re-point ``down_revision``
to 0049 before pushing. Tests assert a parent and one head, never "is the head".

Downgrade drops the table (every override is lost) and the three columns.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0050_fallguard_override'
down_revision: Union[str, None] = '0047_fallguard_audit_log'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_REASONS = ("'RECENT_FALL_NOT_CAPTURED', 'COGNITIVE_IMPAIRMENT_AFFECTED_ANSWERS', 'INFORMANT_DISAGREES', "
            "'SCORE_UNDERSTATED_RISK', 'SCORE_OVERSTATED_RISK', 'OBJECTIVE_TEST_FINDINGS', 'OTHER'")
# Every column except note_encrypted: an UPDATE may change that one and nothing else.
_FROZEN = ("id", "seq", "assessment_id", "patient_id", "clinician_id", "clinician_role", "original_tier", "previous_tier",
           "gate_tier", "new_tier", "reason_code", "lowered_below_gate", "created_at", "idempotency_key")


def upgrade() -> None:
    op.add_column('caregivers', sa.Column('fallguard_trained', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column('caregivers', sa.Column('fallguard_trained_at', sa.DateTime(), nullable=True))
    op.add_column('caregivers', sa.Column('fallguard_trained_by', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key('fk_caregivers_fallguard_trained_by', 'caregivers', 'admin_users', ['fallguard_trained_by'], ['id'])

    op.create_table(
        'fg_override',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('seq', sa.BigInteger(), sa.Identity(always=True), nullable=False),
        sa.Column('assessment_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('fallguard_assessments.id'), nullable=False),
        sa.Column('patient_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('patients.id'), nullable=False),
        sa.Column('clinician_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=False),
        sa.Column('clinician_role', sa.String(), nullable=False),
        sa.Column('original_tier', sa.String(), nullable=False),
        sa.Column('previous_tier', sa.String(), nullable=False),
        sa.Column('gate_tier', sa.String(), nullable=False),
        sa.Column('new_tier', sa.String(), nullable=False),
        sa.Column('reason_code', sa.String(), nullable=False),
        sa.Column('note_encrypted', sa.Text(), nullable=True),
        sa.Column('lowered_below_gate', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('idempotency_key', sa.String(128), nullable=True),
        sa.UniqueConstraint('seq', name='uq_fg_override_seq'),
        sa.CheckConstraint("new_tier IN ('LOW', 'INTERMEDIATE', 'HIGH')", name='ck_fg_override_new_tier'),
        sa.CheckConstraint(f"reason_code IN ({_REASONS})", name='ck_fg_override_reason_code'),
        sa.CheckConstraint("lowered_below_gate = false", name='ck_fg_override_never_below_gate'),
    )
    op.create_index('ix_fg_override_assessment_seq', 'fg_override', ['assessment_id', 'seq'])
    op.create_index('uq_fg_override_idempotency', 'fg_override', ['assessment_id', 'clinician_id', 'idempotency_key'], unique=True,
                    postgresql_where=sa.text('idempotency_key IS NOT NULL'))
    op.create_index('ix_fg_override_clinician_created', 'fg_override', ['clinician_id', 'created_at'])
    old_row = ", ".join(f"OLD.{c}" for c in _FROZEN)
    new_row = ", ".join(f"NEW.{c}" for c in _FROZEN)
    op.execute(f"""
        CREATE FUNCTION fg_override_append_only() RETURNS trigger AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'fg_override is append-only';
            END IF;
            IF ROW({new_row}) IS DISTINCT FROM ROW({old_row}) THEN
                RAISE EXCEPTION 'fg_override is append-only';
            END IF;
            RETURN NEW;
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER trg_fg_override_append_only BEFORE UPDATE OR DELETE ON fg_override "
               "FOR EACH ROW EXECUTE FUNCTION fg_override_append_only()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_fg_override_append_only ON fg_override")
    op.execute("DROP FUNCTION IF EXISTS fg_override_append_only()")
    op.drop_table('fg_override')
    op.drop_constraint('fk_caregivers_fallguard_trained_by', 'caregivers', type_='foreignkey')
    op.drop_column('caregivers', 'fallguard_trained_by')
    op.drop_column('caregivers', 'fallguard_trained_at')
    op.drop_column('caregivers', 'fallguard_trained')
