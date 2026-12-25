import datetime
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.main import app
from backend.app.database import SessionLocal
from backend.app.models.models import Patient, Staff

client = TestClient(app)

NEW_STAFF = {
    "first_name": "Eve",
    "last_name": "Intruder",
    "role": "admin",
    "password": "hunter2-hunter2",
}

DEMO_STAFF = [
    ("richard@gmail.com", "doctor"),
    ("emily@gmail.com", "nurse"),
    ("scott@gmail.com", "receptionist"),
    ("michael@gmail.com", "pharmacist"),
    ("angela@gmail.com", "admin"),
    ("jessica@gmail.com", "command_center"),
    ("sarah@gmail.com", "trauma"),
    ("bloodbank@gmail.com", "blood_bank"),
    ("marcus@gmail.com", "lab_tech"),
    ("pediatrics@gmail.com", "pediatrics"),
    ("maternity@gmail.com", "maternity"),
]


def _login(email, session_type, password="password123"):
    return client.post("/api/v1/auth/login", json={
        "email": email, "password": password, "session_type": session_type,
    })


def _auth(email, session_type):
    token = _login(email, session_type).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def _new_staff_payload():
    return {**NEW_STAFF, "email": f"eve-{uuid.uuid4().hex[:8]}@example.com"}


def test_register_staff_without_token_is_401():
    response = client.post("/api/v1/auth/register-staff", json=_new_staff_payload())
    assert response.status_code == 401


def test_register_staff_with_patient_token_is_403():
    response = client.post(
        "/api/v1/auth/register-staff",
        json=_new_staff_payload(),
        headers=_auth("john.doe@gmail.com", "patient"),
    )
    assert response.status_code == 403


def test_register_staff_with_admin_token_succeeds():
    payload = _new_staff_payload()
    response = client.post(
        "/api/v1/auth/register-staff",
        json=payload,
        headers=_auth("angela.m@mediflow.com", "hospital"),
    )
    assert response.status_code == 200
    assert response.json()["user"]["email"] == payload["email"]


def test_garbage_token_is_401():
    response = client.post(
        "/api/v1/auth/register-staff",
        json=_new_staff_payload(),
        headers={"Authorization": "Bearer not-a-token"},
    )
    assert response.status_code == 401


def test_unknown_staff_email_is_not_auto_created():
    email = f"someone-new-{uuid.uuid4().hex[:8]}@gmail.com"
    assert _login(email, "hospital", password="123").status_code == 401
    db = SessionLocal()
    try:
        assert db.query(Staff).filter(Staff.email == email).first() is None
    finally:
        db.close()


def test_patient_without_password_hash_cannot_log_in():
    client.get("/")  # make sure the seed has run
    email = f"nohash-{uuid.uuid4().hex[:8]}@example.com"
    db = SessionLocal()
    try:
        db.add(Patient(
            first_name="No", last_name="Hash", email=email, phone_number="+10000000",
            date_of_birth=datetime.date(1990, 1, 1), gender="Other",
            medical_record_number=f"MRN-{uuid.uuid4().hex[:8]}", password_hash=None,
        ))
        db.commit()
    finally:
        db.close()

    assert _login(email, "patient", password="anything-at-all").status_code == 401
    # A second try with the same password must not have been "learned" either.
    assert _login(email, "patient", password="anything-at-all").status_code == 401


@pytest.mark.parametrize("email,role", DEMO_STAFF)
def test_demo_staff_quick_logins_work(email, role):
    response = _login(email, "hospital")
    assert response.status_code == 200
    assert response.json()["role"] == role


def test_emit_event_requires_login():
    response = client.post(
        "/api/v1/orchestration/events/emit",
        params={"event_type": "PATIENT_REGISTERED", "patient_id": 1},
    )
    assert response.status_code == 401


def test_patient_cannot_emit_for_another_patient():
    headers = _auth("john.doe@gmail.com", "patient")
    me = _login("john.doe@gmail.com", "patient").json()["user"]["id"]
    other = me + 1
    response = client.post(
        "/api/v1/orchestration/events/emit",
        params={"event_type": "PATIENT_REGISTERED", "patient_id": other},
        headers=headers,
    )
    assert response.status_code == 403


def test_patient_can_emit_for_themselves():
    headers = _auth("john.doe@gmail.com", "patient")
    me = _login("john.doe@gmail.com", "patient").json()["user"]["id"]
    response = client.post(
        "/api/v1/orchestration/events/emit",
        params={"event_type": "PATIENT_REGISTERED", "patient_id": me},
        headers=headers,
    )
    assert response.status_code == 200
