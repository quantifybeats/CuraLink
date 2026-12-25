"""Which database the app uses, and how it connects."""
import os

from dotenv import load_dotenv
from sqlalchemy import MetaData, create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

load_dotenv()


LOCAL_SQLITE = "sqlite:///./mediflow.db"
VERCEL_SQLITE = "sqlite:////tmp/mediflow.db"  # wiped whenever Vercel recycles the server
CONNECT_TIMEOUT_SECONDS = 8

# Settings some dashboards add to the connection string that the Postgres driver rejects.
# Only options the Postgres driver understands. Hosting tools add others (pgbouncer, supa).
_DRIVER_PARAMS = {
    "sslmode", "sslrootcert", "sslcert", "sslkey", "connect_timeout", "application_name", "options",
    "channel_binding", "gssencmode", "target_session_attrs", "keepalives", "keepalives_idle",
    "keepalives_interval", "keepalives_count",
}


def normalize_database_url(url: str) -> str:
    """Tidy a pasted connection string without touching the user name or password."""
    url = url.strip().strip("\"'").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if not url.startswith("postgresql"):
        return url
    base, _, query = url.partition("?")
    params = [p for p in query.split("&") if p and p.split("=")[0] in _DRIVER_PARAMS]
    host = base.rsplit("@", 1)[-1].split("/")[0].split(":")[0]
    if host.endswith((".supabase.com", ".supabase.co")) and not any(p.startswith("sslmode=") for p in params):
        params.append("sslmode=require")
    return base + ("?" + "&".join(params) if params else "")


def resolve_database_url(env) -> str:
    url = (env.get("DATABASE_URL") or "").strip()
    if url:
        return normalize_database_url(url)
    return VERCEL_SQLITE if env.get("VERCEL") else LOCAL_SQLITE


def make_engine(url: str):
    if url.startswith("sqlite"):
        return create_engine(url, connect_args={"check_same_thread": False})
    # Serverless: keep no connections of our own, Supabase's transaction pooler does the pooling.
    return create_engine(url, poolclass=NullPool, connect_args={"connect_timeout": CONNECT_TIMEOUT_SECONDS})


DATABASE_URL = resolve_database_url(os.environ)
# Nothing connects here: a database that is down must not stop the app starting.
engine = make_engine(DATABASE_URL)

# The app's tables have their own Postgres schema, so tables an earlier version or a
# migration left in "public" cannot get in the way, and Supabase's public API cannot see them.
APP_SCHEMA = os.getenv("DB_SCHEMA") or "curalink"

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base(
    metadata=MetaData(schema=APP_SCHEMA if engine.dialect.name == "postgresql" else None))


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
