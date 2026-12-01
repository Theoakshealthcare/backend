"""Care package renewal: ``care_package_orders.renews_order_id`` and ``renewal_notified_at``.

Revision ID: 0050_care_package_renewal
Revises: 0048_care_package_visits
Create Date: 2026-12-01

Slice 7 of the care-packages build (design: ``docs/plans/2026-11-30-care-packages.md`` 6 "Renewal", 7, 11). A renewal is an ordinary new
order whose ``renews_order_id`` points at the order it continues. Two columns and two keys:

* ``renews_order_id`` (self foreign key, nullable): the order this one renews.
* ``renewal_notified_at``: when the patient was told about an automatically created renewal (push, in-app notice, e-mail). It is claimed
  under the order's row lock before sending, so a cron that runs twice, or two workers, tell the patient once.
* ``ck_care_package_orders_not_self_renewal``: an order cannot renew itself.
* ``uq_care_package_orders_one_live_renewal``: ONE live renewal per order (partial unique index over pending_payment, active and
  completed). An expired or cancelled renewal frees the slot, so a patient who let the first one lapse can renew again.

Chain: ``down_revision`` points at the head of develop when this was written (``0048``). The FallGuard override migration ``0049`` is
on its own branch; whichever merges second is re-pointed so ``alembic heads`` stays single. No test names this revision as THE head.

Downgrade drops the index, the check and the two columns; the renewal orders stay, as ordinary orders with no link to what they renewed.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0050_care_package_renewal'
down_revision: Union[str, None] = '0048_care_package_visits'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('care_package_orders', sa.Column('renews_order_id', postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key('fk_care_package_orders_renews', 'care_package_orders', 'care_package_orders', ['renews_order_id'], ['id'])
    op.add_column('care_package_orders', sa.Column('renewal_notified_at', sa.DateTime(), nullable=True))
    op.create_check_constraint('ck_care_package_orders_not_self_renewal', 'care_package_orders',
                               'renews_order_id IS NULL OR renews_order_id <> id')
    op.create_index('uq_care_package_orders_one_live_renewal', 'care_package_orders', ['renews_order_id'], unique=True,
                    postgresql_where=sa.text("renews_order_id IS NOT NULL AND status IN ('pending_payment','active','completed')"))


def downgrade() -> None:
    op.drop_index('uq_care_package_orders_one_live_renewal', table_name='care_package_orders')
    op.drop_constraint('ck_care_package_orders_not_self_renewal', 'care_package_orders', type_='check')
    op.drop_column('care_package_orders', 'renewal_notified_at')
    op.drop_constraint('fk_care_package_orders_renews', 'care_package_orders', type_='foreignkey')
    op.drop_column('care_package_orders', 'renews_order_id')
