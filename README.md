# CuraLink: an agent swarm for hospital front desks

A patient types one sentence. Agents triage it, offer real free times, book only after the
patient confirms, and then other agents wake up on their own to prepare what happens next.
In an emergency they skip all of that, say **call 112**, and alert staff. Anything scarce
waits for a person to approve it.

It keeps working with the AI switched off: built-in rules take over, and emergency
detection never depends on a model.

> Hackathon project with demo data. Not a medical device and not reviewed by a clinician.

## What you can try

| Where | What happens |
| --- | --- |
| Patient chat | "I have a rash, book me tomorrow" shows the handoff, three free times as buttons, then a confirmed booking |
| Patient emergency tab | Alerts the hospital and opens a case; it never claims an ambulance was sent |
| Staff **Agent swarm** button | Live view of which agents each event woke, approvals, trace, safety score |
| **Run a drill** | A practice emergency that wakes three agents and pauses one for approval. No real blood is held, and a real emergency takes over the drill's bay |

## How the swarm works

```mermaid
flowchart LR
  P([Patient message]) --> R{Red-flag rules}
  R -- emergency --> E[Call 112 and open a case]
  R -- no --> T[Triage]
  T --> B[Booking]
  T --> S[Reschedule]
  T --> F[Clinic FAQ]
  B --> DB[(Shared record)]
  S --> DB

  E --> EV{{Hospital event}}
  DB --> EV
  EV --> A1[Emergency: bay and staff alert]
  EV --> A2[Blood bank]
  EV --> A3[Lab]
  EV --> A4[Pharmacy]
  EV --> A5[Follow-up]
  A2 --> H[/Staff approval/]
```

There are two layers.

**Chat agents** hand a conversation to one another. Every message starts at triage. A
handoff is limited to the agents each one declares, at most four per message, and is
recorded in the trace.

**Hospital agents** listen for events (an emergency case, a booking, a test request, a
prescription). One event wakes several of them **in parallel**. Each run is stored as a
task, retried once if it fails, and an event an agent causes can wake others only two
levels further, so there are no loops.

| Agent | Layer | Wakes on | Can use |
| --- | --- | --- | --- |
| Triage | chat | every message | hands off to booking, reschedule, FAQ |
| Booking | chat | handoff | find free times, book |
| Reschedule | chat | handoff | find free times, move, cancel |
| Clinic FAQ | chat | handoff | queue status, clinic notes |
| Emergency | hospital | emergency case | assign a resuscitation bay, alert staff |
| Blood Bank | hospital | emergency case | check stock, ask to hold units |
| Lab | hospital | test requested | move emergency patients' tests first |
| Pharmacy | hospital | prescription | create the medication order, tell the patient |
| Follow-up | hospital | chat booking or move, result, discharge, emergency | reminders and recovery tasks |

An agent can only call the tools in its row; the code refuses anything else
(`backend/app/swarm/tools.py`). Each change an agent makes, each handoff and each staff
decision is written to an audit log.

The hospital agents follow fixed rules. A language model is used in the chat, to judge
urgency and understand the request.

## Safety and access

- **Red flags first.** Phrases such as chest pain or an overdose are matched in plain code
  before any model sees the message. A model can raise the urgency, never lower it.
- **Offer, then confirm.** Nothing is booked until the patient picks a time.
- **A person approves** holding blood units. When the model and the rules disagree about how
  urgent a booking is, the higher one wins and a nurse is asked to check it.
- **One case per emergency.** A second message from the same patient joins the open case
  instead of taking another bay. Freeing the bay closes the case.
- **No double booking.** The database refuses two visits for one doctor at one time, and the
  agents never offer or save a time that overlaps another visit.
- **Sign-in on data routes.** Access is denied by default. Patients reach only their own
  records; staff actions need a staff role. Passwords are hashed with bcrypt; sessions are
  signed tokens that last 8 hours.
- **What leaves the hospital.** Email addresses, record numbers and phone numbers are
  masked before a prompt is sent. Names and symptoms are not masked.
- **Limits.** Text that tries to rewrite the instructions is not sent to a model, one chat
  message can make at most three model calls, and requests are rate limited per server
  instance.

## Run it

Needs Python 3.12 or newer and Node 20.19 or newer. Run these from the project root.

```bash
python3 -m venv backend/.venv && source backend/.venv/bin/activate
```

```bash
pip install -r requirements.txt
```

```bash
uvicorn backend.app.main:app --reload --port 8000
```

In a second terminal:

```bash
cd frontend && npm install && npm run dev
```

Open http://localhost:5173. Demo data is created on the first request.

### Settings

Copy `.env.example` to `.env`. Everything is optional.

| Variable | Meaning |
| --- | --- |
| `GROQ_API_KEY`, `GEMINI_API_KEY`, `OPENROUTER_API_KEY` | AI providers, tried in that order. With none, the rules answer |
| `JWT_SECRET` | Signs sessions. Without it, a restart signs everyone out |
| `DATABASE_URL` | PostgreSQL. Without it, a local SQLite file (on Vercel, temporary storage) |
| `DB_SCHEMA` | PostgreSQL schema for the app's tables, default `curalink` |
| `AI_REQUESTS_PER_MINUTE` | Default 30 |
| `HOSPITAL_TIMEZONE` | Default `Asia/Kolkata` |
| `FRONTEND_ORIGIN` | Extra allowed web origin |

### Tools

```bash
python -m backend.tools.check_database
```

Read-only check of a database before deploying to it.

```bash
python -m backend.tools.reset_demo --yes
```

**Deletes all data in the app's tables** and recreates the demo data. Run it before a demo
so the sample visits are dated from today.

```bash
python -m backend.tools.eval_agents
```

Scores emergency detection, clinic routing and request understanding on a fixed set of
patient messages. Add `--live` to route clinics through the AI provider.

### Tests

```bash
pip install pytest httpx && python -m pytest backend/tests
```

Set `TEST_DATABASE_URL` to a throwaway PostgreSQL database to run them there too. The
tests drop the app's schema in that database.

## Demo accounts

Every account uses the password `password123`. These are for demo data only.

| Portal | Email |
| --- | --- |
| Patient | john.doe@gmail.com, jane.smith@gmail.com, tom.j@gmail.com |
| Doctor | richard@gmail.com |
| Nurse | emily@gmail.com |
| Reception | scott@gmail.com |
| Pharmacist | michael@gmail.com |
| Admin | angela@gmail.com |
| Command centre | jessica@gmail.com |
| Trauma | sarah@gmail.com |
| Blood bank | bloodbank@gmail.com |
| Lab | marcus@gmail.com |
| Pediatrics | pediatrics@gmail.com |
| Maternity | maternity@gmail.com |

## Stack

React 19, Vite and Tailwind CSS on the front; FastAPI and SQLAlchemy on the back;
PostgreSQL or SQLite; Groq, Gemini or OpenRouter through the OpenAI SDK; deployed on
Vercel. The swarm itself is under 1,000 lines of plain Python in `backend/app/swarm/`, with
no agent framework.

## Known limits

- The red-flag list and approval rules were drafted during development and have not been
  checked by a clinician.
- Visits booked from the patient dashboard, not the chat, do not wake the Follow-up agent.
- An emergency case with no bay stays open until four hours after it was raised.
- Walk-ins are not asked for a date of birth; it is recorded as 1 January 1900.
- The command-centre charts and the pharmacist screen show sample data, marked on screen.
- Agents run inside the request that triggered them; there is no background worker. An
  unfinished task is retried when someone opens the swarm screen.
- Rate limits and sessions are not shared between server instances.
- No encryption at rest beyond what the database host provides. This is not a HIPAA or
  DPDP compliant deployment.
