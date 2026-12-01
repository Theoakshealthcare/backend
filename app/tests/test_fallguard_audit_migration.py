"""0047_fallguard_audit_log: the append-only fg_audit_log table and a clean downgrade."""

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0047_fallguard_audit_log", "0045_fallguard_alerts_drafts"


def test_the_revision_has_a_parent_and_the_history_has_one_head():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert scripts.get_revision(THIS).down_revision and len(scripts.get_heads()) == 1


def test_upgrade_adds_the_table_and_downgrade_removes_it(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    assert "fg_audit_log" not in inspect(scratch).get_table_names()
    _run(scratch, command.upgrade, THIS)
    assert {"id", "actor_id", "actor_role", "action", "object_type", "object_id", "subject_id", "occurred_at"} == {
        c["name"] for c in inspect(scratch).get_columns("fg_audit_log")}
    _run(scratch, command.downgrade, PREVIOUS)
    assert "fg_audit_log" not in inspect(scratch).get_table_names()
    _run(scratch, command.upgrade, THIS)


def test_rows_are_append_only(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        conn.execute(text("INSERT INTO fg_audit_log (action, object_type, object_id, occurred_at) VALUES ('A', 'assessment', 'x', now())"))
    with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
        conn.execute(text("UPDATE fg_audit_log SET action = 'B'"))
    with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
        conn.execute(text("DELETE FROM fg_audit_log"))
