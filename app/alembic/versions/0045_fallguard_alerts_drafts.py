"""FallGuard red-flag events, server drafts and 'Alert my carer', plus an Idempotency-Key on submit.

Revision ID: 0045_fallguard_alerts_drafts
Revises: 0043_care_package_orders
Create Date: 2026-12-01

Three new tables (handover PDF section 9) and two nullable columns, nothing destructive:

* ``fg_red_flag_event``: one row per display of the red-flag outcome (item ids, urgent, the action taken). No health text.
* ``fg_assessment_draft``: the one in-progress assessment per patient, answers sealed (Fernet), deleted on submit, discard or expiry.
* ``fg_carer_alert``: every 'Alert my carer' that passed the consent check. A trigger refuses UPDATE and DELETE, so it is the rate-limit
  ledger and the audit trail in one.
* ``fallguard_assessments.idempotency_key`` and ``request_hash`` (nullable) with a partial unique index per patient. The result columns'
  immutability trigger (0033) only guards the scoring columns, so these insert-time columns need no change to it.

Chain: ``down_revision`` points at the head of develop when this was written; the package-staffing migration (0044) may land first, in
which case re-point it so ``alembic heads`` stays single. No test names this revision as THE head.

Downgrade drops the three tables and the two columns: every red-flag event, draft and carer-alert record is lost.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0045_fallguard_alerts_drafts'
down_revision: Union[str, None] = '0043_care_package_orders'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('fallguard_assessments', sa.Column('idempotency_key', sa.String(128), nullable=True))
    op.add_column('fallguard_assessments', sa.Column('request_hash', sa.String(64), nullable=True))
    op.create_index('uq_fallguard_assessments_idempotency', 'fallguard_assessments', ['patient_id', 'idempotency_key'],
                    unique=True, postgresql_where=sa.text('idempotency_key IS NOT NULL'))

    op.create_table(
        'fg_red_flag_event',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('patient_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('patients.id'), nullable=False),
        sa.Column('client_event_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('triggered', postgresql.ARRAY(sa.String()), nullable=False),
        sa.Column('urgent', sa.Boolean(), nullable=False),
        sa.Column('prompt_attention', sa.Boolean(), nullable=False, server_default='false'),
        sa.Column('action', sa.String(), nullable=True),
        sa.Column('occurred_at', sa.DateTime(), nullable=False),
        sa.Column('recorded_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("action IS NULL OR action IN ('CALL_TAPPED', 'CARER_ALERTED', 'DISMISSED')",
                           name='ck_fg_red_flag_event_action'),
    )
    op.create_index('uq_fg_red_flag_event_client', 'fg_red_flag_event', ['patient_id', 'client_event_id'], unique=True,
                    postgresql_where=sa.text('client_event_id IS NOT NULL'))
    op.create_index('ix_fg_red_flag_event_patient_occurred', 'fg_red_flag_event', ['patient_id', 'occurred_at'])

    op.create_table(
        'fg_assessment_draft',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('patient_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('patients.id'), nullable=False, unique=True),
        sa.Column('questionnaire_version', sa.String(20), nullable=False),
        sa.Column('draft_encrypted', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('expires_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_fg_assessment_draft_expires_at', 'fg_assessment_draft', ['expires_at'])

    op.create_table(
        'fg_carer_alert',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('patient_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('patients.id'), nullable=False),
        sa.Column('outcome', sa.String(), nullable=False),
        sa.Column('idempotency_key', sa.String(128), nullable=True),
        sa.Column('red_flag_event_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('fg_red_flag_event.id'), nullable=True),
        sa.Column('booking_ids', postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False),
        sa.Column('recipient_user_ids', postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False),
        sa.Column('delivered_count', sa.Integer(), nullable=False, server_default='0'),
        sa.Column('requested_at', sa.DateTime(), nullable=False),
        sa.CheckConstraint("outcome IN ('SENT', 'NOT_DELIVERED', 'NO_CARER')", name='ck_fg_carer_alert_outcome'),
    )
    op.create_index('uq_fg_carer_alert_idempotency', 'fg_carer_alert', ['patient_id', 'idempotency_key'], unique=True,
                    postgresql_where=sa.text("idempotency_key IS NOT NULL AND outcome = 'SENT'"))
    op.create_index('ix_fg_carer_alert_patient_requested', 'fg_carer_alert', ['patient_id', 'requested_at'])
    op.execute("""
        CREATE FUNCTION fg_carer_alert_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'fg_carer_alert is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER trg_fg_carer_alert_append_only BEFORE UPDATE OR DELETE ON fg_carer_alert "
               "FOR EACH ROW EXECUTE FUNCTION fg_carer_alert_append_only()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_fg_carer_alert_append_only ON fg_carer_alert")
    op.execute("DROP FUNCTION IF EXISTS fg_carer_alert_append_only()")
    op.drop_table('fg_carer_alert')
    op.drop_table('fg_assessment_draft')
    op.drop_table('fg_red_flag_event')
    op.drop_index('uq_fallguard_assessments_idempotency', table_name='fallguard_assessments')
    op.drop_column('fallguard_assessments', 'request_hash')
    op.drop_column('fallguard_assessments', 'idempotency_key')
