"""Care package slot nobody fills: the term is extended by the unstaffed days, and a position can be cancelled for a refund.

Revision ID: 0052_care_package_unfilled_slot
Revises: 0051_care_package_cancel
Create Date: 2026-12-02

Design: ``docs/plans/2026-11-30-care-packages.md`` section 11 "A slot is never filled" and section 14 question 6 (owner accepted the
default). SOP: ``docs/sop/2026-12-02-care-package-unfilled-slot.md``.

``care_package_slots`` gains:

* ``first_filled_at``: the first moment a caregiver ever held the slot (``filled_at`` is overwritten on every refill). Backfilled from
  ``filled_at``. NULL means nobody ever took it.
* ``unstaffed_days``: on a month-1 slot, the whole Lagos days its first visit day went by with nobody (a stored maximum, so a re-run
  never double counts).
* ``unstaffed_alerted_at``, ``refund_option_notified_at``: the once-only claims of the admin alert (grace days) and the patient's
  refund option notice (14 days).
* ``makeup_days``, ``makeup_pay_kobo``: on a last-month slot, the calendar days added to its child as make-up care and the pay added
  to that child for them.
* ``position_cancelled_at``: on a month-1 slot, the patient cancelled this provider position (for the rest of the term) because nobody
  ever filled it.

``care_package_orders`` gains ``extension_days``: how many days ``ends_on`` was moved past the term as sold (``ends_on`` itself holds
the moved date, so every reader of the end date sees it).

Chain: ``down_revision`` is slice 8's ``0051``. If another migration merges first, re-point it so ``alembic heads`` stays single.
Downgrade drops the columns; ``ends_on`` is moved back by ``extension_days`` first so the term is as sold again.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0052_care_package_unfilled_slot'
down_revision: Union[str, None] = '0051_care_package_cancel'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('care_package_slots', sa.Column('first_filled_at', sa.DateTime(), nullable=True))
    op.add_column('care_package_slots', sa.Column('unstaffed_days', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('care_package_slots', sa.Column('unstaffed_alerted_at', sa.DateTime(), nullable=True))
    op.add_column('care_package_slots', sa.Column('refund_option_notified_at', sa.DateTime(), nullable=True))
    op.add_column('care_package_slots', sa.Column('makeup_days', sa.Integer(), nullable=False, server_default='0'))
    op.add_column('care_package_slots', sa.Column('makeup_pay_kobo', sa.BigInteger(), nullable=False, server_default='0'))
    op.add_column('care_package_slots', sa.Column('position_cancelled_at', sa.DateTime(), nullable=True))
    op.execute('UPDATE care_package_slots SET first_filled_at = filled_at WHERE filled_at IS NOT NULL')
    op.create_check_constraint('ck_care_package_slots_unstaffed', 'care_package_slots',
                               'unstaffed_days >= 0 AND makeup_days >= 0 AND makeup_pay_kobo >= 0')

    op.add_column('care_package_orders', sa.Column('extension_days', sa.Integer(), nullable=False, server_default='0'))
    op.create_check_constraint('ck_care_package_orders_extension', 'care_package_orders', 'extension_days >= 0')


def downgrade() -> None:
    op.execute('UPDATE care_package_orders SET ends_on = ends_on - extension_days WHERE extension_days > 0')
    op.drop_constraint('ck_care_package_orders_extension', 'care_package_orders', type_='check')
    op.drop_column('care_package_orders', 'extension_days')

    op.drop_constraint('ck_care_package_slots_unstaffed', 'care_package_slots', type_='check')
    for column in ('position_cancelled_at', 'makeup_pay_kobo', 'makeup_days', 'refund_option_notified_at', 'unstaffed_alerted_at',
                   'unstaffed_days', 'first_filled_at'):
        op.drop_column('care_package_slots', column)
