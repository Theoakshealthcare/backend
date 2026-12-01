"""Care package visits: ``care_package_visits`` and ``bookings.package_visit_id``.

Revision ID: 0048_care_package_visits
Revises: 0045_fallguard_alerts_drafts
Create Date: 2026-12-01

Slice 5 of the care-packages build (design: ``docs/plans/2026-11-30-care-packages.md`` 3.4, 4, 7 step 8). A visit is one specialist or
add-on visit an order owes in one month (doctor, physiotherapist, nutritionist, nurse). It starts with no date; when an admin sets one a
child booking of the visit's service type is created and dispatched, and the child points back with the new nullable
``bookings.package_visit_id``. The visit's ``status`` and ``caregiver_id`` are copied from its current child by the application.

The two tables refer to each other (visit -> booking, booking -> visit), so the visit table is created first and the booking column and
its foreign key after it. ``bookings.package_visit_id`` is indexed but NOT unique: an admin can cancel a visit's child and date the visit
again, which makes a second child (the cancelled one keeps its link so the refund and fee guards still cover it); the visit's own
``booking_id`` (unique) is the one current child.

Chain: ``down_revision`` points at the head of develop when this was written. If another migration merges first, re-point it so
``alembic heads`` stays single. No test names this revision as THE head.

Downgrade drops the table and the column. Any child booking stays as an ordinary paid booking with no link to its order: cancel the
children from the admin first, or accept that they lose their link.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0048_care_package_visits'
down_revision: Union[str, None] = '0045_fallguard_alerts_drafts'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

STATUSES = ('pending_schedule', 'dispatching', 'scheduled', 'done', 'skipped', 'lapsed', 'unfilled')


def upgrade() -> None:
    op.create_table(
        'care_package_visits',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('order_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_package_orders.id'), nullable=False),
        sa.Column('month_index', sa.Integer(), nullable=False),
        sa.Column('kind', sa.String(), nullable=False),
        sa.Column('source', sa.String(), nullable=False),
        sa.Column('ordinal', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default='pending_schedule'),
        sa.Column('scheduled_for', sa.DateTime(), nullable=True),
        sa.Column('duration_minutes', sa.Integer(), nullable=False, server_default='60'),
        sa.Column('booking_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('bookings.id', name='fk_care_package_visits_booking'), nullable=True),
        sa.Column('caregiver_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('caregivers.id'), nullable=True),
        sa.Column('provider_pay_kobo', sa.BigInteger(), nullable=False),
        sa.Column('filled_at', sa.DateTime(), nullable=True),
        sa.Column('skipped_reason', sa.Text(), nullable=True),
        sa.Column('recorded_by_admin_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('admin_users.id', ondelete='SET NULL'), nullable=True),
        sa.Column('lapsed_at', sa.DateTime(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('order_id', 'month_index', 'kind', 'source', 'ordinal', name='uq_care_package_visits_unit'),
        sa.UniqueConstraint('booking_id', name='uq_care_package_visits_booking'),
        sa.CheckConstraint('month_index >= 1 AND ordinal >= 1', name='ck_care_package_visits_index'),
        sa.CheckConstraint("kind IN ('nutritionist','physiotherapist','doctor','nurse')", name='ck_care_package_visits_kind'),
        sa.CheckConstraint("source IN ('plan','addon')", name='ck_care_package_visits_source'),
        sa.CheckConstraint("status IN (" + ",".join(f"'{s}'" for s in STATUSES) + ")", name='ck_care_package_visits_status'),
        sa.CheckConstraint('provider_pay_kobo >= 0 AND duration_minutes > 0', name='ck_care_package_visits_amounts'),
        sa.CheckConstraint("(booking_id IS NULL) = (scheduled_for IS NULL) OR status IN ('skipped','lapsed','done')",
                           name='ck_care_package_visits_dated'),
    )
    op.create_index('ix_care_package_visits_status', 'care_package_visits', ['status'])
    op.create_index('ix_care_package_visits_order', 'care_package_visits', ['order_id', 'month_index'])

    op.add_column('bookings', sa.Column('package_visit_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key('fk_bookings_package_visit', 'bookings', 'care_package_visits', ['package_visit_id'], ['id'])
    op.create_index('ix_bookings_package_visit_id', 'bookings', ['package_visit_id'])


def downgrade() -> None:
    op.drop_index('ix_bookings_package_visit_id', table_name='bookings')
    op.drop_constraint('fk_bookings_package_visit', 'bookings', type_='foreignkey')
    op.drop_column('bookings', 'package_visit_id')
    op.drop_index('ix_care_package_visits_order', table_name='care_package_visits')
    op.drop_index('ix_care_package_visits_status', table_name='care_package_visits')
    op.drop_table('care_package_visits')
