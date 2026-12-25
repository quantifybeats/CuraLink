"""Findings from the final review: resus bays, repeat alerts, drills and the SOS button."""
import datetime
import threading

import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.app.swarm import tools
from backend.tests.helpers import as_patient, as_staff, chat, forget_conversations

client = TestClient(app)
ME = OTHER = None


def db_do(work):
    db = SessionLocal()
    try:
        return work(db)
    finally:
        db.close()


def _patient(db, number):
    patient = db.query(models.Patient).filter_by(medical_record_number=number).first()
    if not patient:
        patient = models.Patient(first_name=number.title(), last_name="Bay", phone_number="5550008888",
                                 medical_record_number=number, date_of_birth=datetime.date(1990, 1, 1))
        db.add(patient)
        db.commit()
    return patient.id


@pytest.fixture(autouse=True)
def clean(llm):
    global ME, OTHER
    client.get("/")
    client.headers.pop("Authorization", None)
    llm.off()

    def reset(db):
        for model in (models.Approval, models.AgentTask, models.EmergencyCase, models.PatientJourney):
            db.query(model).delete()
        db.query(models.ResuscitationBay).update({"status": "Occupied", "patient_name": "Someone Else"})
        db.commit()
        return _patient(db, "BAY-ONE"), _patient(db, "BAY-TWO")

    ME, OTHER = db_do(reset)
    forget_conversations()


def free_bays(count):
    def work(db):
        bays = db.query(models.ResuscitationBay).order_by(models.ResuscitationBay.id).limit(count).all()
        assert len(bays) == count
        for bay in bays:
            bay.status, bay.patient_name = "Available", None
        db.commit()
        return [b.id for b in bays]
    return db_do(work)


def held_by(name):
    return db_do(lambda db: db.query(models.ResuscitationBay).filter_by(patient_name=name).count())


def cases(patient_id):
    return db_do(lambda db: db.query(models.EmergencyCase).filter_by(patient_id=patient_id).all())


def sos(patient_id, symptoms, headers=None):
    return client.post("/api/v1/emergency/sos", json={"patient_id": patient_id, "symptoms": symptoms},
                       headers=headers if headers is not None else as_patient(patient_id))


def test_two_emergencies_at_once_never_share_a_bay():
    for _ in range(25):
        free_bays(2)
        together, taken = threading.Barrier(2), []

        def claim(name):
            db = SessionLocal()
            try:
                together.wait()
                bay = tools.assign_bay(db, patient_name=name)
                taken.append(bay.id if bay else None)
            finally:
                db.close()

        threads = [threading.Thread(target=claim, args=(name,)) for name in ("A", "B")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(taken) == 2 and len(set(taken)) == 2, taken


def test_a_second_message_joins_the_open_case():
    free_bays(2)
    client.headers.update(as_patient(ME))
    assert chat(client, "I have crushing chest pain", ME)["escalated"]
    assert chat(client, "my chest pain is still there", ME)["escalated"]
    assert len(cases(ME)) == 1
    assert "still there" in cases(ME)[0].chief_complaint
    assert held_by("Bay-One Bay") == 1
    assert sos(OTHER, "he is unconscious").status_code == 200
    assert held_by("Bay-Two Bay") == 1


def test_new_bleeding_in_an_open_case_still_reaches_the_blood_bank():
    free_bays(1)
    sos(ME, "crushing chest pain")
    sos(ME, "now bleeding heavily")
    sos(ME, "still bleeding heavily")
    assert len(cases(ME)) == 1
    assert db_do(lambda db: db.query(models.Approval).filter_by(patient_id=ME).count()) == 1


def test_a_real_emergency_takes_the_bay_from_a_drill():
    free_bays(1)
    assert client.post("/api/v1/swarm/drill", headers=as_staff("nurse")).status_code == 200
    assert held_by("Drill Patient") == 1
    sos(ME, "crushing chest pain")
    assert held_by("Bay-One Bay") == 1 and held_by("Drill Patient") == 0


def test_a_drill_never_takes_a_bay_from_a_patient():
    free_bays(1)
    sos(ME, "crushing chest pain")
    client.post("/api/v1/swarm/drill", headers=as_staff("nurse"))
    assert held_by("Bay-One Bay") == 1 and held_by("Drill Patient") == 0


def test_freeing_the_bay_closes_the_case_and_the_flag():
    bay_id = free_bays(1)[0]
    sos(ME, "crushing chest pain")
    assert client.post(f"/api/v1/trauma/bays/{bay_id}/release", headers=as_staff("nurse")).status_code == 200
    assert [c.status for c in cases(ME)] == ["stabilized"]
    assert db_do(lambda db: db.query(models.PatientJourney).filter_by(patient_id=ME).one().emergency_status) is False
    free_bays(1)
    sos(ME, "crushing chest pain again")
    assert len(cases(ME)) == 2


def test_sos_without_a_working_sign_in_still_says_call_112():
    for headers in ({}, {"Authorization": "Bearer expired"}):
        reply = sos(ME, "crushing chest pain", headers=headers)
        assert reply.status_code == 200
        assert "112" in reply.json()["message"] and "alerted" not in reply.json()["message"]
    assert cases(ME) == []


def test_sos_for_somebody_else_is_refused():
    assert sos(OTHER, "chest pain", headers=as_patient(ME)).status_code == 403
