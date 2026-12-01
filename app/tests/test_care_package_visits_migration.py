"""0048_care_package_visits: the visit table, ``bookings.package_visit_id`` and its keys, and a clean round trip."""

import uuid

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_care_package_orders_migration import _order
from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0045_fallguard_alerts_drafts", "0048_care_package_visits"


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    # The parent is whichever migration was the head of develop when this merged (0045, or 0047 once #109 sits under it): the chain
    # must reach 0045 from here, and there must be exactly one head.
    parent = script.get_revision(THIS).down_revision
    walk, seen = [parent], set()
    while walk:
        rev = walk.pop()
        if rev in seen or rev is None:
            continue
        seen.add(rev)
        walk.append(script.get_revision(rev).down_revision)
    assert BEFORE in seen and len(script.get_heads()) == 1


def test_upgrade_adds_the_table_and_the_booking_column_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    inspector = inspect(scratch)
    assert "care_package_visits" in inspector.get_table_names()
    assert "package_visit_id" in {c["name"] for c in inspector.get_columns("bookings")}
    assert "ix_bookings_package_visit_id" in {i["name"] for i in inspector.get_indexes("bookings")}
    fks = {fk["name"]: fk["referred_table"] for fk in inspector.get_foreign_keys("bookings")}
    assert fks["fk_bookings_package_visit"] == "care_package_visits"
    visit_fks = {fk["constrained_columns"][0]: fk["referred_table"] for fk in inspector.get_foreign_keys("care_package_visits")}
    assert visit_fks == {"order_id": "care_package_orders", "booking_id": "bookings", "caregiver_id": "caregivers",
                         "recorded_by_admin_id": "admin_users"}

    _run(scratch, command.downgrade, "0044_care_package_slots")
    assert "care_package_visits" not in inspect(scratch).get_table_names()
    assert "package_visit_id" not in {c["name"] for c in inspect(scratch).get_columns("bookings")}
    _run(scratch, command.upgrade, THIS)  # and back up again


def _visit(conn, order_id, **kw):
    v = dict(id=uuid.uuid4(), order=order_id, month=1, kind="physiotherapist", source="plan", ordinal=1, status="pending_schedule",
             pay=5_866_666, minutes=60, booking="NULL", when="NULL")
    v.update(kw)
    conn.execute(text(
        "INSERT INTO care_package_visits (id, order_id, month_index, kind, source, ordinal, status, scheduled_for, duration_minutes, booking_id, "
        "provider_pay_kobo, created_at, updated_at) VALUES (:id, :order, :month, :kind, :source, :ordinal, :status, " + str(v["when"]) +
        ", :minutes, " + str(v["booking"]) + ", :pay, now(), now())"),
        {k: v[k] for k in ("id", "order", "month", "kind", "source", "ordinal", "status", "minutes", "pay")})


def test_the_keys_and_checks_guard_the_visits(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
        conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
        patient_id = conn.execute(text("SELECT id FROM patients")).scalar()
        plan_id = conn.execute(text("SELECT id FROM care_package_plans WHERE family = 'carer' AND tier = 'gold'")).scalar()
        order_id = uuid.uuid4()
        _order(conn, patient_id, plan_id, id=order_id)
        _visit(conn, order_id)  # a valid visit goes in
        _visit(conn, order_id, source="addon", kind="doctor", pay=4_000_000)

    refused = {
        "the same unit twice": dict(), "an unknown kind": dict(kind="carer", ordinal=2), "an unknown source": dict(source="gift", ordinal=3),
        "month 0": dict(month=0, ordinal=4), "ordinal 0": dict(ordinal=0), "an unknown status": dict(status="paid", ordinal=5),
        "negative pay": dict(pay=-1, ordinal=6), "a zero length": dict(minutes=0, ordinal=7),
        "a date but no booking while still pending": dict(when="now()", ordinal=8),
    }
    for what, kwargs in refused.items():
        with pytest.raises(IntegrityError):
            with scratch.begin() as conn:
                _visit(conn, order_id, **kwargs)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM care_package_visits")).scalar() == 2
        # a skipped or lapsed visit may keep its date without a booking, or its booking: the two columns only have to agree while live
        _visit(conn, order_id, status="lapsed", month=2)
        _visit(conn, order_id, status="skipped", month=3, when="now()")
        assert conn.execute(text("SELECT count(*) FROM care_package_visits")).scalar() == 4
