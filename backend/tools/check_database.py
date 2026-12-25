"""Read-only check of a database before (and after) deploying.

    python -m backend.tools.check_database

It asks for the connection string without showing it, changes nothing, and never
prints the user name or password. Optionally it also checks that Supabase's
publishable key can read none of the app's tables.
"""
import getpass
import json
import os
import sys
import urllib.error
import urllib.request

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.pool import NullPool

_PLACEHOLDERS = ("@hostname:port", "user:pass@", "[YOUR-PASSWORD]")


def _app_database():
    """The app's database module, imported without connecting it to anything."""
    os.environ["DATABASE_URL"] = "sqlite://"
    from backend.app import database
    from backend.app.models import models  # noqa: F401  (registers the tables)
    return database


def describe(url: str) -> str:
    if any(mark in url for mark in _PLACEHOLDERS):
        return "This is still the placeholder text, not a real connection string."
    if url.startswith("sqlite"):
        return "SQLite file (data is lost when a Vercel server restarts)."
    host_port = url.split("://", 1)[-1].rsplit("@", 1)[-1].split("/")[0].split("?")[0]
    if host_port.endswith(":6543"):
        note = "Supabase transaction pooler port: correct for Vercel."
    else:
        note = "Not the transaction pooler. Vercel needs Supabase\'s Transaction pooler string (port 6543)."
    return f"Server: {host_port}. {note}"


def inspect_database(url: str) -> dict:
    """For each table the app owns: does it exist, how many rows, is it protected, what is missing."""
    database = _app_database()
    engine = create_engine(url, poolclass=NullPool)
    report = {}
    with engine.connect() as conn:
        found = inspect(conn)
        schema = database.APP_SCHEMA if engine.dialect.name == "postgresql" else None
        existing = set(found.get_table_names(schema=schema))
        for name, table in sorted((t.name, t) for t in database.Base.metadata.tables.values()):
            if name not in existing:
                report[name] = {"exists": False}
                continue
            columns = {c["name"] for c in found.get_columns(name, schema=schema)}
            row_security = None
            if engine.dialect.name == "postgresql":
                row_security = conn.execute(text(
                    "SELECT c.relrowsecurity FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname = :name"), {"name": name, "schema": schema}).scalar()
            report[name] = {
                "exists": True,
                "rows": conn.execute(text(
                    f'SELECT count(*) FROM "{schema}"."{name}"' if schema else f'SELECT count(*) FROM "{name}"'
                )).scalar(),
                "rls": row_security,
                "missing_columns": sorted(set(table.columns.keys()) - columns),
            }
    return report


# Answers that show the key and address work and the table is closed: permission denied,
# or a table the public API does not know.
_REFUSALS = {"42501", "42P01", "PGRST205"}


def public_verdict(status: int, body: bytes) -> str:
    if status in (401, 403, 404):
        try:
            code = json.loads(body).get("code")
        except (ValueError, AttributeError):
            return "unclear"
        return "blocked" if code in _REFUSALS else "unclear"
    if status == 200:
        try:
            rows = json.loads(body)
        except ValueError:
            return "unclear"
        return "EXPOSED" if rows else "reads nothing"
    return "unclear"


def _ask_public_api(base_url: str, key: str, table: str) -> str:
    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/rest/v1/{table}?select=*&limit=1",
        headers={"apikey": key, "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            return public_verdict(response.status, response.read())
    except urllib.error.HTTPError as error:
        return public_verdict(error.code, error.read())


def main() -> int:
    url = (os.getenv("CHECK_DATABASE_URL") or getpass.getpass("Database connection string (hidden): ")).strip()
    description = describe(url)
    print(description)
    if not url or "placeholder" in description:
        return 1
    try:
        report = inspect_database(_app_database().normalize_database_url(url))
    except Exception as error:
        print(f"Could not connect: {type(error).__name__}. Check the password, host and port.")
        return 1

    problems = 0
    for table, info in report.items():
        if not info["exists"]:
            print(f"  {table}: not created yet")
            continue
        notes = [f"{info['rows']} rows"]
        if info["rls"] is False:
            notes.append("row level security OFF")
            problems += 1
        if info["missing_columns"]:
            notes.append("missing columns: " + ", ".join(info["missing_columns"]))
            problems += 1
        print(f"  {table}: " + "; ".join(notes))

    base_url = input("Supabase project URL to test the publishable key (Enter to skip): ").strip()
    if base_url:
        key = getpass.getpass("Publishable key (hidden): ").strip()
        # Every name, existing or not: tables left in "public" by an older version matter too.
        for table in report:
            verdict = _ask_public_api(base_url, key, table)
            problems += verdict in ("EXPOSED", "unclear")
            print(f"  public key on {table}: {verdict}")

    print("All checks passed." if not problems else f"{problems} problem(s) found.")
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())
