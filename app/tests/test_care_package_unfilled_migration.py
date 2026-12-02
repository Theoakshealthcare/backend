"""0052_care_package_unfilled_slot: the slot and order columns of the unfilled-slot rule, their checks, the backfill and a clean round trip."""

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_care_package_cancel_migration import _seed
from app.tests.test_care_package_orders_migration import _order
from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0051_care_package_cancel", "0052_care_package_unfilled_slot"
SLOT_COLUMNS = {"first_filled_at", "unstaffed_days", "unstaffed_alerted_at", "refund_option_notified_at", "makeup_days", "makeup_pay_kobo",
                "position_cancelled_at"}


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == BEFORE
    assert len(script.get_heads()) == 1


def _columns(engine, table):
    return {c["name"] for c in inspect(engine).get_columns(table)}


def _slot(conn, order_id, filled=True):
    conn.execute(text(
        "INSERT INTO care_package_slots (id, order_id, month_index, provider_kind, ordinal, provider_pay_kobo, visit_minutes, visit_days, status, "
        "filled_at, created_at, updated_at) VALUES (gen_random_uuid(), :o, 1, 'carer', 1, 6800000, 240, 22, :s, "
        + ("now() - interval '2 days'" if filled else "NULL") + ", now(), now())"), {"o": order_id, "s": "filled" if filled else "open"})


def test_upgrade_adds_backfills_and_downgrade_moves_the_end_back(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    assert not SLOT_COLUMNS & _columns(scratch, "care_package_slots")
    with scratch.begin() as conn:
        patient_id, plan_id = _seed(conn)
        _order(conn, patient_id, plan_id, status="active", pstatus="paid", paid_at="now()", paid_kobo=17_000_000)
        order_id = conn.execute(text("SELECT id FROM care_package_orders")).scalar()
        _slot(conn, order_id)
    _run(scratch, command.upgrade, THIS)
    assert SLOT_COLUMNS <= _columns(scratch, "care_package_slots") and "extension_days" in _columns(scratch, "care_package_orders")
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT first_filled_at = filled_at, unstaffed_days, makeup_days, makeup_pay_kobo FROM care_package_slots")).one() == (
            True, 0, 0, 0)
        ends = conn.execute(text("SELECT ends_on FROM care_package_orders")).scalar()
        conn.execute(text("UPDATE care_package_orders SET extension_days = 5, ends_on = ends_on + 5"))
    _run(scratch, command.downgrade, BEFORE)
    assert not SLOT_COLUMNS & _columns(scratch, "care_package_slots") and "extension_days" not in _columns(scratch, "care_package_orders")
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT ends_on FROM care_package_orders")).scalar() == ends  # back to the term as sold
    _run(scratch, command.upgrade, THIS)


def test_the_checks(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        patient_id, plan_id = _seed(conn)
        _order(conn, patient_id, plan_id, status="active", pstatus="paid", paid_at="now()", paid_kobo=17_000_000)
        _slot(conn, conn.execute(text("SELECT id FROM care_package_orders")).scalar(), filled=False)
    for table, bad in (("care_package_orders", "extension_days = -1"), ("care_package_slots", "unstaffed_days = -1"),
                       ("care_package_slots", "makeup_days = -1"), ("care_package_slots", "makeup_pay_kobo = -1")):
        with pytest.raises(IntegrityError):
            with scratch.begin() as conn:
                conn.execute(text(f"UPDATE {table} SET {bad}"))
    with scratch.begin() as conn:
        conn.execute(text("UPDATE care_package_slots SET unstaffed_days = 9, makeup_days = 9, makeup_pay_kobo = 2040000"))
        conn.execute(text("UPDATE care_package_orders SET extension_days = 9"))
