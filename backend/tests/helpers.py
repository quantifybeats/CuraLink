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
