"""Fixes from the 27 Dec audit. Each test here failed before its fix."""
import pathlib
import uuid

import pytest
from fastapi.testclient import TestClient

from backend.app.agents import clinical_expert_agent, triage_agent
from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.app.safety import phi
from backend.app.swarm import approvals, hospital, registry
from backend.tests.helpers import as_staff

client = TestClient(app, raise_server_exceptions=False)


@pytest.fixture(autouse=True)
def fresh(llm):
    client.get("/")
    client.headers.pop("Authorization", None)
    llm.off()


def db_do(work):
    db = SessionLocal()
    try:
        return work(db)
    finally:
        db.close()


# --- chat hand-offs -------------------------------------------------------------

def test_an_agent_does_not_hand_off_to_itself():
    assert registry.handoff_path("triage", "triage") == ["triage"]


# --- triage routing -------------------------------------------------------------

@pytest.mark.parametrize("words", [
    "I have stomach pain", "I have a headache and pain behind my eyes", "period pain",
])
def test_pain_alone_is_not_a_bone_problem(words):
    assert triage_agent.rule_based_triage(words)["target_department"] == "General Medicine"


def test_coming_back_is_not_back_pain():
    assert triage_agent.rule_based_triage("I'm coming back next week")["target_department"] == "General Medicine"


@pytest.mark.parametrize("words", [
    "my knee hurts when I walk", "lower back pain since Monday", "my back hurts",
])
def test_bone_and_back_complaints_still_go_to_orthopedics(words):
    assert triage_agent.rule_based_triage(words)["target_department"] == "Orthopedics"


def test_the_model_keeps_its_department_when_the_rules_only_raise_urgency():
    rules = triage_agent.rule_based_triage("I have stomach pain")
    model = {**rules, "triage_category": "routine", "target_department": "Dermatology"}
    merged = triage_agent._second_opinion(rules, model)
    assert merged["triage_category"] == "urgent"
    assert merged["target_department"] == "Dermatology"
    assert merged["needs_review"] is True


def test_an_emergency_from_the_rules_keeps_the_rules_department():
    rules = triage_agent.rule_based_triage("severe chest pain and I cannot breathe")
    assert rules["is_emergency"] is True
    model = {**rules, "triage_category": "routine", "is_emergency": False, "target_department": "Dermatology"}
    assert triage_agent._second_opinion(rules, model)["target_department"] == rules["target_department"]


# --- blood stock ----------------------------------------------------------------

def first_stock():
    return db_do(lambda db: [(row.id, row.units_available) for row in
                             db.query(models.BloodInventory).order_by(models.BloodInventory.id).limit(1)][0])


def dispatch(stock_id, units):
    return client.put(f"/api/v1/blood-bank/inventory/{stock_id}/dispatch", headers=as_staff(),
                      params={"units": units})


def test_dispatching_a_negative_number_of_units_is_refused():
    stock_id, before = first_stock()
    assert dispatch(stock_id, -5).status_code == 422
    assert first_stock() == (stock_id, before)


def test_dispatching_more_than_the_stock_is_refused():
    stock_id, before = first_stock()
    assert dispatch(stock_id, before + 1).status_code == 409
    assert first_stock() == (stock_id, before)


def test_dispatching_from_unknown_stock_is_not_found():
    assert dispatch(999999, 1).status_code == 404


def test_approving_blood_that_is_not_there_leaves_the_request_waiting():
    def work(db):
        request = approvals.create(db, kind="reserve_blood", summary="Hold blood (audit test)",
                                   payload={"blood_group": "O-", "units": 10 ** 6})
        with pytest.raises(ValueError):
            approvals.decide(db, request.id, True, "Audit Tester")
        db.expire_all()
        assert db.get(models.Approval, request.id).status == "pending"
        approvals.decide(db, request.id, False, "Audit Tester")  # leave nothing waiting for other tests
    db_do(work)


# --- sign-up ----------------------------------------------------------------------

def sign_up(**changes):
    body = {"first_name": "Audit", "last_name": "Case", "phone_number": "5550001234",
            "date_of_birth": "1990-01-01", "email": f"audit{uuid.uuid4().hex[:10]}@example.com", **changes}
    return client.post("/api/v1/appointments/patients", json=body)


def test_a_password_too_long_to_hash_is_refused_not_crashed():
    assert sign_up(password="x" * 80).status_code == 422


def test_sign_up_without_a_password_does_not_get_the_demo_password():
    email = f"nopass{uuid.uuid4().hex[:10]}@example.com"
    assert sign_up(email=email).status_code < 300
    login = client.post("/api/v1/auth/login",
                        json={"email": email, "password": "password123", "session_type": "patient"})
    assert login.status_code != 200


# --- privacy, wording, headers ----------------------------------------------------

def test_a_record_number_after_a_colon_is_hidden_from_the_model():
    assert "848202" not in phi.mask("My MRN: 848202 please")


def test_fluid_retention_is_not_flu():
    assert "flu recovery" not in clinical_expert_agent._general_diet_tips("fluid retention").lower()
    assert "flu recovery" in clinical_expert_agent._general_diet_tips("flu").lower()


def test_any_origin_is_not_given_credentials():
    reply = client.options("/api/v1/debug", headers={"Origin": "https://evil.example",
                                                      "Access-Control-Request-Method": "GET"})
    assert reply.headers.get("access-control-allow-credentials") != "true"


def test_the_api_names_itself_curalink():
    assert client.get("/").json()["service"] == "CuraLink API"


@pytest.mark.parametrize("module", ["triage_agent", "appointment_agent", "rescheduling_agent", "llm_client"])
def test_no_prompt_still_names_the_old_product(module):
    source = (pathlib.Path(triage_agent.__file__).parent / f"{module}.py").read_text()
    assert "MediFlow" not in source


# --- hospital agents ----------------------------------------------------------------

class FakeContext:
    """Just enough of the agents' context to call one handler without a database."""
    patient = None
    patient_name = "nobody"

    def __init__(self, **data):
        self.data = data
        self.said = []

    def tell_patient(self, text):
        self.said.append(text)
        return text

    def case(self):
        return None

    def is_drill(self):
        return False

    def use(self, tool, **arguments):
        raise AssertionError(f"{tool} was used with no emergency case")


def test_a_lab_result_notice_does_not_tell_the_patient_to_do_nothing():
    ctx = FakeContext(event_type="DIAGNOSTIC_RESULT_AVAILABLE", test_name="CBC")
    hospital.followup(ctx)
    assert "do not need to do anything" not in ctx.said[0]
    assert "contact your doctor" in ctx.said[0]


def test_the_emergency_agent_takes_no_bay_when_there_is_no_case():
    assert "no bay" in hospital.emergency(FakeContext(event_type="EMERGENCY_CASE_CREATED")).lower()
