"""The Read-only Analyst can read the console (ADM-11).

Revision ID: 0053_analyst_read_permissions
Revises: 0051_care_package_cancel
Create Date: 2026-12-02

Owner decision of 2026-12-02 (verification pass ADM-11): the role held only ``dashboard.read`` and there is no dashboard, so an
analyst signed in to an empty console. It now gets the reads an analyst needs to look at the business: ``caregivers.read``,
``bookings.read``, ``payments.read`` and ``people.read``. No write, and deliberately none of the sensitive reads: no ``people.pii``
(names and phones stay shortened), no ``clinical.read`` / ``careplans.read`` (health text), no ``documents.read`` (licences and IDs),
no ``whatsapp.read`` (message content), no ``audit.read`` and no ``exports.pii``.

Data only: rows in ``admin_role_permissions``. Idempotent both ways. Downgrade removes only these rows from this role.
Chain: if ``0052_care_package_unfilled_slot`` lands on develop first, re-point ``down_revision`` to it so ``alembic heads`` stays single.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0053_analyst_read_permissions'
down_revision: Union[str, None] = '0051_care_package_cancel'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLE = "read_only_analyst"
PERMISSIONS = ("caregivers.read", "bookings.read", "payments.read", "people.read")


def upgrade() -> None:
    for permission in PERMISSIONS:
        op.execute(sa.text(
            "INSERT INTO admin_role_permissions (role_id, permission) "
            "SELECT id, :permission FROM admin_roles WHERE key = :role ON CONFLICT DO NOTHING"
        ).bindparams(permission=permission, role=ROLE))


def downgrade() -> None:
    for permission in PERMISSIONS:
        op.execute(sa.text(
            "DELETE FROM admin_role_permissions WHERE permission = :permission "
            "AND role_id IN (SELECT id FROM admin_roles WHERE key = :role)"
        ).bindparams(permission=permission, role=ROLE))
