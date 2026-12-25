"""Free times, and the only code that writes appointments for agents."""
import datetime as dt
import random
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from backend.app.models.models import Appointment, AppointmentStatus, Doctor, HospitalDepartment
from backend.app.scheduling.when import CLOSE_HOUR, OPEN_HOUR, Window

SLOT = dt.timedelta(minutes=30)
LUNCH_HOUR = 13


class SlotTaken(Exception):
    """Someone else got this time first."""


@dataclass(frozen=True)
class Slot:
    doctor_id: int
    doctor_name: str
    department_id: int
    department: str
    start: dt.datetime

    @property
    def end(self) -> dt.datetime:
        return self.start + SLOT


def _times(window: Window, now: dt.datetime):
    day = window.first_day
    while day <= window.last_day:
        start = dt.datetime.combine(day, dt.time(window.start_hour))
        end = dt.datetime.combine(day, dt.time(0)) + dt.timedelta(hours=window.end_hour)
        while start < end:
            if start > now and start.hour != LUNCH_HOUR:
                yield start
            start += SLOT
        day += dt.timedelta(days=1)


def find_slots(db: Session, department_id: int, window: Window, now: dt.datetime,
               limit: int = 3, doctor_id: int = None) -> list:
    """Earliest free times in a department, one per time, sharing the load between doctors."""
    department = db.get(HospitalDepartment, department_id)
    doctors = db.query(Doctor).filter(Doctor.department_id == department_id, Doctor.is_active == True)
    if doctor_id:
        doctors = doctors.filter(Doctor.id == doctor_id)
    doctors = doctors.order_by(Doctor.id).all()
    if not department or not doctors:
        return []

    busy = db.query(Appointment.doctor_id, Appointment.start_time, Appointment.end_time).filter(
        Appointment.doctor_id.in_([d.id for d in doctors]),
        Appointment.status != AppointmentStatus.cancelled,
        Appointment.start_time >= dt.datetime.combine(window.first_day, dt.time(0)),
        Appointment.start_time < dt.datetime.combine(window.last_day, dt.time(0)) + dt.timedelta(days=1),
    ).all()
    load = {d.id: sum(1 for visit in busy if visit.doctor_id == d.id) for d in doctors}

    found = []
    for start in _times(window, now):
        # Overlap, not equal start: a delayed visit can sit between two times on the grid.
        free = [d for d in doctors if not any(
            v.doctor_id == d.id and v.start_time < start + SLOT and v.end_time > start for v in busy)]
        if not free:
            continue
        doctor = min(free, key=lambda d: (load[d.id], d.id))
        load[doctor.id] += 1
        found.append(Slot(doctor.id, f"Dr. {doctor.first_name} {doctor.last_name}",
                          department.id, department.name, start))
        if len(found) >= limit:
            break
    return found


def _check_free(db: Session, slot: "Slot", ignore: int = None) -> None:
    clash = db.query(Appointment.id).filter(
        Appointment.doctor_id == slot.doctor_id, Appointment.status != AppointmentStatus.cancelled,
        Appointment.start_time < slot.end, Appointment.end_time > slot.start)
    if ignore:
        clash = clash.filter(Appointment.id != ignore)
    if clash.first():
        raise SlotTaken()


def _save(db: Session, appointment: Appointment, also=None) -> Appointment:
    """`also(appointment)` runs before the commit, so what it writes is saved with the visit or not at all."""
    try:
        db.flush()
        if also:
            also(appointment)
        db.commit()
    except IntegrityError as error:
        db.rollback()
        raise SlotTaken() from error
    db.refresh(appointment)
    return appointment


def book(db: Session, patient_id: int, slot: Slot, complaint: str, also=None) -> Appointment:
    _check_free(db, slot)
    appointment = Appointment(
        patient_id=patient_id, doctor_id=slot.doctor_id, department_id=slot.department_id,
        start_time=slot.start, end_time=slot.end, status=AppointmentStatus.scheduled,
        chief_complaint=complaint,
    )
    db.add(appointment)
    return _save(db, appointment, also)


def move(db: Session, appointment: Appointment, slot: Slot, also=None) -> Appointment:
    _check_free(db, slot, ignore=appointment.id)
    appointment.doctor_id = slot.doctor_id
    appointment.department_id = slot.department_id
    appointment.start_time, appointment.end_time = slot.start, slot.end
    appointment.status = AppointmentStatus.scheduled
    return _save(db, appointment, also)


def cancel(db: Session, appointment: Appointment) -> Appointment:
    appointment.status = AppointmentStatus.cancelled
    db.commit()
    return appointment


def sample_times(doctor_ids: list, now: dt.datetime, day_offsets: range, count: int) -> list:
    """Distinct (doctor_id, start) pairs on the clinic grid, for demo data."""
    starts = [
        dt.datetime.combine(now.date() + dt.timedelta(days=offset), dt.time(hour, minute))
        for offset in day_offsets
        for hour in range(OPEN_HOUR, CLOSE_HOUR) if hour != LUNCH_HOUR
        for minute in (0, 30)
    ]
    return random.sample([(doctor, start) for doctor in doctor_ids for start in starts], count)
