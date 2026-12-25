"""Findings from the final review: a retried agent task runs once and asks once."""
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event

from backend.app.database import SessionLocal
from backend.app.main import app
from backend.app.models import models
from backend.app.swarm import bus, hospital

client = TestClient(app)


@pytest.fixture(autouse=True)
def seeded(llm):
    client.get("/")
    llm.off()
    db = SessionLocal()
    try:
        db.query(models.Approval).delete()
        db.query(models.AgentTask).delete()
        db.commit()
    finally:
        db.close()


def make_task(agent, status, attempts, context):
    db = SessionLocal()
    try:
        happened = models.HospitalEvent(event_type="EMERGENCY_CASE_CREATED", agent_name="emergency_rules")
        db.add(happened)
        db.commit()
        task = models.AgentTask(event_id=happened.id, agent_name=agent, status=status, attempts=attempts,
                                context=json.dumps(context))
        db.add(task)
        db.commit()
        return task.id
    finally:
        db.close()


def test_a_task_finished_by_another_screen_is_not_run_again(monkeypatch):
    ran = []
    monkeypatch.setitem(hospital.HANDLERS, "lab", lambda ctx: ran.append(1) or "again")
    task_id = make_task("lab", "failed", 1, {})

    def another_screen_finishes_it():
        other = SessionLocal()
        try:
            other.query(models.AgentTask).filter_by(id=task_id).update({"status": "done", "attempts": 2})
            other.commit()
        finally:
            other.close()

    db, seen = SessionLocal(), []

    @event.listens_for(db, "do_orm_execute")
    def between_reading_and_writing(state):
        if state.is_select and not seen:
            seen.append(1)
            rows = state.invoke_statement().freeze()
            another_screen_finishes_it()
            return rows()

    try:
        bus.retry_unfinished(db)
        db.expire_all()
        assert db.get(models.AgentTask, task_id).status == "done"
        assert ran == []
    finally:
        db.close()


def test_running_the_blood_bank_twice_asks_once():
    db = SessionLocal()
    try:
        case = models.EmergencyCase(chief_complaint="heavy bleeding", severity_level="critical", status="active")
        db.add(case)
        db.commit()
        case_id = case.id
    finally:
        db.close()
    task_id = make_task("blood_bank", "queued", 0, {"case_id": case_id})
    bus.run_task(task_id)
    db = SessionLocal()
    try:
        db.query(models.AgentTask).filter_by(id=task_id).update({"status": "queued"})
        db.commit()
        bus.run_task(task_id)
        assert db.query(models.Approval).count() == 1
        assert db.get(models.AgentTask, task_id).status == "waiting_approval"
    finally:
        db.close()
