"""0042_vital_superseded_once: a reading is superseded at most once.

The correction check in ``POST /vitals/`` reads "has this reading been corrected?" and then inserts, so two requests at the same
moment could both pass it. A unique partial index on ``corrects_vital_id`` closes the race in the database; the endpoint maps the
loser's ``IntegrityError`` to the same ``422 correction_target_invalid`` the check gives. Before the index, any reading that was
corrected more than once (possible: the old check was read-then-insert) is deduplicated: the earliest correction per reading keeps
its pointer, the later ones have it set to NULL so they become independent readings. No row is deleted. ``down_revision`` is 0041 (recurring
visits), the single head when this was written; no test names this revision as THE head.

Revision ID: 0042_vital_superseded_once
Revises: 0041_recurring_visits
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = '0042_vital_superseded_once'
down_revision: Union[str, None] = '0041_recurring_visits'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("""
        UPDATE patient_vitals v SET corrects_vital_id = NULL
        FROM (SELECT id, row_number() OVER (PARTITION BY corrects_vital_id ORDER BY created_at, id) AS rn
              FROM patient_vitals WHERE corrects_vital_id IS NOT NULL) d
        WHERE v.id = d.id AND d.rn > 1
    """)
    op.create_index('uq_patient_vitals_corrects', 'patient_vitals', ['corrects_vital_id'], unique=True,
                    postgresql_where=sa.text('corrects_vital_id IS NOT NULL'))


def downgrade() -> None:
    op.drop_index('uq_patient_vitals_corrects', table_name='patient_vitals')
