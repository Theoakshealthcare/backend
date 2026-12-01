"""0051_care_package_cancel: the order's cancellation columns, refunds that belong to an order, and a clean round trip."""

import uuid

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_care_package_orders_migration import _order
from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0050_care_package_renewal", "0051_care_package_cancel"
NEW_ORDER_COLUMNS = {"cancelled_at", "cancel_effective_on", "cancel_reason", "cancelled_by", "cancelled_by_admin_id", "cancel_months_used", "refund_kobo"}


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == BEFORE
    assert len(script.get_heads()) == 1


def _columns(engine, table):
    return {c["name"]: c for c in inspect(engine).get_columns(table)}


def _seed(conn):
    conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
    conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
    patient_id = conn.execute(text("SELECT id FROM patients")).scalar()
    plan_id = conn.execute(text("SELECT id FROM care_package_plans WHERE family = 'carer' AND tier = 'basic'")).scalar()
    return patient_id, plan_id


def _refund(conn, **kw):
    v = dict(id=uuid.uuid4(), booking="NULL", order="NULL", status="pending_approval")
    v.update(kw)
    conn.execute(text(
        "INSERT INTO refunds (id, booking_id, order_id, patient_id, reason_code, origin, status, take_back_from_caregiver, take_back_kobo, created_at, updated_at) "
        f"SELECT :id, {v['booking']}, {v['order']}, (SELECT id FROM patients LIMIT 1), 'other', 'system', :status, false, 0, now(), now()"),
        {"id": v["id"], "status": v["status"]})


def test_upgrade_adds_the_columns_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    assert not NEW_ORDER_COLUMNS & set(_columns(scratch, "care_package_orders"))
    assert _columns(scratch, "refunds")["booking_id"]["nullable"] is False and "order_id" not in _columns(scratch, "refunds")
    _run(scratch, command.upgrade, THIS)
    assert NEW_ORDER_COLUMNS <= set(_columns(scratch, "care_package_orders"))
    refunds = _columns(scratch, "refunds")
    assert refunds["booking_id"]["nullable"] is True and {"order_id", "subject_id"} <= set(refunds)
    _run(scratch, command.downgrade, BEFORE)
    assert not NEW_ORDER_COLUMNS & set(_columns(scratch, "care_package_orders"))
    assert _columns(scratch, "refunds")["booking_id"]["nullable"] is False and "order_id" not in _columns(scratch, "refunds")
    _run(scratch, command.upgrade, THIS)


def test_existing_orders_survive_with_the_right_defaults(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    with scratch.begin() as conn:
        patient_id, plan_id = _seed(conn)
        _order(conn, patient_id, plan_id)
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT refund_kobo, cancelled_at, cancel_months_used FROM care_package_orders")).one() == (0, None, None)


def test_a_refund_belongs_to_exactly_one_thing_and_one_open_refund_per_order(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        patient_id, plan_id = _seed(conn)
        order_id = uuid.uuid4()
        _order(conn, patient_id, plan_id, id=order_id)
        _refund(conn, order=f"'{order_id}'")
        assert conn.execute(text("SELECT subject_id = :o FROM refunds"), {"o": order_id}).scalar() is True  # the generated column
    with pytest.raises(IntegrityError):  # neither a booking nor an order
        with scratch.begin() as conn:
            _refund(conn)
    with pytest.raises(IntegrityError):  # a second OPEN refund of the same order
        with scratch.begin() as conn:
            _refund(conn, order=f"'{order_id}'")
    with scratch.begin() as conn:  # a finished one does not count
        conn.execute(text("UPDATE refunds SET status = 'succeeded'"))
        _refund(conn, order=f"'{order_id}'")


def test_the_cancellation_checks(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        patient_id, plan_id = _seed(conn)
        _order(conn, patient_id, plan_id)
    for bad in ("cancelled_by = 'robot'", "refund_kobo = -1", "cancel_months_used = 13"):
        with pytest.raises(IntegrityError):
            with scratch.begin() as conn:
                conn.execute(text(f"UPDATE care_package_orders SET {bad}"))
    with scratch.begin() as conn:
        conn.execute(text("UPDATE care_package_orders SET cancelled_by = 'admin', cancel_months_used = 2, refund_kobo = 5"))


def test_downgrade_erases_order_refunds_and_restores_the_not_null(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        patient_id, plan_id = _seed(conn)
        order_id = uuid.uuid4()
        _order(conn, patient_id, plan_id, id=order_id)
        _refund(conn, order=f"'{order_id}'")
    _run(scratch, command.downgrade, BEFORE)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM refunds")).scalar() == 0
