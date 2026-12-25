from fastapi.testclient import TestClient

from backend.app.main import app
from backend.tests.helpers import as_staff

client = TestClient(app, headers=as_staff())


def _chat(message):
    return client.post("/api/v1/appointments/book-agent", json={"patient_id": 1, "message": message})


def test_reply_reports_fallback_when_no_llm_is_configured(llm):
    llm.off()
    response = _chat("book a dermatologist tomorrow morning")
    assert response.status_code == 200
    assert response.json()["ai_mode"] == "fallback"
    assert "Traceback" not in response.text


def test_reply_reports_fallback_when_llm_unavailable(llm):
    llm.fails()
    response = _chat("book a dermatologist tomorrow morning")
    assert response.status_code == 200
    body = response.json()
    assert body["ai_mode"] == "fallback"
    assert body["success"] is True
    assert "Traceback" not in response.text and "RuntimeError" not in response.text


def test_reply_reports_live_when_llm_answers(llm):
    llm.answers('{"intent": "general_chat"}')
    response = _chat("hello there")
    assert response.status_code == 200
    assert response.json()["ai_mode"] == "live"


def test_escalated_reply_carries_ai_mode(llm):
    llm.off()
    body = _chat("severe chest pain").json()
    assert body["escalated"] is True
    assert body["ai_mode"] == "fallback"


def test_empty_message_is_422(llm):
    llm.answers("should never be called")
    assert _chat("").status_code == 422
    assert llm.calls == []


def test_whitespace_message_is_422(llm):
    llm.answers("should never be called")
    assert _chat("   \n\t ").status_code == 422
    assert llm.calls == []


def test_5000_char_message_is_422(llm):
    llm.answers("should never be called")
    assert _chat("a" * 5000).status_code == 422
    assert llm.calls == []


def test_2000_char_message_is_accepted(llm):
    llm.off()
    assert _chat("book a doctor " + "a" * 1986).status_code == 200


def test_doctor_delay_endpoint_still_works(llm):
    llm.off()
    _chat("book a dermatologist tomorrow morning")
    response = client.post("/api/v1/appointments/doctor-delay", params={"doctor_id": 1, "delay_minutes": 15})
    assert response.status_code == 200
    assert response.json()["success"] is True
