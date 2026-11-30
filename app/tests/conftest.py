"""Test harness: a throwaway Postgres, factories, auth helpers and a network guard.

How it works
- Before the app is imported, DATABASE_URL is pointed at a disposable Postgres
  (a testcontainers container, or TEST_DATABASE_URL if set, e.g. a CI service).
  The app's engine is created at import time, so every get_db() in the codebase
  uses the test database without dependency overrides.
- The schema is built by running the Alembic migrations (``alembic upgrade head``) once
  per session, so tests run against exactly what production gets; every test starts
  from empty tables (TRUNCATE ... CASCADE).
- The developer's real .env is never loaded (OAKLY_ENV_FILE=""), and outbound
  network (SMTP, HTTP) is blocked, so a test can never send email, charge
  Paystack or call Gemini. Tests that need a third party mock it explicitly.
"""

import os
import smtplib

import pytest
from cryptography.fernet import Fernet

# --- environment: must be set before anything from `app` is imported ---------
os.environ["OAKLY_ENV_FILE"] = ""
os.environ.setdefault("SECRET_KEY", "test-secret-key-not-for-production")
os.environ.setdefault("VITALS_ENCRYPTION_KEY", Fernet.generate_key().decode())
os.environ.setdefault("PAYSTACK_SECRET_KEY", "sk_test_placeholder")
os.environ.setdefault("ENVIRONMENT", "test")

_container = None
_TEMPLATE_SEED = []
_CATALOG_SEED = []
_PACKAGE_SEEDS = []  # (table, rows): the care package catalogue is seeded by its migration too
if os.environ.get("TEST_DATABASE_URL"):
    os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]
else:
    from testcontainers.postgres import PostgresContainer

    _container = PostgresContainer("postgres:16-alpine", driver="psycopg2")
    _container.start()
    os.environ["DATABASE_URL"] = _container.get_connection_url()

# --- app imports (after env) -------------------------------------------------
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

import app.db.models  # noqa: E402,F401  (registers every model on Base.metadata)
from app.db.base import Base  # noqa: E402
from app.db.models.care_package import (  # noqa: E402
    CarePackageAddon, CarePackageCondition, CarePackagePlan, CarePackageTask, CarePackageTermDiscount)
from app.db.models.care_package_order import CarePackagePayWeight  # noqa: E402
from app.db.models.care_plan import CarePlanTemplate  # noqa: E402
from app.db.models.service_catalog import ServiceCatalog  # noqa: E402
from app.db.session import SessionLocal, engine  # noqa: E402
from app.main import app as fastapi_app  # noqa: E402
from app.tests.guards import NetworkBlocked  # noqa: E402


def pytest_sessionfinish(session, exitstatus):
    if _container is not None:
        _container.stop()


@pytest.fixture(scope="session", autouse=True)
def _schema():
    from alembic import command
    from alembic.config import Config

    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public"))
    cfg = Config("alembic.ini")
    cfg.attributes["configure_logger"] = False  # keep pytest's logging setup
    command.upgrade(cfg, "head")
    # care_plan_templates is seeded by its migration, but TRUNCATE admin_users CASCADE reaches it (reviewed_by_admin_id),
    # so keep the seeded rows and put them back after every test.
    with engine.begin() as conn:
        _TEMPLATE_SEED[:] = [dict(r._mapping) for r in conn.execute(CarePlanTemplate.__table__.select())]
        # service_catalog is seeded by its migration the same way (and updated_by -> admin_users reaches it by CASCADE)
        _CATALOG_SEED[:] = [dict(r._mapping) for r in conn.execute(ServiceCatalog.__table__.select())]
        _PACKAGE_SEEDS[:] = [
            (m.__table__, [dict(r._mapping) for r in conn.execute(m.__table__.select())])
            for m in (CarePackagePlan, CarePackageAddon, CarePackageTermDiscount, CarePackageTask, CarePackageCondition,
                      CarePackagePayWeight)]
    yield


@pytest.fixture(autouse=True)
def _clean_tables(_schema):
    yield
    # admin_roles / admin_role_permissions are reference data seeded by the migration; keep them
    tables = ", ".join(
        f'"{t.name}"' for t in Base.metadata.sorted_tables
        if t.name not in ("admin_roles", "admin_role_permissions")
    )
    with engine.begin() as conn:
        # Append-only tables (consents) refuse TRUNCATE by trigger; the test teardown is the one place
        # that may bypass it, for this transaction only (replica role skips triggers).
        conn.execute(text("SET LOCAL session_replication_role = replica"))
        conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        if _TEMPLATE_SEED:
            conn.execute(CarePlanTemplate.__table__.insert(), _TEMPLATE_SEED)
        if _CATALOG_SEED:
            conn.execute(ServiceCatalog.__table__.insert(), _CATALOG_SEED)
        for table, rows in _PACKAGE_SEEDS:
            if rows:
                conn.execute(table.insert(), rows)


@pytest.fixture(autouse=True)
def _block_network(monkeypatch):
    """Fail loudly on any real SMTP or HTTP call. Mock the service instead."""

    def _refuse(*args, **kwargs):
        raise NetworkBlocked("Outbound network is disabled in tests; mock the service call.")

    monkeypatch.setattr(smtplib, "SMTP", _refuse)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _refuse)
    import requests

    monkeypatch.setattr(requests.sessions.Session, "request", _refuse)
    import httpx

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", _refuse)


@pytest.fixture(autouse=True)
def _wallet_refunds_on(monkeypatch):
    """The v1 product default is REFUND_WALLET_CREDIT_ENABLED=False (the patient wallet is hidden). The refund suites test the
    wallet path itself, so it is on here; test_visit_rules.py switches it off explicitly to test the default."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "REFUND_WALLET_CREDIT_ENABLED", True)


@pytest.fixture
def sent_emails(monkeypatch):
    """Capture emails instead of sending them. Returns a list of (to, kind, payload)."""
    captured = []
    import app.api.v1.endpoints.auth as auth_endpoints

    monkeypatch.setattr(
        auth_endpoints, "send_verification_email",
        lambda email_to, code: captured.append((email_to, "verification", code)),
    )
    monkeypatch.setattr(
        auth_endpoints, "send_password_reset_email",
        lambda email_to, code, legacy_token=None: captured.append((email_to, "password_reset", code)),
    )
    return captured


@pytest.fixture
def db():
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client():
    # raise_server_exceptions=False: a 500 is returned as a response, so tests can
    # assert on status codes the way a real client would see them.
    with TestClient(fastapi_app, raise_server_exceptions=False) as c:
        yield c


# factories live in a plain module so tests can import them directly
from app.tests.factories import *  # noqa: E402,F401,F403
from app.tests.fakes import expo  # noqa: E402,F401  (fixture)
from app.tests.fake_meta import fake_meta, fake_paystack  # noqa: E402,F401  (fixtures)
from app.tests.fake_dojah import fake_dojah, kyc_availability  # noqa: E402,F401  (fixtures)
from app.tests.booking_fixtures import booking_env  # noqa: E402,F401  (fixture)
from app.tests.admin_helpers import admin_clock, pinned_ip_window  # noqa: E402,F401  (fixtures)
