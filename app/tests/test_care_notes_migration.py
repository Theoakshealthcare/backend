"""0039_care_notes_append_only: the idempotency / device-time / addendum columns and the vitals ``created_at``, both directions.

Runs on a scratch database, like the other migration round trips. Names its own predecessor, never "the head": later
migrations may sit on top of it.
"""

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0039_care_notes_append_only", "0038_care_package_catalogue"
NEW = {"visit_documentation": {"client_entry_id", "client_created_at", "addendum_to_id"},
       "care_plan_observations": {"client_entry_id", "client_created_at", "addendum_to_id"},
       "patient_vitals": {"client_entry_id", "client_created_at", "created_at", "corrects_vital_id"}}


def _columns(eng, table):
    return {c["name"] for c in inspect(eng).get_columns(table)}


def test_0039_follows_its_predecessor_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == PREVIOUS
    assert len(script.get_heads()) == 1


def test_upgrade_adds_the_columns_and_the_unique_keys_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    for table, columns in NEW.items():
        assert not columns & _columns(scratch, table)

    _run(scratch, command.upgrade, THIS)
    for table, columns in NEW.items():
        assert columns <= _columns(scratch, table)
    for table in ("visit_documentation", "care_plan_observations", "patient_vitals"):
        index = {i["name"]: i for i in inspect(scratch).get_indexes(table)}[f"uq_{table}_client_entry"]
        assert index["unique"] is True and "client_entry_id" in index["column_names"]
    with scratch.connect() as conn:
        assert conn.execute(text("SELECT is_nullable FROM information_schema.columns "
                                 "WHERE table_name = 'patient_vitals' AND column_name = 'created_at'")).scalar_one() == "NO"

    _run(scratch, command.downgrade, PREVIOUS)
    for table, columns in NEW.items():
        assert not columns & _columns(scratch, table)
