"""Care package cancel and refund: the order's cancellation columns and refunds that belong to an ORDER.

Revision ID: 0051_care_package_cancel
Revises: 0050_care_package_renewal
Create Date: 2026-12-01

Slice 8 of the care-packages build (design: ``docs/plans/2026-11-30-care-packages.md`` 4, 11, 14 question 5). Two changes:

``care_package_orders`` gains the cancellation record: ``cancelled_at``, ``cancel_effective_on`` (the last day of the month that was
already running: months that started are used and are not refunded), ``cancel_reason``, ``cancelled_by`` (patient or admin),
``cancelled_by_admin_id``, ``cancel_months_used`` (how many months had started) and ``refund_kobo`` (what has actually been refunded:
the sum of the order's succeeded refunds, kept in step by the refund code).

``refunds`` can now belong to an order. ``booking_id`` becomes nullable and ``order_id`` is added; EXACTLY ONE of them is set
(``ck_refunds_one_subject``). ``subject_id`` is a generated column, ``COALESCE(booking_id, order_id)``: a booking id and an order id
are different uuids, so the whole refund state machine can find "the refunds of this payment" with one column for either. One open
refund per order, like one per booking (``uq_refunds_one_open_per_order``).

Chain: ``down_revision`` is slice 7's ``0050``. If another migration merges first, re-point it so ``alembic heads`` stays single.

Downgrade deletes refunds that belong to an order (and their attempts), because ``booking_id`` must be NOT NULL again: that erases the
record of package refunds. Once a real package refund exists, do not downgrade; write a forward migration.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0051_care_package_cancel'
down_revision: Union[str, None] = '0050_care_package_renewal'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

OPEN = "'pending_approval','approved','processing','needs_attention','needs_review','failed'"


def upgrade() -> None:
    op.add_column('care_package_orders', sa.Column('cancelled_at', sa.DateTime(), nullable=True))
    op.add_column('care_package_orders', sa.Column('cancel_effective_on', sa.Date(), nullable=True))
    op.add_column('care_package_orders', sa.Column('cancel_reason', sa.Text(), nullable=True))
    op.add_column('care_package_orders', sa.Column('cancelled_by', sa.String(), nullable=True))
    op.add_column('care_package_orders', sa.Column('cancelled_by_admin_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key('fk_care_package_orders_cancelled_by_admin', 'care_package_orders', 'admin_users',
                          ['cancelled_by_admin_id'], ['id'], ondelete='SET NULL')
    op.add_column('care_package_orders', sa.Column('cancel_months_used', sa.Integer(), nullable=True))
    op.add_column('care_package_orders', sa.Column('refund_kobo', sa.BigInteger(), nullable=False, server_default='0'))
    op.create_check_constraint('ck_care_package_orders_cancelled_by', 'care_package_orders',
                               "cancelled_by IS NULL OR cancelled_by IN ('patient','admin')")
    op.create_check_constraint('ck_care_package_orders_refund_kobo', 'care_package_orders',
                               'refund_kobo >= 0')
    op.create_check_constraint('ck_care_package_orders_months_used', 'care_package_orders',
                               'cancel_months_used IS NULL OR cancel_months_used BETWEEN 0 AND 12')

    op.alter_column('refunds', 'booking_id', existing_type=postgresql.UUID(as_uuid=True), nullable=True)
    op.add_column('refunds', sa.Column('order_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_package_orders.id'), nullable=True))
    op.add_column('refunds', sa.Column('subject_id', postgresql.UUID(as_uuid=True),
                                       sa.Computed('COALESCE(booking_id, order_id)', persisted=True), nullable=True))
    op.create_check_constraint('ck_refunds_one_subject', 'refunds', '(booking_id IS NULL) <> (order_id IS NULL)')
    op.create_index('uq_refunds_one_open_per_order', 'refunds', ['order_id'], unique=True,
                    postgresql_where=sa.text(f'order_id IS NOT NULL AND status IN ({OPEN})'))
    op.create_index('ix_refunds_order', 'refunds', ['order_id'])
    op.create_index('ix_refunds_subject', 'refunds', ['subject_id'])


def downgrade() -> None:
    op.execute('DELETE FROM refund_attempts WHERE refund_id IN (SELECT id FROM refunds WHERE order_id IS NOT NULL)')
    op.execute('DELETE FROM refunds WHERE order_id IS NOT NULL')
    op.drop_index('ix_refunds_subject', table_name='refunds')
    op.drop_index('ix_refunds_order', table_name='refunds')
    op.drop_index('uq_refunds_one_open_per_order', table_name='refunds')
    op.drop_constraint('ck_refunds_one_subject', 'refunds', type_='check')
    op.drop_column('refunds', 'subject_id')
    op.drop_column('refunds', 'order_id')
    op.alter_column('refunds', 'booking_id', existing_type=postgresql.UUID(as_uuid=True), nullable=False)

    op.drop_constraint('ck_care_package_orders_months_used', 'care_package_orders', type_='check')
    op.drop_constraint('ck_care_package_orders_refund_kobo', 'care_package_orders', type_='check')
    op.drop_constraint('ck_care_package_orders_cancelled_by', 'care_package_orders', type_='check')
    op.drop_column('care_package_orders', 'refund_kobo')
    op.drop_column('care_package_orders', 'cancel_months_used')
    op.drop_constraint('fk_care_package_orders_cancelled_by_admin', 'care_package_orders', type_='foreignkey')
    op.drop_column('care_package_orders', 'cancelled_by_admin_id')
    op.drop_column('care_package_orders', 'cancelled_by')
    op.drop_column('care_package_orders', 'cancel_reason')
    op.drop_column('care_package_orders', 'cancel_effective_on')
    op.drop_column('care_package_orders', 'cancelled_at')
