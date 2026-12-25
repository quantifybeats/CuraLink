# Three-minute demo

Record at 1280×800 or larger. Keep two windows open: one signed in as the patient
(john.doe@gmail.com), one as staff (emily@gmail.com). Password for both: `password123`.

## Before recording

1. Reset the demo data so visits are dated from today: `python -m backend.tools.reset_demo --yes`
   (this deletes all data in the app's tables).
2. Check the AI badge in the chat reads **AI live**.
3. Open the staff window's **Agent swarm** screen and leave it on *Live swarm*.
4. Make sure at least one resuscitation bay is free. Only the trauma screen has *Free this bay*
   (sign in as sarah@gmail.com). Freeing the bay also closes the patient's case, so do it
   after every rehearsal.

## Script

| Time | On screen | Say |
| --- | --- | --- |
| 0:00 | Title slide or login page | "Hospital front desks lose time on the same steps: who is urgent, who is free, who needs to know. CuraLink gives each step to an agent." |
| 0:20 | Patient chat: *I have an itchy rash, book me tomorrow* | "One sentence. Triage picks the clinic and hands over to Booking. You can see the handoff." |
| 0:40 | Tap a time button | "It offers real free times and books only when the patient chooses." |
| 0:55 | Staff window: the *Appointment Booked* event | "The booking woke the Follow-up agent by itself." |
| 1:10 | Patient, *Emergency Request*: *fell from the stairs, bleeding heavily* | "Red flags are checked in plain code first. The patient is told to call 112. It never pretends an ambulance is coming." |
| 1:30 | Staff window: swarm view lights up | "Three agents at once: a bay is reserved, staff are alerted, the patient gets instructions." |
| 1:50 | *Approvals* tab, approve the blood hold | "Blood is scarce, so the agent asks. A nurse decides." |
| 2:10 | *Trace* tab | "Every handoff and action, with who and when." |
| 2:25 | *Safety score* tab | "A fixed set of patient messages, scored every time. It caught a missed overdose phrase during development, which we fixed." |
| 2:40 | Remove the AI keys (or show a run without them), send *crushing chest pain* | "With the AI off, emergencies are still caught. That is the point: the model helps, it is not the safety net." |
| 2:55 | Architecture diagram from the README | "Own swarm, under a thousand lines, running on serverless." |

## If something goes wrong

- Chat says **AI offline**: carry on. The flow is the same; say the rules are answering.
- No free bay: sign in as sarah@gmail.com and use *Free this bay* on the trauma screen.
- To rehearse the swarm without holding real blood, use **Run a drill**.
