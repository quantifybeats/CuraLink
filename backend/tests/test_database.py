"""Phase 1: which database is used, how the schema is set up, and what the debug route says."""
import os
import threading

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from backend.app import database, db_setup
from backend.app.database import Base, engine
from backend.app.main import app
from backend.tests.helpers import as_staff

client = TestClient(app, headers=as_staff())
postgres_only = pytest.mark.skipif(engine.dialect.name != "postgresql", reason="needs TEST_DATABASE_URL")


# --- which URL is used -------------------------------------------------------

def test_database_url_is_honoured_on_vercel():
    url = database.resolve_database_url({"VERCEL": "1", "DATABASE_URL": "postgresql://u:p@host.example:6543/postgres"})
    assert url.startswith("postgresql://u:p@host.example:6543/postgres")


def test_vercel_without_database_url_uses_temporary_sqlite():
    assert database.resolve_database_url({"VERCEL": "1"}) == "sqlite:////tmp/mediflow.db"
    assert database.resolve_database_url({}) == "sqlite:///./mediflow.db"


@pytest.mark.parametrize("pasted", [
    "postgres://u:p@host.example:6543/postgres",
    '  "postgresql://u:p@host.example:6543/postgres"  ',
    "postgresql://u:p@host.example:6543/postgres?pgbouncer=true&connection_limit=1",
])
def test_pasted_connection_strings_are_normalised(pasted):
    assert database.normalize_database_url(pasted) == "postgresql://u:p@host.example:6543/postgres"


def test_supabase_hosts_require_ssl():
    url = database.normalize_database_url("postgresql://u:p@aws-0-x.pooler.supabase.com:6543/postgres")
    assert url.endswith("?sslmode=require")
    kept = database.normalize_database_url("postgresql://u:p@db.x.supabase.co:5432/postgres?sslmode=verify-full")
    assert kept.endswith("?sslmode=verify-full")


def test_password_with_special_characters_survives():
    url = "postgresql://u:p%40ss%23word@host.example:6543/postgres"
    assert database.normalize_database_url(url) == url


def test_postgres_engine_keeps_no_connections_between_requests():
    made = database.make_engine("postgresql://u:p@127.0.0.1:1/x")
    assert isinstance(made.pool, NullPool)


def test_options_the_driver_does_not_know_are_dropped():
    url = database.normalize_database_url(
        "postgresql://u:p@host.example:6543/postgres?sslmode=require&supa=base-pooler.x&pgbouncer=true")
    assert url == "postgresql://u:p@host.example:6543/postgres?sslmode=require"


# --- the database is down ----------------------------------------------------

@pytest.fixture
def dead_database():
    dead = sessionmaker(bind=database.make_engine("postgresql://u:p@127.0.0.1:1/x"))

    def get_dead_db():
        db = dead()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[database.get_db] = get_dead_db
    yield
    app.dependency_overrides.pop(database.get_db)


def test_red_flag_is_still_answered_when_the_database_is_down(dead_database):
    reply = client.post("/api/v1/appointments/book-agent",
                        json={"patient_id": 1, "message": "crushing chest pain"})
    assert reply.status_code == 200
    assert reply.json()["escalated"] is True and "112" in reply.json()["message"]


def test_database_down_is_503_with_a_plain_message(dead_database):
    reply = client.get("/api/v1/appointments/departments")
    assert reply.status_code == 503
    assert "reception" in reply.json()["detail"]


def test_failed_setup_is_reported_and_tried_again(monkeypatch):
    import backend.app.main as main
    real = main.init_database
    attempts = []

    def flaky(bound_engine):
        attempts.append(1)
        if len(attempts) <= 1:
            raise OperationalError("connect", {}, Exception("down"))
        real(bound_engine)

    monkeypatch.setattr(main, "init_database", flaky)
    monkeypatch.setattr(main, "IS_SEEDED", False)
    first = client.get("/api/v1/debug").json()
    assert first == {"success": False, "database": engine.dialect.name, "error": "OperationalError"}
    assert client.get("/api/v1/debug").json()["success"] is True


# --- schema set-up on Postgres -----------------------------------------------

@pytest.fixture
def empty_database():
    """A blank schema for one test; the demo data is put back afterwards."""
    import backend.app.main as main
    Base.metadata.drop_all(engine)
    db_setup.init_database(engine)
    yield main
    Base.metadata.drop_all(engine)
    db_setup.init_database(engine)
    main.seed_database()


def _tables_without_rls():
    with engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'curalink' AND c.relkind = 'r' AND NOT c.relrowsecurity"
        )).all()
    return [r[0] for r in rows]


@postgres_only
def test_every_table_has_row_level_security():
    db_setup.init_database(engine)
    assert _tables_without_rls() == []


@postgres_only
def test_public_api_role_reads_nothing():
    client.get("/")  # seed
    with engine.begin() as conn:
        conn.execute(text("DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='anon') "
                          "THEN CREATE ROLE anon NOLOGIN; END IF; END $$"))
        conn.execute(text("GRANT USAGE ON SCHEMA curalink TO anon"))
        conn.execute(text("GRANT SELECT ON ALL TABLES IN SCHEMA curalink TO anon"))
        conn.execute(text("ALTER TABLE curalink.patients DISABLE ROW LEVEL SECURITY"))
    db_setup.init_database(engine)  # secures the table that lost protection
    for table in Base.metadata.tables:
        with engine.connect() as conn:
            conn.execute(text("SET ROLE anon"))
            try:
                assert conn.execute(text(f'SELECT count(*) FROM {table}')).scalar() == 0, table
            except Exception as exc:  # permission denied is just as good
                assert "permission denied" in str(exc), table


@postgres_only
def test_new_staff_roles_are_added_to_an_old_enum():
    with engine.begin() as conn:
        conn.execute(text("CREATE TYPE role_probe AS ENUM ('doctor')"))
    try:
        with engine.begin() as conn:
            db_setup.add_missing_enum_values(conn, {"role_probe": ["doctor", "trauma", "blood_bank"]})
        with engine.connect() as conn:
            labels = [r[0] for r in conn.execute(text(
                "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = 'role_probe' ORDER BY enumsortorder"))]
        assert labels == ["doctor", "trauma", "blood_bank"]
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TYPE role_probe"))


@postgres_only
def test_two_cold_starts_seed_once(empty_database):
    main = empty_database
    errors = []

    def seed():
        try:
            main.seed_database()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=seed) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    with engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM curalink.patients")).scalar() == 11
        assert conn.execute(text("SELECT count(*) FROM curalink.appointments")).scalar() == 35


@postgres_only
def test_a_failed_first_seed_does_not_leave_ids_starting_late(empty_database):
    with engine.begin() as conn:  # a rolled-back insert still uses up numbers
        for name in ("patients", "staff", "doctors", "hospital_departments"):
            conn.execute(text(f"SELECT setval('curalink.{name}_id_seq', 500)"))
    empty_database.seed_database()
    with engine.connect() as conn:
        for name in ("patients", "staff", "doctors", "hospital_departments"):
            assert conn.execute(text(f"SELECT min(id) FROM curalink.{name}")).scalar() == 1, name


@postgres_only
def test_old_tables_from_another_version_do_not_break_start_up(empty_database):
    Base.metadata.drop_all(engine)
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE public.patients (id uuid PRIMARY KEY, full_name text)"))
        conn.execute(text("CREATE TYPE public.staffrole AS ENUM ('doctor')"))
    try:
        db_setup.init_database(engine)
        empty_database.seed_database()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM curalink.patients")).scalar() == 11
            assert conn.execute(text("SELECT count(*) FROM public.patients")).scalar() == 0
    finally:
        with engine.begin() as conn:
            conn.execute(text("DROP TABLE public.patients"))
            conn.execute(text("DROP TYPE public.staffrole"))


@postgres_only
def test_input_the_database_rejects_is_a_400_not_a_500():
    case = client.post("/api/v1/emergency/cases", json={
        "patient_id": 999999, "chief_complaint": "x", "severity_level": "High"})
    assert case.status_code == 400, case.text
    chat = client.post("/api/v1/appointments/book-agent", json={"patient_id": 1, "message": "hello\u0000there"})
    assert chat.status_code == 200, chat.text



# --- the debug route ---------------------------------------------------------

def test_debug_route_names_the_database_and_hides_details():
    body = client.get("/api/v1/debug").json()
    assert body["success"] is True
    assert body["database"] == engine.dialect.name
    assert body["persistent"] is (engine.dialect.name != "sqlite")
    assert "traceback" not in body and "error_on_import" not in body


def test_debug_route_reports_a_failure_without_the_error_text(monkeypatch):
    import backend.app.main as main

    def broken():
        raise RuntimeError("password authentication failed for user postgres.abcdef")

    monkeypatch.setattr(main, "SessionLocal", broken)
    body = client.get("/api/v1/debug").json()
    assert body == {"success": False, "database": engine.dialect.name, "error": "RuntimeError"}
