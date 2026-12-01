"""0044_care_package_slots: the slot table, ``bookings.package_slot_id`` and its keys, and a clean round trip."""

import uuid

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_care_package_orders_migration import _order
from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0043_care_package_orders", "0044_care_package_slots"


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == BEFORE
    assert len(script.get_heads()) == 1  # a later migration may sit on top; two heads would be a fork


def test_upgrade_adds_the_table_and_the_booking_column_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    assert "care_package_slots" not in inspect(scratch).get_table_names()
    assert "package_slot_id" not in {c["name"] for c in inspect(scratch).get_columns("bookings")}

    _run(scratch, command.upgrade, THIS)
    inspector = inspect(scratch)
    assert "care_package_slots" in inspector.get_table_names()
    assert "package_slot_id" in {c["name"] for c in inspector.get_columns("bookings")}
    assert {"uq_bookings_package_slot_id"} <= {i["name"] for i in inspector.get_indexes("bookings")}
    fks = {fk["name"]: fk["referred_table"] for fk in inspector.get_foreign_keys("bookings")}
    assert fks["fk_bookings_package_slot"] == "care_package_slots"
    slot_fks = {fk["constrained_columns"][0]: fk["referred_table"] for fk in inspector.get_foreign_keys("care_package_slots")}
    assert slot_fks == {"order_id": "care_package_orders", "booking_id": "bookings", "caregiver_id": "caregivers"}

    _run(scratch, command.downgrade, BEFORE)
    assert "care_package_slots" not in inspect(scratch).get_table_names()
    assert "package_slot_id" not in {c["name"] for c in inspect(scratch).get_columns("bookings")}
    _run(scratch, command.upgrade, THIS)  # and back up again


def _slot(conn, order_id, **kw):
    v = dict(id=uuid.uuid4(), order=order_id, month=1, kind="carer", ordinal=1, caregiver="NULL", pay=6_800_000, minutes=240, days=22,
             status="open")
    v.update(kw)
    conn.execute(text(
        "INSERT INTO care_package_slots (id, order_id, month_index, provider_kind, ordinal, caregiver_id, provider_pay_kobo, visit_minutes, "
        "visit_days, status, created_at, updated_at) VALUES (:id, :order, :month, :kind, :ordinal, " + str(v["caregiver"]) +
        ", :pay, :minutes, :days, :status, now(), now())"),
        {k: v[k] for k in ("id", "order", "month", "kind", "ordinal", "pay", "minutes", "days", "status")})


def test_the_keys_and_checks_guard_the_slots(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
        conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
        patient_id = conn.execute(text("SELECT id FROM patients")).scalar()
        plan_id = conn.execute(text("SELECT id FROM care_package_plans WHERE family = 'carer' AND tier = 'basic'")).scalar()
        order_id = uuid.uuid4()
        _order(conn, patient_id, plan_id, id=order_id)
        _slot(conn, order_id)  # a valid slot goes in
        _slot(conn, order_id, ordinal=2)

    refused = {
        "the same unit twice": dict(ordinal=1), "an unknown kind": dict(kind="doctor", ordinal=3), "month 0": dict(month=0, ordinal=4),
        "ordinal 0": dict(ordinal=0), "an unknown status": dict(status="paid", ordinal=5), "negative pay": dict(pay=-1, ordinal=6),
        "a zero visit": dict(minutes=0, ordinal=7), "no visit days": dict(days=0, ordinal=8),
    }
    for what, kwargs in refused.items():
        with pytest.raises(IntegrityError):
            with scratch.begin() as conn:
                _slot(conn, order_id, **kwargs)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM care_package_slots")).scalar() == 2

    # one caregiver FILLS one slot of an order in a month (the foreign key is skipped: only the unique index is under test)
    cg = f"'{uuid.uuid4()}'::uuid"
    with scratch.begin() as conn:
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        _slot(conn, order_id, ordinal=3, caregiver=cg, status="filled")
    with pytest.raises(IntegrityError):
        with scratch.begin() as conn:
            conn.execute(text("SET LOCAL session_replication_role = replica"))
            _slot(conn, order_id, ordinal=4, caregiver=cg, status="filled")
    with scratch.begin() as conn:  # a DONE slot under the same caregiver is fine (a series that closed after a drop-out)
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        _slot(conn, order_id, ordinal=4, caregiver=cg, status="done")
    with scratch.begin() as conn:  # the same caregiver in ANOTHER month is fine (pre-assignment), and NULL caregivers never collide
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        _slot(conn, order_id, month=2, ordinal=1, caregiver=cg, status="filled")
        _slot(conn, order_id, month=2, ordinal=2)
        _slot(conn, order_id, month=2, ordinal=3)
