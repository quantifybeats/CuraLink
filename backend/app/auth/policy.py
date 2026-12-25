"""Who may call which route, in one place.

Everything under /api/v1 needs a sign-in unless listed in PUBLIC. A patient may use only
the routes in PATIENT_RULES, and only on their own records. Staff pass through to the
route, which may narrow by role. A route added later is closed to patients by default."""
from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy.orm import Session

from backend.app.auth.deps import get_current_claims
from backend.app.database import get_db
from backend.app.models.models import Appointment, Notification, PostRecoveryTask
from backend.app.safety import rate_limit
from backend.app.safety.emergency_rules import detect_emergency

API = "/api/v1"
PUBLIC = {
    ("GET", "/debug"), ("GET", "/ai/status"), ("POST", "/auth/login"),
    ("GET", "/appointments/departments"), ("GET", "/appointments/doctors"),
    ("GET", "/research/trials"), ("GET", "/research/papers"),
    ("POST", "/appointments/patients"),    # signing up
    ("POST", "/appointments/book-agent"),  # checks the caller itself: emergency words are answered to anyone
    ("POST", "/emergency/sos"),            # checks the caller itself: always says which number to call
}
# Routes that cost a model call, and the field holding the patient's words.
AI_ROUTES = {
    "/appointments/book-agent": "message", "/appointments/triage": "message",
    "/appointments/explain-report": "text", "/appointments/diet-suggestion": "condition",
}


class _Caller:
    def __init__(self, request: Request, db: Session, me: str, body: dict):
        self.request, self.db, self.me, self.body = request, db, me, body

    def path(self, key: str) -> bool:
        return self.request.path_params.get(key) == self.me

    def owns(self, model, value) -> bool:
        try:
            row = self.db.get(model, int(value))
        except (TypeError, ValueError):
            return False
        return bool(row) and str(row.patient_id) == self.me


def _anyone(_caller):  # the route itself keeps the answer to the caller's own data
    return True


def _own_path(caller):
    return caller.path("patient_id")


def _own_body(caller):
    return str(caller.body.get("patient_id")) == caller.me


def _own_or_no_body(caller):
    return caller.body.get("patient_id") is None or _own_body(caller)


def _own_visit(caller):
    return caller.owns(Appointment, caller.request.path_params.get("appointment_id"))


PATIENT_RULES = {
    ("GET", "/appointments/"): _anyone,
    ("POST", "/appointments/"): _own_body,
    ("GET", "/appointments/patients/{patient_id}/history"): _own_path,
    ("POST", "/appointments/triage"): _own_or_no_body,
    ("POST", "/appointments/explain-report"): _anyone,
    ("POST", "/appointments/diet-suggestion"): _anyone,
    ("PUT", "/appointments/{appointment_id}/status"):
        lambda c: _own_visit(c) and c.request.query_params.get("status_str") == "cancelled",
    ("PUT", "/appointments/{appointment_id}/reschedule"): _own_visit,
    ("GET", "/queue/"): _anyone,
    ("POST", "/queue/check-in"): lambda c: c.owns(Appointment, c.request.query_params.get("appointment_id")),
    ("GET", "/queue/department/{department_id}/wait-time"): _anyone,
    ("GET", "/notifications/patient/{patient_id}"): _own_path,
    ("PUT", "/notifications/{notification_id}/read"):
        lambda c: c.owns(Notification, c.request.path_params.get("notification_id")),
    ("GET", "/post-recovery/patient/{patient_id}"): _own_path,
    ("PUT", "/post-recovery/{task_id}/complete"):
        lambda c: c.owns(PostRecoveryTask, c.request.path_params.get("task_id")),
    ("GET", "/research/saved_searches/patient/{patient_id}"): _own_path,
    ("POST", "/research/saved_searches"): _own_body,
    ("GET", "/orchestration/patient-journey/{patient_id}"): _own_path,
    ("GET", "/orchestration/events/{patient_id}"): _own_path,
    ("POST", "/orchestration/events/emit"): _anyone,  # the route limits which events
}


def _template(request: Request) -> str:
    """The route's address with its placeholders, e.g. /api/v1/queue/{queue_id}/complete.
    Newer FastAPI versions give the route without the prefix it was included under."""
    own = getattr(request.scope.get("route"), "path", None)
    if not own:
        return request.url.path
    tail = own.lstrip("/").split("/")
    return "/".join(request.url.path.split("/")[:-len(tail)] + tail)


async def _json_body(request: Request) -> dict:
    if request.method not in ("POST", "PUT"):
        return {}
    try:
        body = await request.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}


async def enforce_access(request: Request, authorization: str = Header(None), db: Session = Depends(get_db)):
    # Whether to check is decided by the real address, so a surprise in routing leaves a route closed.
    if not request.url.path.startswith(API + "/"):
        return
    path = _template(request)[len(API):]
    try:
        claims = get_current_claims(authorization)
    except HTTPException:
        claims = None
    request.state.claims = claims
    key = (request.method, path)

    if key not in PUBLIC:
        if claims is None:
            get_current_claims(authorization)  # raises the 401
        if claims.get("session_type") != "hospital":
            rule = PATIENT_RULES.get(key)
            body = await _json_body(request)
            if rule is None or not rule(_Caller(request, db, str(claims["sub"]), body)):
                raise HTTPException(status_code=status.HTTP_403_FORBIDDEN,
                                    detail="You can only see and change your own records.")

    field = AI_ROUTES.get(path)
    if field and claims:
        text = str((await _json_body(request)).get(field) or "")
        # An emergency is never turned away for asking too often.
        if not detect_emergency(text) and not rate_limit.allow(f"{claims.get('session_type')}:{claims['sub']}"):
            raise HTTPException(status_code=429, detail="Too many messages. Please wait a minute and try again.")


def patient_id_of(request: Request):
    """The signed-in patient's id, or None for staff."""
    claims = getattr(request.state, "claims", None)
    if claims and claims.get("session_type") != "hospital":
        return int(claims["sub"])
    return None
