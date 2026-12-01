"""0050_care_package_renewal: the two order columns, the self key, the one-live-renewal index, and a clean round trip."""

import uuid

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_care_package_orders_migration import _order
from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0048_care_package_visits", "0050_care_package_renewal"


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == BEFORE
    assert len(script.get_heads()) == 1  # a later migration may sit on top; two heads would be a fork


def _columns(engine):
    return {c["name"] for c in inspect(engine).get_columns("care_package_orders")}


def test_upgrade_adds_the_columns_and_downgrade_removes_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    assert not {"renews_order_id", "renewal_notified_at"} & _columns(scratch)
    _run(scratch, command.upgrade, THIS)
    assert {"renews_order_id", "renewal_notified_at"} <= _columns(scratch)
    assert "uq_care_package_orders_one_live_renewal" in {i["name"] for i in inspect(scratch).get_indexes("care_package_orders")}
    fks = {fk["name"]: fk["referred_table"] for fk in inspect(scratch).get_foreign_keys("care_package_orders")}
    assert fks["fk_care_package_orders_renews"] == "care_package_orders"
    _run(scratch, command.downgrade, BEFORE)
    assert not {"renews_order_id", "renewal_notified_at"} & _columns(scratch)
    assert "uq_care_package_orders_one_live_renewal" not in {i["name"] for i in inspect(scratch).get_indexes("care_package_orders")}
    _run(scratch, command.upgrade, THIS)  # and back up again


def test_existing_orders_survive_the_upgrade_with_no_renewal_link(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    with scratch.begin() as conn:
        conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
        conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
        patient_id = conn.execute(text("SELECT id FROM patients")).scalar()
        plan_id = conn.execute(text("SELECT id FROM care_package_plans WHERE family = 'carer' AND tier = 'basic'")).scalar()
        _order(conn, patient_id, plan_id)
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT renews_order_id, renewal_notified_at FROM care_package_orders")).one() == (None, None)


def test_one_live_renewal_per_order_and_no_self_renewal(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
        conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
        patient_id = conn.execute(text("SELECT id FROM patients")).scalar()
        plan_id = conn.execute(text("SELECT id FROM care_package_plans WHERE family = 'carer' AND tier = 'basic'")).scalar()
        old = uuid.uuid4()
        _order(conn, patient_id, plan_id, id=old)

    with scratch.begin() as conn:
        _order(conn, patient_id, plan_id, id=(first := uuid.uuid4()))
        conn.execute(text("UPDATE care_package_orders SET renews_order_id = :old WHERE id = :id"), {"old": old, "id": first})
    with pytest.raises(IntegrityError):  # a second live renewal of the same order
        with scratch.begin() as conn:
            _order(conn, patient_id, plan_id, id=(second := uuid.uuid4()))
            conn.execute(text("UPDATE care_package_orders SET renews_order_id = :old WHERE id = :id"), {"old": old, "id": second})
    with scratch.begin() as conn:  # once the first lapses the slot is free
        conn.execute(text("UPDATE care_package_orders SET status = 'expired' WHERE id = :id"), {"id": first})
        _order(conn, patient_id, plan_id, id=(third := uuid.uuid4()))
        conn.execute(text("UPDATE care_package_orders SET renews_order_id = :old WHERE id = :id"), {"old": old, "id": third})
    with pytest.raises(IntegrityError):  # an order cannot renew itself
        with scratch.begin() as conn:
            conn.execute(text("UPDATE care_package_orders SET renews_order_id = id WHERE id = :id"), {"id": old})
