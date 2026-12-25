"""The lab bench: a result is what the technician typed, and it can be read back."""
import pytest
from fastapi.testclient import TestClient

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.tests.helpers import as_patient, as_staff

client = TestClient(app)
LAB = "/api/v1/pathology"


@pytest.fixture
def request_id(llm):
    client.get("/")
    llm.off()
    db = SessionLocal()
    try:
        doctor = db.query(models.Doctor).first().id
    finally:
        db.close()
    reply = client.post(f"{LAB}/requests", headers=as_staff("doctor"),
                        json={"patient_id": 1, "doctor_id": doctor, "test_name": "Potassium", "priority": "urgent"})
    assert reply.status_code == 200, reply.text
    return reply.json()["id"]


def post_result(request_id, value, notes=None, headers=None):
    return client.post(f"{LAB}/results", headers=headers or as_staff("lab_tech"),
                       json={"request_id": request_id, "result_value": value, "notes": notes})


def listed(request_id):
    return next(r for r in client.get(f"{LAB}/requests", headers=as_staff()).json() if r["id"] == request_id)


def test_a_saved_result_can_be_read_back(request_id):
    assert listed(request_id)["completed_at"] is None
    assert post_result(request_id, "  6.9 mmol/L (high)  ", "Repeat in 1 hour").status_code == 200
    seen = client.get(f"{LAB}/requests/{request_id}/result", headers=as_staff("doctor"))
    assert seen.status_code == 200, seen.text
    assert seen.json()["result_value"] == "6.9 mmol/L (high)" and seen.json()["notes"] == "Repeat in 1 hour"
    assert listed(request_id)["status"] == "completed" and listed(request_id)["completed_at"]


def test_a_blank_result_is_refused_and_the_test_stays_open(request_id):
    assert post_result(request_id, "   ").status_code == 422
    assert listed(request_id)["status"] != "completed"


def test_a_second_result_does_not_silently_replace_the_first(request_id):
    assert post_result(request_id, "4.1 mmol/L").status_code == 200
    assert post_result(request_id, "9.9 mmol/L").status_code == 409
    assert client.get(f"{LAB}/requests/{request_id}/result", headers=as_staff()).json()["result_value"] == "4.1 mmol/L"


def test_missing_things_are_not_found(request_id):
    assert post_result(999999, "x").status_code == 404
    assert client.get(f"{LAB}/requests/{request_id}/result", headers=as_staff()).status_code == 404


def test_patients_cannot_read_or_write_lab_results(request_id):
    assert post_result(request_id, "normal", headers=as_patient(1)).status_code == 403
    assert client.get(f"{LAB}/requests/{request_id}/result", headers=as_patient(1)).status_code == 403
    assert client.get(f"{LAB}/requests/{request_id}/result").status_code == 401


def test_rows_stay_put_when_a_test_changes(request_id):
    second = client.post(f"{LAB}/requests", headers=as_staff("doctor"),
                         json={"patient_id": 2, "doctor_id": 1, "test_name": "Sodium"}).json()["id"]
    assert client.put(f"{LAB}/requests/{request_id}/status?status=processing",
                      headers=as_staff("lab_tech")).status_code == 200
    ids = [row["id"] for row in client.get(f"{LAB}/requests", headers=as_staff()).json()]
    assert ids == sorted(ids) and second in ids


def test_resus_bays_stay_in_order_after_one_is_freed():
    client.get("/")
    first = client.get("/api/v1/trauma/bays", headers=as_staff()).json()[0]["id"]
    client.post(f"/api/v1/trauma/bays/{first}/release", headers=as_staff("nurse"))
    ids = [row["id"] for row in client.get("/api/v1/trauma/bays", headers=as_staff()).json()]
    assert ids == sorted(ids)
