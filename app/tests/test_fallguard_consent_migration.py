"""0037_fallguard_consent: the append-only fg_consent table, its constraints, and a clean downgrade."""

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0037_fallguard_consent", "0036_medication_history"
USER, PATIENT = "00000000-0000-0000-0000-00000000c001", "00000000-0000-0000-0000-00000000c002"


def _patient(conn):
    conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) "
                      f"VALUES ('{USER}', 'Placeholder User', 'x', 'patient')"))
    conn.execute(text(f"INSERT INTO patients (id, user_id, full_name) VALUES ('{PATIENT}', '{USER}', 'P')"))


def _row(consent_type="SERVICE", role="CLIENT"):
    return text("INSERT INTO fg_consent (id, patient_id, consent_type, granted, text_version, given_by_role, recorded_at) "
                f"VALUES (gen_random_uuid(), '{PATIENT}', '{consent_type}', true, 'v', '{role}', now())")


def test_the_revision_follows_0036_and_the_history_has_one_head():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    # The chain is asserted, not the head: later migrations may sit on top, two heads would be a fork.
    assert scripts.get_revision(THIS).down_revision == PREVIOUS and len(scripts.get_heads()) == 1


def test_upgrade_creates_the_table_and_downgrade_removes_it(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    assert "fg_consent" not in inspect(scratch).get_table_names()
    _run(scratch, command.upgrade, THIS)
    cols = {c["name"]: c for c in inspect(scratch).get_columns("fg_consent")}
    assert {"id", "patient_id", "consent_type", "granted", "text_version", "given_by_role", "proxy_attested",
            "recorded_by_user_id", "retention_years", "recorded_at"} == set(cols)
    assert cols["proxy_attested"]["nullable"] is False and cols["retention_years"]["nullable"] is True
    _run(scratch, command.downgrade, PREVIOUS)
    assert "fg_consent" not in inspect(scratch).get_table_names()
    _run(scratch, command.upgrade, THIS)  # and again, so the round trip is clean


def test_the_type_and_role_are_constrained_and_rows_cannot_be_changed(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        _patient(conn)
        conn.execute(_row())
    for bad in (_row("MARKETING"), _row(role="ADMIN")):
        with pytest.raises(IntegrityError), scratch.begin() as conn:
            conn.execute(bad)
    with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
        conn.execute(text("UPDATE fg_consent SET granted = false"))
    with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
        conn.execute(text("DELETE FROM fg_consent"))
