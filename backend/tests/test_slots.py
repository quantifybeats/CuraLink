"""Slot engine: what the patient's words mean, and which times are really free."""
import datetime as dt

import pytest

from backend.app.database import SessionLocal
from backend.app.models.models import Appointment, Doctor, HospitalDepartment
from backend.app.scheduling import slots
from backend.app.scheduling.when import parse_when

FRIDAY = dt.datetime(2027, 1, 8, 10, 10)  # a Friday, mid-morning


@pytest.mark.parametrize("text,first,last,start,end", [
    ("today", "2027-01-08", "2027-01-08", 9, 18),
    ("tomorrow morning", "2027-01-09", "2027-01-09", 9, 12),
    ("day after tomorrow", "2027-01-10", "2027-01-10", 9, 18),
    ("next tuesday evening", "2027-01-12", "2027-01-12", 16, 18),
    ("on friday afternoon", "2027-01-15", "2027-01-15", 12, 17),
    ("2027-01-20", "2027-01-20", "2027-01-20", 9, 18),
    ("on 20 january", "2027-01-20", "2027-01-20", 9, 18),
    ("Jan 20th", "2027-01-20", "2027-01-20", 9, 18),
    ("next week", "2027-01-11", "2027-01-17", 9, 18),
    ("at 3pm tomorrow", "2027-01-09", "2027-01-09", 15, 18),
    ("as soon as possible", "2027-01-08", "2027-01-22", 9, 18),
])
def test_parse_when(text, first, last, start, end):
    window = parse_when(text, FRIDAY)
    assert (window.first_day.isoformat(), window.last_day.isoformat()) == (first, last)
    assert (window.start_hour, window.end_hour) == (start, end)


def _db_and_department(name="Dermatology"):
    from fastapi.testclient import TestClient
    from backend.app.main import app
    TestClient(app).get("/")
    db = SessionLocal()
    return db, db.query(HospitalDepartment).filter_by(name=name).one()


def test_slots_are_in_clinic_hours_in_the_future_and_skip_lunch():
    db, dept = _db_and_department()
    try:
        found = slots.find_slots(db, dept.id, parse_when("today", FRIDAY), FRIDAY, limit=100)
        times = {(s.start.hour, s.start.minute) for s in found}
        assert min(times) == (10, 30) and max(times) == (17, 30)
        assert (13, 0) not in times and (13, 30) not in times
    finally:
        db.close()


def test_booked_time_is_not_offered_and_cannot_be_booked_twice():
    db, dept = _db_and_department("Cardiology")
    try:
        window = parse_when("2027-02-03 morning", FRIDAY)
        first = slots.find_slots(db, dept.id, window, FRIDAY, limit=1)[0]
        booked = slots.book(db, 1, first, "check-up")
        offered = slots.find_slots(db, dept.id, window, FRIDAY, limit=100)
        assert (first.doctor_id, first.start) not in {(s.doctor_id, s.start) for s in offered}
        with pytest.raises(slots.SlotTaken):
            slots.book(db, 2, first, "check-up")
        assert db.query(Appointment).filter_by(doctor_id=first.doctor_id, start_time=first.start).count() == 1
        slots.cancel(db, booked)
        assert slots.book(db, 2, first, "check-up").id != booked.id  # a cancelled slot is free again
    finally:
        db.close()


def test_offers_spread_over_times_and_doctors():
    db, dept = _db_and_department("General Medicine")
    try:
        found = slots.find_slots(db, dept.id, parse_when("2027-03-01", FRIDAY), FRIDAY, limit=3)
        assert len({s.start for s in found}) == 3
        assert all(s.department == "General Medicine" and s.doctor_name.startswith("Dr. ") for s in found)
    finally:
        db.close()


def test_move_keeps_the_same_appointment():
    db, dept = _db_and_department("Orthopedics")
    try:
        window = parse_when("2027-04-05", FRIDAY)
        a, b = slots.find_slots(db, dept.id, window, FRIDAY, limit=2)
        booked = slots.book(db, 1, a, "knee")
        moved = slots.move(db, booked, b)
        assert (moved.id, moved.start_time, moved.doctor_id) == (booked.id, b.start, b.doctor_id)
    finally:
        db.close()


def test_demo_visit_times_never_double_book():
    times = slots.sample_times([1, 2], FRIDAY, range(1, 3), 60)
    assert len(set(times)) == 60
    for _, start in times:
        assert 9 <= start.hour < 18 and start.hour != 13 and start.minute in (0, 30)
        assert start.date() > FRIDAY.date()
