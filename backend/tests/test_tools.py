"""Phase 1: the database check and demo reset scripts."""
import pytest

from backend.tools import check_database, reset_demo


def test_description_of_a_url_never_includes_the_password():
    text = check_database.describe("postgresql://postgres.ref:S3cret!@aws-0-x.pooler.supabase.com:6543/postgres")
    assert "S3cret" not in text and "postgres.ref" not in text
    assert "aws-0-x.pooler.supabase.com" in text and "transaction pooler" in text


def test_description_warns_about_a_direct_connection():
    text = check_database.describe("postgresql://u:p@db.ref.supabase.co:5432/postgres")
    assert "6543" in text


def test_placeholder_url_is_reported_as_such():
    assert "placeholder" in check_database.describe("postgresql://user:pass@hostname:port/dbname")


def test_check_reports_missing_tables(tmp_path):
    report = check_database.inspect_database(f"sqlite:///{tmp_path}/empty.db")
    assert report["patients"] == {"exists": False}


def test_reset_needs_explicit_confirmation(capsys):
    assert reset_demo.main([]) == 2
    assert "--yes" in capsys.readouterr().out


@pytest.mark.parametrize("status,body,expected", [
    (401, b"", "blocked"),
    (404, b"", "blocked"),
    (200, b"[]", "reads nothing"),
    (200, b'[{"id": 1}]', "EXPOSED"),
    (500, b"oops", "unclear"),
])
def test_verdict_for_the_public_key(status, body, expected):
    assert check_database.public_verdict(status, body) == expected


def test_reset_restores_the_demo_data():
    from backend.app.database import SessionLocal
    from backend.app.models.models import Appointment, TraumaQueue

    db = SessionLocal()
    db.add(TraumaQueue(patient_name="Stray Visitor", triage_level="Red (Immediate)", complaint="x"))
    db.commit()
    db.close()

    assert reset_demo.main(["--yes"]) == 0

    db = SessionLocal()
    try:
        assert db.query(TraumaQueue).filter_by(patient_name="Stray Visitor").count() == 0
        assert db.query(Appointment).count() == 35
    finally:
        db.close()
