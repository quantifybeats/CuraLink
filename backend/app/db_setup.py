"""Create and secure the schema, and seed it safely when several servers start at once."""
import logging
from contextlib import contextmanager

from sqlalchemy import Enum, text
from sqlalchemy.orm import Session

from backend.app.database import Base, SessionLocal
from backend.app.models import models  # noqa: F401  (registers the tables on Base)

logger = logging.getLogger(__name__)

_SETUP_LOCK = 4_201_126  # any fixed number; only has to be the same in every server
_PUBLIC_API_ROLES = ("anon", "authenticated")  # what Supabase's publishable key logs in as


def _lock(conn) -> None:
    """Make other servers wait. Released when the transaction ends, so it works with a pooler."""
    conn.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _SETUP_LOCK})


def _enum_labels() -> dict:
    return {
        column.type.name: list(column.type.enums)
        for table in Base.metadata.tables.values()
        for column in table.columns
        if isinstance(column.type, Enum)
    }


def add_missing_enum_values(conn, wanted: dict) -> None:
    """A database made by an older version lacks newer choices, e.g. the trauma staff role."""
    for type_name, labels in wanted.items():
        existing = {row[0] for row in conn.execute(text(
            "SELECT e.enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid WHERE t.typname = :name"
        ), {"name": type_name})}
        if not existing:
            continue  # the type does not exist yet; create_all will make it complete
        for label in labels:
            if label not in existing:
                conn.execute(text(f'ALTER TYPE "{type_name}" ADD VALUE IF NOT EXISTS \'{label}\''))


def secure_tables(conn) -> None:
    """Turn on row level security, with no policies: the publishable key can read and write nothing.

    The app itself connects as the table owner, which row level security does not restrict.
    """
    unprotected = {row[0] for row in conn.execute(text(
        "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = current_schema() AND c.relkind = 'r' AND NOT c.relrowsecurity"
    ))}
    roles = [r[0] for r in conn.execute(text("SELECT rolname FROM pg_roles")) if r[0] in _PUBLIC_API_ROLES]
    # Only tables this app owns, and only when needed: ALTER TABLE blocks other queries.
    for name in sorted(unprotected & set(Base.metadata.tables)):
        conn.execute(text(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY'))
        for role in roles:
            conn.execute(text(f'REVOKE ALL ON TABLE "{name}" FROM "{role}"'))


def add_missing_indexes(engine) -> None:
    """create_all skips new indexes on tables that already exist."""
    for table in Base.metadata.sorted_tables:
        for index in table.indexes:
            try:
                index.create(bind=engine, checkfirst=True)
            except Exception as error:  # e.g. old rows already break a unique rule
                logger.error("Could not create index %s: %s", index.name, type(error).__name__)


def init_database(engine) -> None:
    if engine.dialect.name != "postgresql":
        Base.metadata.create_all(bind=engine)
        add_missing_indexes(engine)
        return
    with engine.begin() as conn:
        _lock(conn)
        add_missing_enum_values(conn, _enum_labels())
        Base.metadata.create_all(bind=conn)
        secure_tables(conn)
    add_missing_indexes(engine)


@contextmanager
def seed_session(engine):
    """A session for seeding. On Postgres it is one locked transaction: all of the demo data or none."""
    if engine.dialect.name != "postgresql":
        session = SessionLocal()
        try:
            yield session
        finally:
            session.close()
        return
    with engine.connect() as conn:
        with conn.begin():
            _lock(conn)
            # Each commit() inside only releases a savepoint; the real commit is when this block ends.
            session = Session(bind=conn, autoflush=False, join_transaction_mode="create_savepoint")
            try:
                yield session
                session.commit()
            finally:
                session.close()
