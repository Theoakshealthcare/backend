"""0042_vital_superseded_once: the unique partial index on ``patient_vitals.corrects_vital_id``, both directions."""

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0042_vital_superseded_once", "0041_recurring_visits"


def _index(eng):
    return {i["name"]: i for i in inspect(eng).get_indexes("patient_vitals")}.get("uq_patient_vitals_corrects")


def test_0042_follows_0041_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == PREVIOUS
    assert len(script.get_heads()) == 1


def test_upgrade_adds_the_unique_index_and_downgrade_removes_it(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    assert _index(scratch) is None
    _run(scratch, command.upgrade, THIS)
    index = _index(scratch)
    assert index["unique"] is True and index["column_names"] == ["corrects_vital_id"]
    _run(scratch, command.downgrade, PREVIOUS)
    assert _index(scratch) is None
