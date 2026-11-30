"""0042_vital_superseded_once: the unique partial index on ``patient_vitals.corrects_vital_id``, both directions."""

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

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


def test_upgrade_deduplicates_existing_double_corrections_without_deleting_rows(scratch):  # noqa: F811
    """The old check was read-then-insert, so a real database may already hold two corrections of one reading."""
    _run(scratch, command.upgrade, PREVIOUS)
    original, early, late, other = ("00000000-0000-4000-8000-00000000000%d" % i for i in range(1, 5))
    with scratch.begin() as conn:
        conn.execute(text("SET session_replication_role = replica"))  # a scratch database: the rows need no patient or user
        insert = text("INSERT INTO patient_vitals (id, patient_id, recorded_by_user_id, source, vital_type, value, created_at, corrects_vital_id) "
                      "VALUES (:id, :p, :u, 'manual', 'heart_rate', 'x', :at, :c)")
        pid = "00000000-0000-4000-8000-0000000000aa"
        for row_id, at, corrects in ((original, "2026-11-30 10:00", None), (early, "2026-11-30 10:05", original),
                                     (late, "2026-11-30 10:06", original), (other, "2026-11-30 10:07", None)):
            conn.execute(insert, {"id": row_id, "p": pid, "u": pid, "at": at, "c": corrects})

    _run(scratch, command.upgrade, THIS)

    with scratch.connect() as conn:
        pointers = dict(conn.execute(text("SELECT id::text, corrects_vital_id::text FROM patient_vitals")).all())
    assert len(pointers) == 4  # nothing deleted
    assert pointers[early] == original  # the earliest correction keeps its pointer
    assert pointers[late] is None  # the later one became an independent reading
    assert _index(scratch)["unique"] is True

    _run(scratch, command.downgrade, PREVIOUS)
    assert _index(scratch) is None
