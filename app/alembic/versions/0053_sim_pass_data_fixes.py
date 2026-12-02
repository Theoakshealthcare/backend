"""Data fixes from the 2026-12-02 verification passes: the Read-only Analyst can read the console (ADM-11), and the "URTIs"
condition is spelled out (SP-18).

Revision ID: 0053_sim_pass_data_fixes
Revises: 0051_care_package_cancel
Create Date: 2026-12-02

Owner decision of 2026-12-02 (verification pass ADM-11): the role held only ``dashboard.read`` and there is no dashboard, so an
analyst signed in to an empty console. It now gets ``bookings.read`` (bookings, the unmatched queue, care package orders, staffing,
catalogue, pay weights, prices and the booking policy, all of which shorten names and phones without ``people.pii`` and withhold
clinical text without ``clinical.read``) and ``people.read``. No write.

Held back on purpose, although the owner's note named ``payments.read``: the payout, earnings and bank-review reads
(``payments.read``) and the caregiver applications (``caregivers.read``) show full names, account-holder names and contact details
to every holder, with no ``people.pii`` masking, so granting them would show an analyst personal data. They follow once those
endpoints mask by ``people.pii`` (follow-up in the SOP). Also none of: ``people.pii``, ``clinical.read`` / ``careplans.read``,
``documents.read``, ``whatsapp.read``, ``audit.read``, ``exports.pii``.

SP-18: the condition chip read "URTIs"; its label becomes "Upper respiratory tract infections" (the code ``urtis`` is unchanged, so
stored orders and the matching rules are untouched).

Data only: rows in ``admin_role_permissions`` and one label in ``care_package_conditions``. Idempotent both ways. Downgrade removes
only these rows from this role and puts the old label back.
Chain: if ``0052_care_package_unfilled_slot`` lands on develop first, re-point ``down_revision`` to it so ``alembic heads`` stays single.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = '0053_sim_pass_data_fixes'
down_revision: Union[str, None] = '0051_care_package_cancel'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ROLE = "read_only_analyst"
PERMISSIONS = ("bookings.read", "people.read")
URTIS_OLD, URTIS_NEW = "URTIs", "Upper respiratory tract infections"


def _label(label: str) -> None:
    op.execute(sa.text("UPDATE care_package_conditions SET label = :label WHERE code = 'urtis'").bindparams(label=label))


def upgrade() -> None:
    for permission in PERMISSIONS:
        op.execute(sa.text(
            "INSERT INTO admin_role_permissions (role_id, permission) "
            "SELECT id, :permission FROM admin_roles WHERE key = :role ON CONFLICT DO NOTHING"
        ).bindparams(permission=permission, role=ROLE))
    _label(URTIS_NEW)


def downgrade() -> None:
    _label(URTIS_OLD)
    for permission in PERMISSIONS:
        op.execute(sa.text(
            "DELETE FROM admin_role_permissions WHERE permission = :permission "
            "AND role_id IN (SELECT id FROM admin_roles WHERE key = :role)"
        ).bindparams(permission=permission, role=ROLE))
