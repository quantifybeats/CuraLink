"""Findings from the final review: booking, walk-ins and doctor delay."""
import datetime

import pytest
from fastapi.testclient import TestClient

from backend.app.agents import rescheduling_agent
from backend.app.clock import hospital_now
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.app.scheduling import slots
from backend.app.scheduling.when import parse_when
from backend.app.swarm import chat as swarm_chat
from backend.tests.helpers import (
    as_patient, as_staff, chat, close_open_cases, forget_conversations,
)

client = TestClient(app, raise_server_exceptions=False)


def db_do(work):
    db = SessionLocal()
    try:
        return work(db)
    finally:
        db.close()


@pytest.fixture(autouse=True)
def fresh(llm):
    client.get("/")
    client.headers.pop("Authorization", None)
    llm.off()
    forget_conversations()
    close_open_cases()


def new_patient():
    def work(db):
        number = db.query(models.Patient).count() + 1
        patient = models.Patient(first_name="Book", last_name=f"Case{number}", phone_number="5550007777",
                                 medical_record_number=f"MRN-BOOK{number}", date_of_birth=datetime.date(1990, 1, 1))
        db.add(patient)
        db.commit()
        return patient.id
    return db_do(work)


def new_doctor():
    """A doctor nobody else books, so the times in a test are known."""
    def work(db):
        number = db.query(models.Doctor).count() + 1
        department = db.query(models.HospitalDepartment).filter_by(name="Dermatology").one()
        doctor = models.Doctor(first_name="Test", last_name=f"Doc{number}", email=f"doc{number}@test.example",
                               department_id=department.id, specialty="Dermatology")
        db.add(doctor)
        db.commit()
        return doctor.id, department.id
    return db_do(work)


def tomorrow(hour, minute=0):
    return datetime.datetime.combine(hospital_now().date() + datetime.timedelta(days=1), datetime.time(hour, minute))


def visit(doctor_id, department_id, start, patient_id=None):
    def work(db):
        row = models.Appointment(patient_id=patient_id or 1, doctor_id=doctor_id, department_id=department_id,
                                 start_time=start, end_time=start + slots.SLOT,
                                 status=models.AppointmentStatus.scheduled)
        db.add(row)
        db.commit()
        return row.id
    return db_do(work)


def starts(ids):
    return db_do(lambda db: [db.get(models.Appointment, i).start_time for i in ids])


def visits_of(patient_id):
    return db_do(lambda db: db.query(models.Appointment).filter_by(patient_id=patient_id).count())


def walk_in(name, doctor, complaint="sore throat", headers=None):
    doctor_id, department_id = doctor
    return client.post("/api/v1/appointments/walk-in", headers=headers or as_staff("receptionist"), json={
        "name": name, "phone": "5550006666", "doctor_id": doctor_id, "department_id": department_id,
        "complaint": complaint})


# --- walk-ins ---------------------------------------------------------------

def test_two_walk_ins_for_one_doctor_both_get_a_token():
    doctor = new_doctor()
    first, second = walk_in("Asha Rao", doctor), walk_in("Ravi Kumar", doctor)
    assert first.status_code == 200, first.text
    assert second.status_code == 200, second.text
    ids = {first.json()["patient_id"], second.json()["patient_id"]}
    assert len(ids) == 2 and 1 not in ids
    assert first.json()["position"] and second.json()["position"]


def test_a_walk_in_with_chest_pain_alerts_staff_about_that_person():
    reply = walk_in("Meena Iyer", new_doctor(), complaint="chest pain")
    assert reply.status_code == 409 and "112" in reply.json()["detail"]
    case = db_do(lambda db: db.query(models.EmergencyCase).order_by(models.EmergencyCase.id.desc()).first())
    name = db_do(lambda db: db.get(models.Patient, case.patient_id).first_name)
    assert name == "Meena"


def test_patients_cannot_register_walk_ins():
    assert walk_in("Some One", new_doctor(), headers=as_patient(2)).status_code == 403


# --- doctor delay -------------------------------------------------------------

@pytest.fixture
def delay_day(monkeypatch):
    """A delay only moves today's visits, so these tests make 'today' the day the visits are on."""
    monkeypatch.setattr(rescheduling_agent, "hospital_now", lambda: tomorrow(8, 0))


def test_back_to_back_visits_can_all_be_delayed(delay_day):
    doctor_id, department_id = new_doctor()
    ids = [visit(doctor_id, department_id, tomorrow(9, 0)), visit(doctor_id, department_id, tomorrow(9, 30))]
    reply = client.post("/api/v1/appointments/doctor-delay", headers=as_staff("receptionist"),
                        params={"doctor_id": doctor_id, "delay_minutes": 30})
    assert reply.status_code == 200, reply.text
    assert starts(ids) == [tomorrow(9, 30), tomorrow(10, 0)]
    assert [r["appointment_id"] for r in reply.json()["rescheduled_appointments"]] == ids


def test_a_delay_leaves_later_days_alone(delay_day):
    doctor_id, department_id = new_doctor()
    day_after = tomorrow(9, 0) + datetime.timedelta(days=1)
    ids = [visit(doctor_id, department_id, tomorrow(9, 0)), visit(doctor_id, department_id, day_after)]
    reply = client.post("/api/v1/appointments/doctor-delay", headers=as_staff("receptionist"),
                        params={"doctor_id": doctor_id, "delay_minutes": 30})
    assert reply.status_code == 200, reply.text
    assert starts(ids) == [tomorrow(9, 30), day_after]


@pytest.mark.parametrize("minutes", [0, -30, 241, 100000])
def test_a_delay_must_be_between_1_and_240_minutes(minutes):
    doctor_id, _ = new_doctor()
    reply = client.post("/api/v1/appointments/doctor-delay", headers=as_staff("receptionist"),
                        params={"doctor_id": doctor_id, "delay_minutes": minutes})
    assert reply.status_code == 422


def test_a_delay_that_runs_into_a_finished_visit_is_refused_cleanly(delay_day):
    doctor_id, department_id = new_doctor()
    ids = [visit(doctor_id, department_id, tomorrow(9, 0)), visit(doctor_id, department_id, tomorrow(9, 30))]
    db_do(lambda db: (setattr(db.get(models.Appointment, ids[1]), "status", models.AppointmentStatus.completed),
                      db.commit()))
    reply = client.post("/api/v1/appointments/doctor-delay", headers=as_staff("receptionist"),
                        params={"doctor_id": doctor_id, "delay_minutes": 30})
    assert reply.status_code == 409
    assert starts(ids) == [tomorrow(9, 0), tomorrow(9, 30)]


# --- overlapping times --------------------------------------------------------

def test_times_that_overlap_a_moved_visit_are_not_offered_or_booked():
    doctor_id, department_id = new_doctor()
    visit(doctor_id, department_id, tomorrow(9, 15))
    visit(doctor_id, department_id, tomorrow(9, 45))
    now = hospital_now()

    def work(db):
        found = slots.find_slots(db, department_id, parse_when("tomorrow", now), now, doctor_id=doctor_id)
        assert found[0].start == tomorrow(10, 30), [s.start for s in found]
        stale = slots.Slot(doctor_id, "Dr. Test", department_id, "Dermatology", tomorrow(10, 0))
        with pytest.raises(slots.SlotTaken):
            slots.book(db, 2, stale, "rash")

    db_do(work)


# --- chat ----------------------------------------------------------------------

def test_a_crash_after_booking_does_not_book_twice(monkeypatch):
    me = new_patient()
    client.headers.update(as_patient(me))
    assert chat(client, "book a dermatologist tomorrow", me)["slots"]

    def boom(*args, **kwargs):
        raise RuntimeError("the request died here")

    monkeypatch.setattr(swarm_chat._Turn, "announce", boom)
    failed = client.post("/api/v1/appointments/book-agent", json={"patient_id": me, "message": "1"})
    assert failed.status_code == 500
    monkeypatch.undo()
    again = chat(client, "1", me)
    assert again["appointment_id"] and visits_of(me) == 1


def test_yes_to_several_times_asks_which_one():
    me = new_patient()
    client.headers.update(as_patient(me))
    assert len(chat(client, "book a dermatologist tomorrow", me)["slots"]) == 3
    reply = chat(client, "yes", me)
    assert "1, 2 or 3" in reply["message"] and reply["awaiting"] == "confirm"
    assert visits_of(me) == 0
    assert chat(client, "2", me)["appointment_id"]


def test_giving_only_a_time_keeps_the_department():
    me = new_patient()
    client.headers.update(as_patient(me))
    chat(client, "book a dermatologist tomorrow", me)
    reply = chat(client, "9 am", me)
    assert {s["specialty"] for s in reply["slots"]} == {"Dermatology"}
