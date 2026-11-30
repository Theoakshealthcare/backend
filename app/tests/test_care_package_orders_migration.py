"""0043_care_package_orders: the two tables, the seeded weights, the checks that guard the money columns, and a clean round trip."""

import uuid

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0042_vital_superseded_once", "0043_care_package_orders"
KINDS = {"carer", "nurse", "nutritionist", "physiotherapist", "doctor"}


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == BEFORE
    assert len(script.get_heads()) == 1  # a later migration may sit on top; two heads would be a fork


def _order(conn, patient_id, plan_id, **kw):
    values = dict(id=uuid.uuid4(), code="PKG-" + uuid.uuid4().hex[:8].upper(), ref="PKG_" + uuid.uuid4().hex[:12], key=uuid.uuid4().hex,
                  patient=patient_id, plan=plan_id, term=1, total=17_000_000, subtotal=17_000_000, discount=0, status="pending_payment",
                  pstatus="pending", paid_at="NULL", paid_kobo="NULL", ends="current_date + 29")
    values.update(kw)
    conn.execute(text(
        "INSERT INTO care_package_orders (id, order_code, patient_id, plan_id, family, tier, plan_snapshot, term_months, starts_on, ends_on, "
        "monthly_package_kobo, addons, monthly_addons_kobo, subtotal_kobo, discount_kobo, total_kobo, task_codes, specialist_choices, "
        "patient_latitude, patient_longitude, patient_city, patient_state, booking_for, status, payment_status, paystack_reference, "
        "payment_expires_at, paid_at, paid_kobo, idempotency_key, request_hash, pay_terms, created_at, updated_at) "
        "VALUES (:id, :code, :patient, :plan, 'carer', 'basic', '{}', :term, current_date, " + values["ends"] + ", 17000000, '[]', 0, :subtotal, :discount, "
        ":total, '[]', '[]', 6.5, 3.3, 'Lagos', 'Lagos', 'Myself', :status, :pstatus, :ref, now(), " + str(values["paid_at"]) + ", " +
        str(values["paid_kobo"]) + ", :key, 'h', '{}', now(), now())"),
        {k: values[k] for k in ("id", "code", "patient", "plan", "term", "subtotal", "discount", "total", "status", "pstatus", "ref", "key")})


def test_upgrade_creates_the_tables_and_seeds_the_weights_and_downgrade_drops_them(scratch):  # noqa: F811
    _run(scratch, command.upgrade, BEFORE)
    assert not {"care_package_orders", "care_package_pay_weights"} & set(inspect(scratch).get_table_names())

    _run(scratch, command.upgrade, THIS)
    assert {"care_package_orders", "care_package_pay_weights"} <= set(inspect(scratch).get_table_names())
    with scratch.begin() as conn:
        weights = dict(conn.execute(text("SELECT kind, weight FROM care_package_pay_weights")).all())
    assert set(weights) == KINDS and {float(w) for w in weights.values()} == {1.0}  # an equal split until the owner says otherwise
    uniques = {u["name"] for u in inspect(scratch).get_unique_constraints("care_package_orders")}
    assert {"uq_care_package_orders_code", "uq_care_package_orders_reference", "uq_care_package_orders_patient_key"} <= uniques

    _run(scratch, command.downgrade, BEFORE)
    assert not {"care_package_orders", "care_package_pay_weights"} & set(inspect(scratch).get_table_names())
    _run(scratch, command.upgrade, THIS)


def test_the_checks_refuse_what_the_money_rules_forbid(scratch):  # noqa: F811
    _run(scratch, command.upgrade, THIS)
    with scratch.begin() as conn:
        conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
        conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
        patient_id = conn.execute(text("SELECT id FROM patients")).scalar()
        plan_id = conn.execute(text("SELECT id FROM care_package_plans WHERE family = 'carer' AND tier = 'basic'")).scalar()
        _order(conn, patient_id, plan_id)  # a valid pending order goes in
        _order(conn, patient_id, plan_id, status="active", pstatus="paid", paid_at="now()", paid_kobo="17000000")  # and a valid paid one

    refused = {
        "a zero term": dict(term=0), "a 13 month term": dict(term=13),
        "a total that is not subtotal - discount": dict(total=16_999_999),
        "a discount above the subtotal": dict(discount=17_000_001, total=-1),
        "an unknown status": dict(status="paid"), "an unknown payment status": dict(pstatus="settled"),
        "an active order that is not paid": dict(status="active"),
        "a paid order with no paid time": dict(pstatus="paid", paid_kobo="17000000"),
        "a paid time on an unpaid order": dict(paid_at="now()", paid_kobo="17000000"),
        "an end before the start": dict(ends="current_date - 1"),
    }
    for what, kwargs in refused.items():
        with pytest.raises(IntegrityError):
            with scratch.begin() as conn:
                _order(conn, patient_id, plan_id, **kwargs)
        # (each refused insert rolled back on its own)
    with scratch.begin() as conn:
        assert conn.execute(text("SELECT count(*) FROM care_package_orders")).scalar() == 2

    with pytest.raises(IntegrityError):  # one idempotency key per patient
        with scratch.begin() as conn:
            _order(conn, patient_id, plan_id, key="same-key-0123456789")
            _order(conn, patient_id, plan_id, key="same-key-0123456789")
    with pytest.raises(IntegrityError):  # the plan cannot be deleted while an order points at it
        with scratch.begin() as conn:
            conn.execute(text("DELETE FROM care_package_plans WHERE id = :p"), {"p": plan_id})
    with pytest.raises(IntegrityError):  # a weight must be positive and a kind must be known
        with scratch.begin() as conn:
            conn.execute(text("UPDATE care_package_pay_weights SET weight = 0 WHERE kind = 'carer'"))
    with pytest.raises(IntegrityError):
        with scratch.begin() as conn:
            conn.execute(text("INSERT INTO care_package_pay_weights (kind, weight, created_at, updated_at) VALUES ('gardener', 1, now(), now())"))
