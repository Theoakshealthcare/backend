"""Care notes: append-only follow-ups and offline sync (client idempotency key, device time, addendum link, vitals created_at).

Revision ID: 0039_care_notes_append_only
Revises: 0038_care_package_catalogue
Create Date: 2026-11-30

Adds, to ``visit_documentation``, ``care_plan_observations``, ``booking_notes`` and ``patient_vitals``: ``client_entry_id`` (the phone's idempotency
key, unique per author while set, so a retry from the offline queue can never duplicate an entry) and ``client_created_at`` (the
phone's clock when the entry was written, audit only). The three note tables also get ``addendum_to_id`` (a follow-up note points at
the note it continues). ``patient_vitals`` gets ``created_at``, the server's clock (it only had the client-supplied
``recorded_at``; existing rows are backfilled from ``recorded_at``) and ``corrects_vital_id``: a correction is a new reading that
points at the one it supersedes, never an in-place edit.

The number 0039 was reserved for this slice; the current single head on develop is 0038, so ``down_revision`` points there and the
lead re-points the chain when 0036 / 0037 / 0038 merge. No test may name this revision as THE head.

Downgrade drops the new columns and indexes (idempotency keys, device times and addendum links are lost; the notes stay).
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0039_care_notes_append_only'
down_revision: Union[str, None] = '0038_care_package_catalogue'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

UUID = postgresql.UUID(as_uuid=True)


def upgrade() -> None:
    for table, owner in (('visit_documentation', 'caregiver_id'), ('care_plan_observations', 'author_caregiver_id'),
                         ('booking_notes', 'caregiver_id')):
        op.add_column(table, sa.Column('client_entry_id', UUID, nullable=True))
        op.add_column(table, sa.Column('client_created_at', sa.DateTime(), nullable=True))
        op.add_column(table, sa.Column('addendum_to_id', UUID, sa.ForeignKey(f'{table}.id'), nullable=True))
        op.create_index(f'uq_{table}_client_entry', table, [owner, 'client_entry_id'], unique=True,
                        postgresql_where=sa.text('client_entry_id IS NOT NULL'))

    op.add_column('patient_vitals', sa.Column('client_entry_id', UUID, nullable=True))
    op.add_column('patient_vitals', sa.Column('client_created_at', sa.DateTime(), nullable=True))
    op.add_column('patient_vitals', sa.Column('created_at', sa.DateTime(), nullable=True))
    op.add_column('patient_vitals', sa.Column('corrects_vital_id', UUID, sa.ForeignKey('patient_vitals.id'), nullable=True))
    op.execute("UPDATE patient_vitals SET created_at = COALESCE(recorded_at, now() at time zone 'utc')")
    op.alter_column('patient_vitals', 'created_at', nullable=False,
                    server_default=sa.text("(now() at time zone 'utc')"))
    op.create_index('uq_patient_vitals_client_entry', 'patient_vitals', ['recorded_by_user_id', 'client_entry_id'], unique=True,
                    postgresql_where=sa.text('client_entry_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_patient_vitals_client_entry', table_name='patient_vitals')
    for column in ('corrects_vital_id', 'created_at', 'client_created_at', 'client_entry_id'):
        op.drop_column('patient_vitals', column)
    for table in ('booking_notes', 'care_plan_observations', 'visit_documentation'):
        op.drop_index(f'uq_{table}_client_entry', table_name=table)
        for column in ('addendum_to_id', 'client_created_at', 'client_entry_id'):
            op.drop_column(table, column)
