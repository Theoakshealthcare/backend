"""0050_fallguard_override: the fg_override table (append-only apart from the note), its CHECKs, the trained flag, and a clean downgrade."""

import uuid

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0050_fallguard_override", "0047_fallguard_audit_log"


def test_the_revision_has_a_parent_and_the_history_has_one_head():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    assert scripts.get_revision(THIS).down_revision and len(scripts.get_heads()) == 1


def test_upgrade_adds_the_table_and_the_flag_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    assert "fg_override" not in inspect(scratch).get_table_names()
    assert "fallguard_trained" not in {c["name"] for c in inspect(scratch).get_columns("caregivers")}
    _run(scratch, command.upgrade, THIS)
    assert {"id", "seq", "assessment_id", "patient_id", "clinician_id", "clinician_role", "original_tier", "previous_tier", "gate_tier",
            "new_tier", "reason_code", "note_encrypted", "lowered_below_gate", "created_at", "idempotency_key"} == {
        c["name"] for c in inspect(scratch).get_columns("fg_override")}
    columns = {c["name"]: c for c in inspect(scratch).get_columns("caregivers")}
    assert {"fallguard_trained", "fallguard_trained_at", "fallguard_trained_by"} <= set(columns)
    assert columns["fallguard_trained"]["nullable"] is False
    _run(scratch, command.downgrade, PREVIOUS)
    assert "fg_override" not in inspect(scratch).get_table_names()
    assert "fallguard_trained" not in {c["name"] for c in inspect(scratch).get_columns("caregivers")}
    _run(scratch, command.upgrade, THIS)


def _seed(conn, **over):
    """One user, patient and assessment, then one override (columns overridable)."""
    user, patient, assessment = (uuid.uuid4() for _ in range(3))
    conn.execute(text("INSERT INTO users (id, email, hashed_password, user_type, is_active, full_name, created_at, updated_at) "
                      "VALUES (:u, :e, 'x', 'caregiver', true, 'C', now(), now())"), {"u": user, "e": f"{user}@example.com"})
    conn.execute(text("INSERT INTO patients (id, user_id, full_name, email, created_at) VALUES (:p, :u, 'P', :e, now())"),
                 {"p": patient, "u": user, "e": f"{patient}@example.com"})
    conn.execute(text("INSERT INTO fallguard_assessments (id, patient_id, created_at) VALUES (:a, :p, now())"), {"a": assessment, "p": patient})
    values = dict(id=uuid.uuid4(), assessment_id=assessment, patient_id=patient, clinician_id=user, clinician_role="nurse",
                  original_tier="LOW", previous_tier="LOW", gate_tier="LOW", new_tier="HIGH", reason_code="OTHER",
                  note_encrypted="sealed", lowered_below_gate=False)
    values.update(over)
    conn.execute(text(f"INSERT INTO fg_override ({', '.join(values)}, created_at) VALUES ({', '.join(':' + k for k in values)}, now())"),
                 values)


def test_rows_are_append_only_except_the_note(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        _seed(conn)
    for sql in ("UPDATE fg_override SET new_tier = 'LOW'", "UPDATE fg_override SET reason_code = 'OTHER', new_tier = 'INTERMEDIATE'",
                "UPDATE fg_override SET clinician_role = 'doctor'", "UPDATE fg_override SET created_at = now() - interval '1 day'",
                "DELETE FROM fg_override"):
        with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
            conn.execute(text(sql))
    with scratch.begin() as conn:  # the note may be re-sealed (key rotation) or cleared (erasure)
        conn.execute(text("UPDATE fg_override SET note_encrypted = 'resealed'"))
        conn.execute(text("UPDATE fg_override SET note_encrypted = NULL"))
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT new_tier, note_encrypted FROM fg_override")).one() == ("HIGH", None)


@pytest.mark.parametrize("bad", [dict(new_tier="SEVERE"), dict(reason_code="BECAUSE"), dict(lowered_below_gate=True)])
def test_the_checks_refuse_bad_values_at_insert(scratch, bad):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with pytest.raises(IntegrityError), scratch.begin() as conn:
        _seed(conn, **bad)
