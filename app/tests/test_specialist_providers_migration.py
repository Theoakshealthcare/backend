"""0040_specialist_providers: the document columns, the role-rules table and the specialist catalogue rows, up and down."""

from alembic import command
from sqlalchemy import inspect, text

from app.tests.test_dropout_migration import _run, scratch  # noqa: F401  (scratch is a fixture)

THIS, PREVIOUS = "0040_specialist_providers", "0039_care_notes_append_only"


def _rows(eng):
    with eng.begin() as conn:
        return {r[0]: tuple(r[1:]) for r in conn.execute(text(
            "SELECT service_type, display_name, min_minutes, step_minutes, max_minutes, enabled FROM service_catalog"))}


def test_upgrade_adds_everything_and_downgrade_restores_the_catalogue(scratch):  # noqa: F811
    _run(scratch, command.upgrade, PREVIOUS)
    assert "provider_role_rules" not in inspect(scratch).get_table_names()
    assert "service_type" not in {c["name"] for c in inspect(scratch).get_columns("caregiver_documents")}
    _run(scratch, command.upgrade, THIS)
    assert {"service_type", "issuing_body", "reference_number"} <= {c["name"] for c in inspect(scratch).get_columns("caregiver_documents")}
    assert "provider_role_rules" in inspect(scratch).get_table_names()
    rows = _rows(scratch)
    assert rows["doctor"] == ("Doctor visit", 60, 30, 1440, False)
    assert rows["physiotherapist"] == ("Physiotherapy visit", 60, 30, 1440, False)
    assert rows["nutritionist"] == ("Nutritionist / Dietitian visit", 30, 30, 1440, False)
    assert rows["nurse"][1:4] == (60, 30, 1440) and rows["nurse"][4] is True  # the hourly service is untouched
    _run(scratch, command.downgrade, PREVIOUS)
    assert "provider_role_rules" not in inspect(scratch).get_table_names()
    back = _rows(scratch)
    assert back["doctor"] == ("Doctor visit", 60, 30, 1440, False)
    assert back["nutritionist"] == ("Nutrition consult", 30, 30, 1440, False)
    _run(scratch, command.upgrade, THIS)
