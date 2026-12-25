"""Delete everything and put the demo data back.

    python -m backend.tools.reset_demo --yes

Uses DATABASE_URL if it is set, otherwise asks for the connection string.
"""
import getpass
import os
import sys


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--yes" not in argv:
        print("This DELETES ALL data in the app\'s tables. Run again with --yes to do it.")
        return 2

    if not os.getenv("DATABASE_URL"):
        os.environ["DATABASE_URL"] = getpass.getpass("Database connection string (hidden): ").strip()
    if not os.getenv("DATABASE_URL"):
        print("No connection string given; nothing was changed.")
        return 1

    # Imported after DATABASE_URL is set: these read it on import.
    from backend.app.database import Base, engine
    from backend.app.db_setup import init_database

    if os.environ["DATABASE_URL"].strip().startswith("postgres") and engine.dialect.name != "postgresql":
        print("Could not reach that database; nothing was changed.")
        return 1

    import backend.app.main as app_module

    # Load and reach everything needed to restore BEFORE deleting anything.
    if not hasattr(app_module, "seed_database"):
        print("The app could not be loaded; nothing was changed.")
        return 1
    try:
        with engine.connect():
            pass
    except Exception as error:
        print(f"Could not reach that database ({type(error).__name__}); nothing was changed.")
        return 1

    print(f"Resetting the {engine.dialect.name} database at {engine.url.host or 'a local file'}...")
    Base.metadata.drop_all(engine)
    init_database(engine)
    app_module.seed_database()
    print("Done: demo data restored.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
