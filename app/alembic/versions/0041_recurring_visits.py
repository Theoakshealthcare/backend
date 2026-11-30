"""Recurring visits: ``bookings.recurrence`` and the ``booking_visit_days`` table.

Revision ID: 0041_recurring_visits
Revises: 0038_care_package_catalogue
Create Date: 2026-11-30

Slice 4a-pre of the care-packages build (design: ``docs/plans/2026-11-30-recurring-visits.md``). One nullable column on ``bookings``
(NULL for every existing and every ordinary booking, so nothing changes for them) and one new table with one row per visit day of a
recurring booking.

Numbering: 0041 is reserved for this slice. 0036 to 0038 have merged, so the current single head of develop is 0038 and
``down_revision`` points there; 0039 and 0040 are still open and the lead re-points the chain as each merges. No test names this revision as THE head.

Downgrade drops the table (every day row is lost) and the column (every recurrence recipe is lost); an ordinary booking is untouched.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0041_recurring_visits'
down_revision: Union[str, None] = '0038_care_package_catalogue'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ('scheduled', 'in_progress', 'completed', 'missed', 'cancelled')


def upgrade() -> None:
    op.add_column('bookings', sa.Column('recurrence', sa.JSON(), nullable=True))
    op.create_table(
        'booking_visit_days',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('booking_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('bookings.id', ondelete='CASCADE'), nullable=False),
        sa.Column('day_index', sa.Integer(), nullable=False),
        sa.Column('day_date', sa.Date(), nullable=False),
        sa.Column('starts_at', sa.DateTime(), nullable=False),
        sa.Column('ends_at', sa.DateTime(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default=sa.text("'scheduled'")),
        sa.Column('caregiver_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('caregivers.id'), nullable=True),
        sa.Column('visit_code_enc', sa.String(), nullable=True),
        sa.Column('on_my_way_at', sa.DateTime(), nullable=True),
        sa.Column('on_my_way_distance_m', sa.Integer(), nullable=True),
        sa.Column('arrived_at', sa.DateTime(), nullable=True),
        sa.Column('actual_start_time', sa.DateTime(), nullable=True),
        sa.Column('actual_end_time', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('booking_id', 'day_index', name='uq_booking_visit_days_booking_index'),
        sa.CheckConstraint("status IN (" + ", ".join(f"'{s}'" for s in STATUSES) + ")", name='ck_booking_visit_days_status'),
        sa.CheckConstraint('day_index >= 1', name='ck_booking_visit_days_index'),
        sa.CheckConstraint('ends_at > starts_at', name='ck_booking_visit_days_window'),
    )
    op.create_index('ix_booking_visit_days_booking_status', 'booking_visit_days', ['booking_id', 'status'])
    op.create_index('ix_booking_visit_days_open_end', 'booking_visit_days', ['ends_at'])


def downgrade() -> None:
    op.drop_index('ix_booking_visit_days_open_end', table_name='booking_visit_days')
    op.drop_index('ix_booking_visit_days_booking_status', table_name='booking_visit_days')
    op.drop_table('booking_visit_days')
    op.drop_column('bookings', 'recurrence')
