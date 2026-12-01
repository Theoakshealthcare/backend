"""FallGuard audit log: the append-only ``fg_audit_log`` (handover PDF sections 9 and 14).

Revision ID: 0047_fallguard_audit_log
Revises: 0045_fallguard_alerts_drafts
Create Date: 2026-12-01

One table. A row says who did what to which object and when (ids and an action word only). The first user is the result summary
PDF export (every export is audited). A trigger refuses UPDATE and DELETE.

Chain: this sits on 0045 (backend PR #108, not merged when this was written), skipping 0046 so the care-package admin migration may take
it. If the order changes, re-point ``down_revision``; no test names this revision as THE head.

Downgrade drops the table (the audit trail is lost).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0047_fallguard_audit_log'
down_revision: Union[str, None] = '0045_fallguard_alerts_drafts'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        'fg_audit_log',
        sa.Column('id', sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column('actor_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('actor_role', sa.String(), nullable=True),
        sa.Column('action', sa.String(), nullable=False),
        sa.Column('object_type', sa.String(), nullable=False),
        sa.Column('object_id', sa.String(), nullable=False),
        sa.Column('subject_id', postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column('occurred_at', sa.DateTime(), nullable=False),
    )
    op.create_index('ix_fg_audit_log_subject_occurred', 'fg_audit_log', ['subject_id', 'occurred_at'])
    op.execute("""
        CREATE FUNCTION fg_audit_log_append_only() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'fg_audit_log is append-only';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("CREATE TRIGGER trg_fg_audit_log_append_only BEFORE UPDATE OR DELETE ON fg_audit_log "
               "FOR EACH ROW EXECUTE FUNCTION fg_audit_log_append_only()")


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_fg_audit_log_append_only ON fg_audit_log")
    op.execute("DROP FUNCTION IF EXISTS fg_audit_log_append_only()")
    op.drop_table('fg_audit_log')
