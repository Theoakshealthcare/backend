"""0045_fallguard_alerts_drafts: three tables, two columns, the append-only alert record, and a clean downgrade."""

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0045_fallguard_alerts_drafts", "0043_care_package_orders"
USER, PATIENT = "00000000-0000-0000-0000-00000000d001", "00000000-0000-0000-0000-00000000d002"
TABLES = {"fg_red_flag_event", "fg_assessment_draft", "fg_carer_alert"}


def _patient(conn):
    conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) "
                      f"VALUES ('{USER}', 'Placeholder User', 'x', 'patient')"))
    conn.execute(text(f"INSERT INTO patients (id, user_id, full_name) VALUES ('{PATIENT}', '{USER}', 'P')"))


def _alert(outcome="SENT", key="'k-1234567890'"):
    return text("INSERT INTO fg_carer_alert (id, patient_id, outcome, idempotency_key, booking_ids, recipient_user_ids, requested_at) "
                f"VALUES (gen_random_uuid(), '{PATIENT}', '{outcome}', {key}, '{{}}', '{{}}', now())")


def test_the_revision_chain_has_one_head_and_names_its_parent():
    scripts = ScriptDirectory.from_config(Config("alembic.ini"))
    revision = scripts.get_revision(THIS)
    # Asserted: this revision sits on a parent and the history has one head. Not asserted: that it is THE head (later ones may follow;
    # the parent changes when package staffing's 0044 lands first and the lead re-points it).
    assert revision.down_revision and len(scripts.get_heads()) == 1


def test_upgrade_adds_the_tables_and_columns_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    assert not TABLES & set(inspect(scratch).get_table_names())
    _run(scratch, command.upgrade, THIS)
    assert TABLES <= set(inspect(scratch).get_table_names())
    cols = {c["name"] for c in inspect(scratch).get_columns("fallguard_assessments")}
    assert {"idempotency_key", "request_hash"} <= cols
    _run(scratch, command.downgrade, PREVIOUS)
    assert not TABLES & set(inspect(scratch).get_table_names())
    assert not {"idempotency_key", "request_hash"} & {c["name"] for c in inspect(scratch).get_columns("fallguard_assessments")}
    _run(scratch, command.upgrade, THIS)  # and again: a clean round trip


def test_the_carer_alert_record_is_append_only_and_constrained(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        _patient(conn)
        conn.execute(_alert())
    with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
        conn.execute(text("UPDATE fg_carer_alert SET delivered_count = 9"))
    with pytest.raises(DBAPIError, match="append-only"), scratch.begin() as conn:
        conn.execute(text("DELETE FROM fg_carer_alert"))
    with pytest.raises(IntegrityError), scratch.begin() as conn:
        conn.execute(_alert("MAYBE", "NULL"))
    with pytest.raises(IntegrityError), scratch.begin() as conn:
        conn.execute(_alert())  # the same key SENT twice for one patient is refused by the partial unique index
    with scratch.begin() as conn:
        conn.execute(_alert("NO_CARER"))  # but a refusal under the same key is not a SENT, so it may repeat
        conn.execute(_alert("NO_CARER"))


def test_the_red_flag_action_is_constrained_and_one_draft_per_patient(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        _patient(conn)
        conn.execute(text("INSERT INTO fg_red_flag_event (id, patient_id, triggered, urgent, action, occurred_at, recorded_at) "
                          f"VALUES (gen_random_uuid(), '{PATIENT}', '{{R2}}', true, 'DISMISSED', now(), now())"))
    with pytest.raises(IntegrityError), scratch.begin() as conn:
        conn.execute(text("INSERT INTO fg_red_flag_event (id, patient_id, triggered, urgent, action, occurred_at, recorded_at) "
                          f"VALUES (gen_random_uuid(), '{PATIENT}', '{{R2}}', true, 'SHOUTED', now(), now())"))
    draft = text("INSERT INTO fg_assessment_draft (id, patient_id, questionnaire_version, draft_encrypted, created_at, updated_at, "
                 f"expires_at) VALUES (gen_random_uuid(), '{PATIENT}', '2.0.0', 'x', now(), now(), now())")
    with scratch.begin() as conn:
        conn.execute(draft)
    with pytest.raises(IntegrityError), scratch.begin() as conn:
        conn.execute(draft)
