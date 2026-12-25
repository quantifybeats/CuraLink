"""Shared helpers for tests."""
from backend.app.database import SessionLocal
from backend.app.models.models import Appointment, ChatSession

CHAT = "/api/v1/appointments/book-agent"


def chat(client, message, patient_id=1, **extra):
    response = client.post(CHAT, json={"patient_id": patient_id, "message": message, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def book(client, message, patient_id=1, choice="1"):
    """Ask for a visit, then accept one of the offered times."""
    offer = chat(client, message, patient_id)
    assert offer["slots"], offer["message"]
    return chat(client, choice, patient_id)


def forget_conversations():
    db = SessionLocal()
    try:
        db.query(ChatSession).delete()
        db.commit()
    finally:
        db.close()


def appointment_count():
    db = SessionLocal()
    try:
        return db.query(Appointment).count()
    finally:
        db.close()


def token(sub, role, session_type) -> dict:
    """Headers for a signed-in caller."""
    from backend.app.auth.security import create_access_token
    value = create_access_token({"sub": str(sub), "role": role, "session_type": session_type})
    return {"Authorization": f"Bearer {value}"}


def as_staff(role="admin") -> dict:
    return token(1, role, "hospital")


def as_patient(patient_id) -> dict:
    return token(patient_id, "patient", "patient")


def close_open_cases():
    """A patient with a running emergency case gets no second one, so start a test with none."""
    from backend.app.models.models import EmergencyCase
    db = SessionLocal()
    try:
        db.query(EmergencyCase).filter_by(status="active").update({"status": "stabilized"})
        db.commit()
    finally:
        db.close()
