"""``pricing.read``: who reads the care package catalogue and the carer pay weights (ADM2-03).

Revision ID: 0054_pricing_read_permission
Revises: 0053_sim_pass_data_fixes
Create Date: 2026-12-03

Owner decision of 2026-12-03 (admin verification pass 2, ADM2-03): the package catalogue (``GET /admin/packages/catalogue``) and
the pay-weights preview were gated on ``bookings.read``, so Support, the Clinical Reviewer and the Read-only Analyst could read
what each provider kind is paid. They move to a new ``pricing.read``, held by the Super Admin, Operations and Finance (the roles
that held ``bookings.read`` and should keep these pages). Support keeps the read-only Prices page: the service catalogue and the
booking settings stay on ``bookings.read``. ``pricing.request`` is unchanged (ADM2-04: left as it is).

Data only: rows in ``admin_role_permissions``. Idempotent both ways; downgrade removes only these rows.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0054_pricing_read_permission'
down_revision: Union[str, None] = '0053_sim_pass_data_fixes'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

PERMISSION = "pricing.read"
ROLES = ("super_admin", "operations", "finance")


def upgrade() -> None:
    for role in ROLES:
        op.execute(sa.text(
            "INSERT INTO admin_role_permissions (role_id, permission) "
            "SELECT id, :permission FROM admin_roles WHERE key = :role ON CONFLICT DO NOTHING"
        ).bindparams(permission=PERMISSION, role=role))


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM admin_role_permissions WHERE permission = :permission").bindparams(permission=PERMISSION))
