"""Hands one hospital event to every agent that listens for it, all at once.

Each (event, agent) pair is a row in agent_tasks. The unique rule on that pair and the
"queued -> running" claim mean an agent handles an event exactly once, even when two
servers see it. Agents never call each other: they only emit new events."""
import datetime
import json
import logging
from concurrent.futures import ThreadPoolExecutor, wait

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.database import SessionLocal
from backend.app.models.models import AgentTask, HospitalEvent
from backend.app.swarm import hospital, registry

logger = logging.getLogger(__name__)

TIME_CAP_SECONDS = 8   # a serverless request must still answer
STALE_AFTER = datetime.timedelta(seconds=60)
MAX_ATTEMPTS = 2
STAFF_MUST_CHECK = "This agent failed. A staff member needs to check it."
IGNORED_SOURCES = {"patient_demo"}  # buttons in the patient demo must not move real resources


def dispatch(db: Session, event: HospitalEvent, context: dict = None, depth: int = 0) -> list:
    """Queue a task for each listener and run them. Returns the new task ids."""
    if depth >= registry.MAX_DEPTH or event.agent_name in IGNORED_SOURCES:
        return []
    data = {"event_type": event.event_type, "patient_id": event.patient_id,
            "department_id": event.department_id, **(context or {})}
    new = []
    for agent in registry.listeners(event.event_type):
        if agent.name == event.agent_name:
            continue  # an agent never reacts to its own event
        task = AgentTask(event_id=event.id, agent_name=agent.name, depth=depth, context=json.dumps(data))
        db.add(task)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()  # already queued for this event
            continue
        new.append(task.id)
    run(new)
    return new


def run(task_ids: list) -> None:
    if not task_ids:
        return
    pool = ThreadPoolExecutor(max_workers=len(task_ids))
    _, late = wait([pool.submit(run_task, task_id) for task_id in task_ids], timeout=TIME_CAP_SECONDS)
    if late:
        logger.warning("%d agent task(s) still running after %ss", len(late), TIME_CAP_SECONDS)
    pool.shutdown(wait=False)


def run_task(task_id: int) -> None:
    db = SessionLocal()
    try:
        claimed = db.query(AgentTask).filter(AgentTask.id == task_id, AgentTask.status == "queued").update(
            {"status": "running", "attempts": AgentTask.attempts + 1,
             "started_at": datetime.datetime.utcnow()}, synchronize_session=False)
        db.commit()
        if not claimed:
            return
        task = db.get(AgentTask, task_id)
        try:
            ctx = hospital.Context(db, task)
            task.result = hospital.HANDLERS[task.agent_name](ctx)
            task.status = "waiting_approval" if ctx.waiting else "done"
        except Exception:
            logger.exception("Agent %s failed", task.agent_name)
            db.rollback()
            task = db.get(AgentTask, task_id)
            task.status, task.result = "failed", STAFF_MUST_CHECK
        task.finished_at = datetime.datetime.utcnow()
        db.commit()
    except Exception:
        logger.exception("Agent task %s could not be recorded", task_id)
        db.rollback()
    finally:
        db.close()


def retry_unfinished(db: Session) -> None:
    """Called when a staff screen loads: finish work a previous request did not."""
    stale = datetime.datetime.utcnow() - STALE_AFTER
    tasks = db.query(AgentTask).filter(
        (AgentTask.status == "queued")
        | ((AgentTask.status == "failed") & (AgentTask.attempts < MAX_ATTEMPTS))
        | ((AgentTask.status == "running") & (AgentTask.started_at < stale) & (AgentTask.attempts < MAX_ATTEMPTS))
    ).limit(10).all()
    seen = [(task.id, task.status, task.attempts) for task in tasks]
    ids = []
    for task_id, status, attempts in seen:
        # Only if nothing changed since it was read: another screen may have just run it.
        claimed = db.query(AgentTask).filter(
            AgentTask.id == task_id, AgentTask.status == status, AgentTask.attempts == attempts
        ).update({"status": "queued"}, synchronize_session=False)
        if claimed:
            ids.append(task_id)
    db.commit()
    run(ids)
