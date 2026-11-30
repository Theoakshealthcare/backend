"""0041_recurring_visits: bookings.recurrence, booking_visit_days and its checks, a clean round trip (scratch database)."""

import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

BEFORE, THIS = "0038_care_package_catalogue", "0041_recurring_visits"


def test_the_revision_chains_and_there_is_one_head():
    script = ScriptDirectory.from_config(Config("alembic.ini"))
    assert script.get_revision(THIS).down_revision == BEFORE
    assert len(script.get_heads()) == 1  # a later migration may sit on top; two heads would be a fork


def _booking(conn) -> uuid.UUID:
    conn.execute(text("INSERT INTO users (id, full_name, hashed_password, user_type) VALUES (gen_random_uuid(), 'P', 'x', 'patient')"))
    conn.execute(text("INSERT INTO patients (id, user_id, full_name) SELECT gen_random_uuid(), id, 'P' FROM users"))
    booking_id = uuid.uuid4()
    conn.execute(text(
        "INSERT INTO bookings (id, booking_code, patient_id, service_type, assistance_type, duration_minutes, scheduled_date, "
        "scheduled_end_date, patient_city, patient_state, total_amount_kobo, service_fee_kobo, platform_fee_kobo, booking_for, status, "
        "payment_status) SELECT :id, 'REC1', id, 'nurse', 'x', 240, now(), now() + interval '4 hours', 'Lagos', 'Lagos', 1, 1, 0, "
        "'myself', 'PENDING', 'PAID' FROM patients"), {"id": booking_id})
    return booking_id


def _day(conn, booking_id, index=1, status="scheduled", start="now()", end="now() + interval '4 hours'"):
    conn.execute(text(
        f"INSERT INTO booking_visit_days (id, booking_id, day_index, day_date, starts_at, ends_at, status, created_at, updated_at) "
        f"VALUES (gen_random_uuid(), :b, :i, current_date, {start}, {end}, :s, now(), now())"), {"b": booking_id, "i": index, "s": status})


def test_upgrade_adds_the_column_and_the_table_with_its_checks_and_downgrade_removes_them(scratch):
    _run(scratch, command.upgrade, BEFORE)
    assert "recurrence" not in {c["name"] for c in inspect(scratch).get_columns("bookings")}
    assert "booking_visit_days" not in inspect(scratch).get_table_names()

    _run(scratch, command.upgrade, THIS)
    columns = {c["name"]: c for c in inspect(scratch).get_columns("bookings")}
    assert columns["recurrence"]["nullable"] is True  # every existing booking stays an ordinary one
    day_columns = {c["name"] for c in inspect(scratch).get_columns("booking_visit_days")}
    assert {"booking_id", "day_index", "day_date", "starts_at", "ends_at", "status", "caregiver_id", "visit_code_enc", "on_my_way_at",
            "on_my_way_distance_m", "arrived_at", "actual_start_time", "actual_end_time"} <= day_columns
    assert "uq_booking_visit_days_booking_index" in {u["name"] for u in inspect(scratch).get_unique_constraints("booking_visit_days")}

    with scratch.begin() as conn:
        booking_id = _booking(conn)
        _day(conn, booking_id)
    for what, kwargs in (("a repeated day number", dict(index=1)), ("a bad status", dict(index=2, status="late")),
                         ("a zero index", dict(index=0)), ("an end before the start", dict(index=3, end="now() - interval '1 hour'"))):
        try:
            with scratch.begin() as conn:
                _day(conn, booking_id, **kwargs)
            raise AssertionError(f"{what} was accepted")
        except IntegrityError:
            pass

    with scratch.begin() as conn:  # the days go with their booking
        conn.execute(text("DELETE FROM bookings WHERE id = :b"), {"b": booking_id})
        assert conn.execute(text("SELECT count(*) FROM booking_visit_days")).scalar() == 0

    _run(scratch, command.downgrade, BEFORE)
    assert "booking_visit_days" not in inspect(scratch).get_table_names()
    assert "recurrence" not in {c["name"] for c in inspect(scratch).get_columns("bookings")}

    _run(scratch, command.upgrade, THIS)  # and it can go up again
    assert "booking_visit_days" in inspect(scratch).get_table_names()
