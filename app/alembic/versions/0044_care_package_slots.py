"""Care package slots: ``care_package_slots`` and ``bookings.package_slot_id``.

Revision ID: 0044_care_package_slots
Revises: 0043_care_package_orders
Create Date: 2026-12-01

Slice 4a of the care-packages build (design: ``docs/plans/2026-11-30-care-packages.md`` 3.3, 4, 7). A slot is one provider position
in one month of a paid order ("carer 1 of 2, month 1"); it is matched by ONE child booking (an ordinary ``bookings`` row with a
recurrence), and the child points back with the new nullable ``bookings.package_slot_id``. The slot's ``status`` and ``caregiver_id``
are copied from the child by the application. Two keys keep one provider off two slots of the same order in the same month:
the partial unique index ``(order_id, month_index, caregiver_id)`` over FILLED slots only (a `done` slot may keep the caregiver of a
series that closed after a drop-out, who can hold another slot by then).

The two tables refer to each other (slot -> booking, booking -> slot), so the slot table is created first and the booking column and
its foreign key after it.

Downgrade drops the table and the column. Any child booking stays as an ordinary booking with its recurrence (it is paid and may be
staffed): cancel the children from the admin first, or accept that they lose their link to the order.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0044_care_package_slots'
down_revision: Union[str, None] = '0043_care_package_orders'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ('open', 'filled', 'done', 'unfilled', 'replacing', 'void')


def upgrade() -> None:
    op.create_table(
        'care_package_slots',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('order_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_package_orders.id'), nullable=False),
        sa.Column('month_index', sa.Integer(), nullable=False),
        sa.Column('provider_kind', sa.String(), nullable=False),
        sa.Column('ordinal', sa.Integer(), nullable=False),
        sa.Column('booking_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('bookings.id', name='fk_care_package_slots_booking'), nullable=True),
        sa.Column('caregiver_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('caregivers.id'), nullable=True),
        sa.Column('provider_pay_kobo', sa.BigInteger(), nullable=False),
        sa.Column('visit_minutes', sa.Integer(), nullable=False),
        sa.Column('visit_days', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default='open'),
        sa.Column('filled_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('order_id', 'month_index', 'provider_kind', 'ordinal', name='uq_care_package_slots_unit'),
        sa.UniqueConstraint('booking_id', name='uq_care_package_slots_booking'),
        sa.CheckConstraint('month_index >= 1 AND ordinal >= 1', name='ck_care_package_slots_index'),
        sa.CheckConstraint("provider_kind IN ('carer','nurse')", name='ck_care_package_slots_kind'),
        sa.CheckConstraint("status IN (" + ",".join(f"'{s}'" for s in STATUSES) + ")", name='ck_care_package_slots_status'),
        sa.CheckConstraint('provider_pay_kobo >= 0 AND visit_minutes > 0 AND visit_days > 0', name='ck_care_package_slots_amounts'),
    )
    op.create_index('uq_care_package_slots_month_caregiver', 'care_package_slots', ['order_id', 'month_index', 'caregiver_id'],
                    unique=True, postgresql_where=sa.text("caregiver_id IS NOT NULL AND status = 'filled'"))
    op.create_index('ix_care_package_slots_status', 'care_package_slots', ['status'])

    op.add_column('bookings', sa.Column('package_slot_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key('fk_bookings_package_slot', 'bookings', 'care_package_slots', ['package_slot_id'], ['id'])
    op.create_index('uq_bookings_package_slot_id', 'bookings', ['package_slot_id'], unique=True)


def downgrade() -> None:
    op.drop_index('uq_bookings_package_slot_id', table_name='bookings')
    op.drop_constraint('fk_bookings_package_slot', 'bookings', type_='foreignkey')
    op.drop_column('bookings', 'package_slot_id')
    op.drop_index('ix_care_package_slots_status', table_name='care_package_slots')
    op.drop_index('uq_care_package_slots_month_caregiver', table_name='care_package_slots')
    op.drop_table('care_package_slots')
