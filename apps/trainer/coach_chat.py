"""Ask Dieter in coach view: a coach the athlete gave full view asks about the athlete's training, read-only.

While a coach is viewing an athlete's Trainer (routes.view_as, the trainer_view_as cookie), Ask Dieter answers about
the athlete, not the coach: this week, speed points and the safe limit, a run, recovery check-ins (Curtis said yes,
Dec 3, 2026), and scoring a planned workout against the athlete's week, with the same coach-like answers and two
options when it would go over. The coach can send the version they pick to the athlete's My coach (the normal "new
from your coach" path: nothing goes on the plan until the athlete takes it).

Never: Memory notes (Curtis said no), other apps, changing the athlete's plan, times, shoes or settings. The read
tools run as the athlete for that one call; sending runs as the coach. Only while full view is on.
"""

from datetime import date

from core.connector import chat
from core.connector.tools import Tool, ToolError, ToolSet
from database import get_current_user_id, reset_current_user_id, set_current_user_id

from . import coach, connector, nav

# The athlete's Trainer, read-only: what a coach may ask about.
READ_TOOLS = ("trainer_this_week", "trainer_speed", "trainer_run", "trainer_workout_paces", "trainer_recovery",
              "trainer_log_totals")


class AsAthlete:
    """Trainer's read tools, each call run as the athlete (and only those tools)."""

    def __init__(self, tools, athlete_id):
        self.tools, self.athlete_id = tools, athlete_id

    def owns(self, name):
        return name in READ_TOOLS

    def list(self, user=None):
        return [s for s in self.tools.list() if s["name"] in READ_TOOLS]

    def call(self, name, arguments, user=None):
        if name not in READ_TOOLS:
            raise ToolError(f"There's no tool called {name}.")
        token = set_current_user_id(self.athlete_id)
        try:
            return self.tools.call(name, arguments)
        finally:
            reset_current_user_id(token)


def _send_tool(db, athlete_id, athlete_name):
    def send(args):
        try:
            coach.CoachStore(db).prescribe(athlete_id, args.get("date") or date.today().isoformat(), args.get("title"),
                                           args.get("sets") or [], args.get("notes") or "", args.get("rounds") or 1,
                                           args.get("round_rest") or "")
        except coach.Invalid as exc:
            raise ToolError(str(exc)) from None
        return {"sent": True, "message": f"It's on {athlete_name}'s My coach as new from you; it goes on the plan "
                                         "when they take it."}

    return ToolSet("coach", [Tool(
        "coach_send_workout", f"Send a workout to {athlete_name}",
        f"Only when the coach asks to send it: the workout lands on {athlete_name}'s My coach as new from this coach "
        "(nothing changes on the plan until they take it). sets like trainer_workout_paces (reps, metres, intensity; "
        "no times: the athlete's own). date: the day it's for. title: short.",
        send, {"date": {"type": "string"}, "title": {"type": "string"}, "notes": {"type": "string"},
               "rounds": {"type": "integer", "minimum": 1, "maximum": 20}, "round_rest": {"type": "string"},
               "sets": {"type": "array", "items": {"type": "object", "properties": {
                   "reps": {"type": "integer"}, "metres": {"type": "integer"},
                   "intensity": {"type": "string", "enum": list(coach.INTENSITIES)}},
                   "required": ["reps", "metres", "intensity"]}}},
        ("date", "sets"))])


def setup(db, athlete_id):
    """The chat for one request: who's asking (signed in) is the coach; athlete_id is who they're viewing."""
    store = coach.CoachStore(db)
    athlete, coach_name = store._name(athlete_id), store._name(get_current_user_id())
    notes = f"""You're talking with {coach_name}, {athlete}'s running coach, who is viewing {athlete}'s Trainer
read-only. Every question is about {athlete}'s training, not {coach_name}'s: the trainer_ tools read {athlete}'s data.
Speak to the coach about {athlete} by name ("{athlete} is at 296 of 626 this week"). You can't change {athlete}'s plan,
times, shoes or settings, and you don't know anything about {athlete} beyond training: no notes, memory or other parts
of Dieter. Recovery check-ins (trainer_recovery) are {athlete}'s own words about how they feel: share them plainly when
they matter. When the coach asks to send a workout (the version you planned, or one they describe), use
coach_send_workout; otherwise don't.

For saving or sending a workout, ignore what the notes below say about trainer_add_coach_workout and
trainer_set_rep_times: for a coach it's coach_send_workout.

""" + _training_notes(athlete)
    return chat.ChatSetup(toolsets=[AsAthlete(connector.tools(), athlete_id), _send_tool(db, athlete_id, athlete)],
                          page_lists=[nav.PAGES], notes=[notes])


def _training_notes(athlete):
    """Trainer's chat notes for the athlete's own Ask Dieter, without the part about asking them how they're
    recovering (that's the athlete's conversation, not the coach's), and about this athlete."""
    notes = connector.CHAT_NOTES
    start, end = notes.find("Recovery check-ins:"), notes.find("Don't turn it into a form or ask for a number.")
    if start != -1 and end != -1:
        notes = notes[:start] + notes[end + len("Don't turn it into a form or ask for a number."):]
    return notes.replace("Curtis's running", f"{athlete}'s running").replace("Curtis", athlete)


def viewing(db, request):
    """The athlete this coach is viewing with full view on, or None."""
    from .routes import VIEW_COOKIE

    raw = request.cookies.get(VIEW_COOKIE, "")
    if not raw.isdigit():
        return None
    athlete_id = int(raw)
    return athlete_id if coach.CoachStore(db).full_view(athlete_id) else None


def answer(db, athlete_id, text, history=(), page_url="", page_title="", model_call=None):
    return chat.answer(setup(db, athlete_id), text, history, page_url, page_title, model_call=model_call)
