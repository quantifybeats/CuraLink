"""Phase 1: dates are worked out in the hospital's time zone, not the server's."""
import datetime

import pytest
from fastapi.testclient import TestClient

from backend.app import clock
from backend.app.main import app

client = TestClient(app)
# 20:00 UTC on Friday 1 January is already Saturday 2 January, 01:30, in India.
LATE_EVENING_UTC = datetime.datetime(2027, 1, 1, 20, 0, tzinfo=datetime.timezone.utc)


@pytest.fixture
def frozen(monkeypatch):
    monkeypatch.setattr(clock, "utc_now", lambda: LATE_EVENING_UTC)
    monkeypatch.delenv("HOSPITAL_TIMEZONE", raising=False)


def test_hospital_time_defaults_to_india(frozen):
    assert clock.hospital_now() == datetime.datetime(2027, 1, 2, 1, 30)


def test_hospital_time_zone_can_be_set(frozen, monkeypatch):
    monkeypatch.setenv("HOSPITAL_TIMEZONE", "Europe/London")
    assert clock.hospital_now() == datetime.datetime(2027, 1, 1, 20, 0)


def test_unknown_time_zone_falls_back_to_india(frozen, monkeypatch):
    monkeypatch.setenv("HOSPITAL_TIMEZONE", "Mars/Olympus")
    assert clock.hospital_now() == datetime.datetime(2027, 1, 2, 1, 30)


def test_tomorrow_means_the_hospitals_tomorrow(frozen, llm):
    llm.off()
    body = client.post("/api/v1/appointments/book-agent",
                       json={"patient_id": 1, "message": "book a dermatologist tomorrow morning"}).json()
    assert body["start_time"].startswith("2027-01-03T09:00")
