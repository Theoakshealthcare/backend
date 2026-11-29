"""FallGuard consent: the append-only ``fg_consent`` table (handover PDF section 9).

Revision ID: 0037_fallguard_consent
Revises: 0034_booking_reschedule
Create Date: 2026-11-29

0033 did not create ``fg_consent`` (it holds the result columns only), so this migration adds it. One row per decision, never
edited: a withdrawal is a new row with ``granted = false``. The current answer for a patient and type is the latest row, and it
only counts while its ``text_version`` is the current consent wording. A trigger refuses UPDATE and DELETE for any client (the
ORM refuses them too), which makes the table the audit trail of consent changes (PDF section 14). No health data is stored.

Chain: ``0037`` sits on 0034 (develop's head when this was written). Open PRs hold 0035 (care alerts) and 0036 (medication
history); whichever merges last must re-point ``down_revision`` at the then-latest head so ``alembic heads`` stays single
(``test_single_head`` fails otherwise).

Downgrade drops the table (the consent record is lost with it).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0037_fallguard_consent'
down_revision: Union[str, None] = '0034_booking_reschedule'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = 'fg_consent'


def upgrade() -> None:
    op.create_table(
        TABLE,
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('patient_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('patients.id'), nullable=False),
        sa.Column('consent_type', sa.String(), nullable=False),
        sa.Column('granted', sa.Boolean(), nullable=False),
        sa.Column('text_version', sa.String(), nullable=False),
        sa.Column('given_by_role', sa.String(), nullable=False),
        sa.Column('proxy_attested', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('recorded_by_user_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('users.id'), nullable=True),
        sa.Column('retention_years', sa.Integer(), nullable=True),
        sa.Column('recorded_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("consent_type IN ('SERVICE', 'SHARING', 'RESEARCH_TRAINING')", name='ck_fg_consent_type'),
        sa.CheckConstraint("given_by_role IN ('CLIENT', 'FAMILY', 'CARER', 'NURSE')", name='ck_fg_consent_given_by_role'),
    )
    op.create_index('ix_fg_consent_patient_type_recorded', TABLE, ['patient_id', 'consent_type', 'recorded_at'])
    op.execute("""
        CREATE FUNCTION fg_consent_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'fg_consent is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER trg_fg_consent_append_only BEFORE UPDATE OR DELETE ON fg_consent "
               "FOR EACH ROW EXECUTE FUNCTION fg_consent_append_only()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_fg_consent_append_only ON fg_consent")
    op.execute("DROP FUNCTION IF EXISTS fg_consent_append_only()")
    op.drop_index('ix_fg_consent_patient_type_recorded', table_name=TABLE)
    op.drop_table(TABLE)
