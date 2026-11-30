"""Care package orders: ``care_package_orders`` and ``care_package_pay_weights`` (seeded 1.0 each).

Revision ID: 0043_care_package_orders
Revises: 0042_vital_superseded_once
Create Date: 2026-11-30

Slice 3 of the care-packages build (design: ``docs/plans/2026-11-30-care-packages.md`` sections 3.2, 4, 6, 8). Two new tables and
nothing on an existing one. An order is a snapshot of one sale (plan, price, add-ons, selection, address, the provider pay shares)
plus its Paystack payment; there are no slots, visits or child bookings yet. The pay weights are the owner's per-kind weights for
splitting a package month's pool (default 1.0, an equal split); an order copies the weights it was priced with.

``down_revision`` points at the single head of develop when this was written; the lead re-points it if another migration merges
first. No test names this revision as THE head.

Downgrade drops both tables: every order (and so every record of what a patient paid for a package) is lost. Nothing refers to them.
"""
from datetime import datetime
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision: str = '0043_care_package_orders'
down_revision: Union[str, None] = '0042_vital_superseded_once'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

WEIGHT_KINDS = ('carer', 'nurse', 'nutritionist', 'physiotherapist', 'doctor')


def upgrade() -> None:
    op.create_table(
        'care_package_pay_weights',
        sa.Column('kind', sa.String(), primary_key=True),
        sa.Column('weight', sa.Numeric(8, 3), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.Column('updated_by', postgresql.UUID(as_uuid=True), sa.ForeignKey('admin_users.id', ondelete='SET NULL'), nullable=True),
        sa.CheckConstraint("kind IN ('carer','nurse','nutritionist','physiotherapist','doctor')", name='ck_care_package_pay_weights_kind'),
        sa.CheckConstraint('weight > 0', name='ck_care_package_pay_weights_weight'),
    )
    weights = sa.table('care_package_pay_weights', sa.column('kind', sa.String), sa.column('weight', sa.Numeric),
                       sa.column('created_at', sa.DateTime), sa.column('updated_at', sa.DateTime))
    now = datetime.utcnow()
    op.bulk_insert(weights, [{'kind': k, 'weight': 1, 'created_at': now, 'updated_at': now} for k in WEIGHT_KINDS])

    op.create_table(
        'care_package_orders',
        sa.Column('id', postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column('order_code', sa.String(), nullable=False),
        sa.Column('patient_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('patients.id'), nullable=False),
        sa.Column('plan_id', postgresql.UUID(as_uuid=True), sa.ForeignKey('care_package_plans.id', ondelete='RESTRICT'), nullable=False),
        sa.Column('family', sa.String(), nullable=False),
        sa.Column('tier', sa.String(), nullable=False),
        sa.Column('plan_snapshot', postgresql.JSONB(), nullable=False),
        sa.Column('term_months', sa.Integer(), nullable=False),
        sa.Column('starts_on', sa.Date(), nullable=False),
        sa.Column('ends_on', sa.Date(), nullable=False),
        sa.Column('monthly_package_kobo', sa.BigInteger(), nullable=False),
        sa.Column('addons', postgresql.JSONB(), nullable=False),
        sa.Column('monthly_addons_kobo', sa.BigInteger(), nullable=False),
        sa.Column('subtotal_kobo', sa.BigInteger(), nullable=False),
        sa.Column('discount_kobo', sa.BigInteger(), nullable=False),
        sa.Column('total_kobo', sa.BigInteger(), nullable=False),
        sa.Column('task_codes', postgresql.JSONB(), nullable=False),
        sa.Column('condition_codes_encrypted', sa.Text(), nullable=True),
        sa.Column('specialist_choices', postgresql.JSONB(), nullable=False),
        sa.Column('patient_address', sa.Text(), nullable=True),
        sa.Column('patient_latitude', sa.Float(), nullable=True),
        sa.Column('patient_longitude', sa.Float(), nullable=True),
        sa.Column('patient_city', sa.String(), nullable=False),
        sa.Column('patient_state', sa.String(), nullable=False),
        sa.Column('booking_for', sa.String(), nullable=False),
        sa.Column('status', sa.String(), nullable=False, server_default='pending_payment'),
        sa.Column('payment_status', sa.String(), nullable=False, server_default='pending'),
        sa.Column('paystack_reference', sa.String(), nullable=False),
        sa.Column('paystack_authorization_url', sa.Text(), nullable=True),
        sa.Column('paystack_access_code', sa.String(), nullable=True),
        sa.Column('payment_expires_at', sa.DateTime(), nullable=False),
        sa.Column('paid_at', sa.DateTime(), nullable=True),
        sa.Column('paid_kobo', sa.BigInteger(), nullable=True),
        sa.Column('paystack_fee_kobo', sa.BigInteger(), nullable=True),
        sa.Column('payment_failure_reason', sa.Text(), nullable=True),
        sa.Column('refund_required', sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column('refund_required_reason', sa.Text(), nullable=True),
        sa.Column('idempotency_key', sa.String(), nullable=False),
        sa.Column('request_hash', sa.String(), nullable=False),
        sa.Column('pay_terms', postgresql.JSONB(), nullable=False),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.Column('updated_at', sa.DateTime(), nullable=False),
        sa.UniqueConstraint('order_code', name='uq_care_package_orders_code'),
        sa.UniqueConstraint('paystack_reference', name='uq_care_package_orders_reference'),
        sa.UniqueConstraint('patient_id', 'idempotency_key', name='uq_care_package_orders_patient_key'),
        sa.CheckConstraint('term_months BETWEEN 1 AND 12', name='ck_care_package_orders_term'),
        sa.CheckConstraint('ends_on >= starts_on', name='ck_care_package_orders_dates'),
        sa.CheckConstraint('monthly_package_kobo > 0 AND monthly_addons_kobo >= 0 AND subtotal_kobo > 0 AND discount_kobo >= 0',
                           name='ck_care_package_orders_amounts'),
        sa.CheckConstraint('total_kobo = subtotal_kobo - discount_kobo', name='ck_care_package_orders_total'),
        sa.CheckConstraint('discount_kobo <= subtotal_kobo', name='ck_care_package_orders_discount'),
        sa.CheckConstraint("family IN ('carer','nurse','combo') AND tier IN ('basic','gold','premium')", name='ck_care_package_orders_plan'),
        sa.CheckConstraint("status IN ('pending_payment','active','completed','cancelled','expired')", name='ck_care_package_orders_status'),
        sa.CheckConstraint("payment_status IN ('pending','paid','failed')", name='ck_care_package_orders_payment_status'),
        sa.CheckConstraint("(payment_status = 'paid') = (paid_at IS NOT NULL AND paid_kobo IS NOT NULL)", name='ck_care_package_orders_paid_fields'),
        sa.CheckConstraint("status NOT IN ('active','completed') OR payment_status = 'paid'", name='ck_care_package_orders_active_is_paid'),
        sa.CheckConstraint("jsonb_typeof(addons) = 'array' AND jsonb_typeof(task_codes) = 'array' "
                           "AND jsonb_typeof(specialist_choices) = 'array'", name='ck_care_package_orders_json'),
    )
    op.create_index('ix_care_package_orders_patient_created', 'care_package_orders', ['patient_id', 'created_at'])
    op.create_index('ix_care_package_orders_status_expiry', 'care_package_orders', ['status', 'payment_expires_at'])


def downgrade() -> None:
    op.drop_index('ix_care_package_orders_status_expiry', table_name='care_package_orders')
    op.drop_index('ix_care_package_orders_patient_created', table_name='care_package_orders')
    op.drop_table('care_package_orders')
    op.drop_table('care_package_pay_weights')
