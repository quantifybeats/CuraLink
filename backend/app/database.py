"""Which database the app uses, and how it connects."""
import logging
import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

load_dotenv()

logger = logging.getLogger(__name__)

LOCAL_SQLITE = "sqlite:///./mediflow.db"
VERCEL_SQLITE = "sqlite:////tmp/mediflow.db"  # wiped whenever Vercel recycles the server
CONNECT_TIMEOUT_SECONDS = 8

# Settings some dashboards add to the connection string that the Postgres driver rejects.
_UNSUPPORTED_PARAMS = {"pgbouncer", "connection_limit", "pool_timeout", "schema"}


def normalize_database_url(url: str) -> str:
    """Tidy a pasted connection string without touching the user name or password."""
    url = url.strip().strip("\"'").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if not url.startswith("postgresql"):
        return url
    base, _, query = url.partition("?")
    params = [p for p in query.split("&") if p and p.split("=")[0] not in _UNSUPPORTED_PARAMS]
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


def on_database_unreachable(error: Exception) -> str:
    """Decide what happens when the real database cannot be reached at start-up.

    Return another database URL to carry on with, or raise to stop.
    """
    # TODO(human): stop (current behaviour), or carry on with temporary storage (VERCEL_SQLITE)?
    raise error


def connect_engine(url: str):
    """Build the engine, checking that a remote database actually answers."""
    if url.startswith("sqlite"):
        return make_engine(url)
    try:
        engine = make_engine(url)
        with engine.connect():
            pass
        return engine
    except Exception as error:
        # Only the error type: the message can contain the user name and host.
        logger.error("Database unreachable: %s", type(error).__name__)
        return make_engine(on_database_unreachable(error))


DATABASE_URL = resolve_database_url(os.environ)
engine = connect_engine(DATABASE_URL)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
