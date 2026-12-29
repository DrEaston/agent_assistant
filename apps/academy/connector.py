"""Narrow connector tools for building and checking reviewed Academy campaigns."""

from core.connector.tools import Tool, ToolError, ToolSet, site_url, whole_number
from database import get_current_user_id

from .store import AcademyStore


_state = {"db": None, "research": None}


def configure(database, research_records=None):
    _state.update(db=database, research=research_records)


def _store():
    if _state["db"] is None:
        raise ToolError("Academy isn't set up on this server.")
    return AcademyStore(_state["db"])


def _campaign(campaign_id):
    campaign = _store().campaign(get_current_user_id(), whole_number(campaign_id, "campaign_id"))
    if not campaign:
        raise ToolError("That Academy campaign wasn't found.")
    return campaign


def create_campaign(args):
    project_id = whole_number(args.get("project_id"), "project_id")
    project = _state["db"].get_project_by_id(project_id)
    if not project or project["user_id"] != get_current_user_id():
        raise ToolError("That Assistant project wasn't found.")
    depth = args.get("depth") or "working"
    if depth not in ("survey", "working", "deep"):
        raise ToolError("depth is survey, working or deep.")
    campaign = _store().create_campaign(get_current_user_id(), str(project_id),
                                        args.get("title") or project["name"], depth,
                                        track=args.get("track") or "", summary=args.get("summary") or "",
                                        storyline=args.get("storyline") if isinstance(args.get("storyline"), dict) else None)
    return {"campaign": campaign, "page": site_url(f"/academy/{campaign['id']}")}


def read_campaign(args):
    return {"campaign": _campaign(args.get("campaign_id"))}


def read_review_queue(args):
    campaign = _campaign(args.get("campaign_id"))
    return {"campaign_id": campaign["id"], "quests": _store().proposed_quests(campaign["id"])}


def propose_quest(args):
    campaign = _campaign(args.get("campaign_id"))
    sources = list(args.get("sources") or [])
    finding_id = f"direct-{args.get('skill_key') or 'quest'}"
    finding_version = whole_number(args.get("quest_version") or 1, "quest_version")
    if _state["research"] is not None and args.get("research_task_id") is not None:
        task_id = whole_number(args.get("research_task_id"), "research_task_id")
        research = _state["research"].read(task_id)
        task, findings = research["task"], research.get("findings") or []
        finding = findings[-1] if findings else None
        if task.get("status") != "accepted" or not finding:
            raise ToolError("That research finding has not passed independent review.")
        if str(task.get("project_id")) != str(campaign["project_id"]):
            raise ToolError("The research finding belongs to a different Assistant project.")
        finding_id = f"research-task-{task_id}"
        finding_version = finding.get("id") or 1
        sources = [claim.get("source") for claim in finding.get("claims") or [] if claim.get("source")]
    prerequisites = args.get("prerequisites") or []
    if not isinstance(prerequisites, list):
        raise ToolError("prerequisites should be a list of skill keys.")
    simulation = (args.get("simulation") or "").strip()
    if len(simulation) < 100:
        raise ToolError("simulation must contain a complete synthetic exercise with its inputs and learner task, not only an instruction.")
    store = _store()
    skill = store.add_skill(campaign["id"], args.get("skill_key") or "", args.get("title") or "",
                            args.get("goal") or "", prerequisites, args.get("target_mastery") or 2,
                            bool(args.get("safety")), args.get("rubric_version") or "1",
                            chapter_order=args.get("chapter_order") or 0, story_beat=args.get("story_beat") or "")
    reviewed = {"id": finding_id, "version": finding_version,
                "review_status": "accepted", "lesson": args.get("lesson") or "",
                "challenge": args.get("challenge") or "", "simulation": simulation,
                "sources": sources, "structured": args.get("structured")}
    try:
        quest = store.propose_quest(skill["id"], reviewed, args.get("worker_id") or "")
    except (KeyError, ValueError) as exc:
        raise ToolError(str(exc)) from exc
    return {"skill": skill, "quest": quest, "campaign_id": campaign["id"]}


def review_quest(args):
    campaign = _campaign(args.get("campaign_id"))
    quest_id = whole_number(args.get("quest_id"), "quest_id")
    row = _store()._conn().execute(
        "SELECT q.* FROM academy_quests q JOIN academy_skills s ON s.id=q.skill_id "
        "WHERE q.id=? AND s.campaign_id=?", (quest_id, campaign["id"])).fetchone()
    if not row:
        raise ToolError("That quest wasn't found in this campaign.")
    try:
        _store().review_quest(quest_id, args.get("worker_id") or "", args.get("accepted", True))
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return {"reviewed": True, "accepted": bool(args.get("accepted", True)), "campaign_id": campaign["id"]}


def record_agent_work(args):
    campaign = _campaign(args.get("campaign_id"))
    skill_id = whole_number(args.get("skill_id"), "skill_id")
    if not any(skill["id"] == skill_id for skill in campaign["skills"]):
        raise ToolError("That skill wasn't found in this campaign.")
    evidence_id = _store().record_evidence(skill_id, "agent", args.get("worker_id") or "agent",
                                           args.get("evidence_type") or "challenge", args.get("summary") or "")
    return {"evidence_id": evidence_id, "actor_type": "agent",
            "message": "Recorded as agent work; it cannot award learner mastery or XP."}


def read_evidence_queue(args):
    campaign = _campaign(args.get("campaign_id"))
    return {"campaign_id": campaign["id"], "evidence": _store().evidence_review_queue(campaign["id"])}


def assess_evidence(args):
    campaign = _campaign(args.get("campaign_id"))
    evidence_id = whole_number(args.get("evidence_id"), "evidence_id")
    row = _store()._conn().execute(
        "SELECT e.id FROM academy_evidence e JOIN academy_skills s ON s.id=e.skill_id "
        "WHERE e.id=? AND s.campaign_id=?", (evidence_id, campaign["id"])).fetchone()
    if not row:
        raise ToolError("That learner evidence wasn't found in this campaign.")
    rubric_results = args.get("rubric_results") or {}
    misconceptions = args.get("misconceptions") or []
    if not isinstance(rubric_results, dict) or not isinstance(misconceptions, list):
        raise ToolError("rubric_results must be an object and misconceptions must be a list.")
    try:
        result = _store().assess(
            evidence_id, args.get("worker_id") or "", whole_number(args.get("mastery"), "mastery"),
            args.get("reason") or "", rubric_results=rubric_results, misconceptions=misconceptions,
            review_on=args.get("review_on") or "")
    except ValueError as exc:
        raise ToolError(str(exc)) from exc
    return {"campaign_id": campaign["id"], "evidence_id": evidence_id, **result}


def read_rewards(args):
    campaign = _campaign(args.get("campaign_id"))
    after_id = whole_number(args.get("after_id") or 0, "after_id")
    return {"campaign_id": campaign["id"], "rewards": _store().reward_events(campaign["id"], after_id)}


STRUCTURED_HELP = (
    "Sort the topic into six evidence-based slots (docs/academy_pedagogy_guide.md); shown only after independent review. "
    "epitome {model: one-sentence mental model, stakes: what goes wrong, link: tie to the prior chapter}; "
    "terms [3-5 {term, plain}] shown before slide 1; "
    "slides [{title, body}] one idea each, 70 words or fewer; "
    "visual {kind: flow|timeline|compare, steps: [2-6 short labels], caption} drawn as an inline diagram; "
    "contrast {breaks: what actually breaks, stops: what stops it}; "
    "check {question, options, answer, explanation} instant-feedback retrieval check; hints [3 hints, gentlest first]; scenario {input, observed, consequence}.")


def tools():
    campaign_id = {"type": "integer", "description": "From academy_campaign_create or academy_campaign_read."}
    worker = {"type": "string", "description": "The agent worker id, retained for provenance."}
    return ToolSet("academy", [
        Tool("academy_campaign_create", "Create an Academy campaign",
             "Create or return the Academy campaign linked to an Assistant project. It never copies project tasks.",
             create_campaign, {"project_id": {"type": "integer"}, "title": {"type": "string"},
                               "depth": {"type": "string", "enum": ["survey", "working", "deep"]},
                               "track": {"type": "string"}, "summary": {"type": "string"},
                               "storyline": {"type": "object"}},
             ("project_id", "title")),
        Tool("academy_campaign_read", "Read an Academy campaign",
             "Read its prerequisite skills, accepted quests, mastery, XP and learner/agent boundary.",
             read_campaign, {"campaign_id": campaign_id}, ("campaign_id",), read_only=True),
        Tool("academy_quest_review_queue", "Read proposed Academy quests",
             "Read the complete proposed lessons, challenges, simulation alternatives and sources before independent technical and safety review.",
             read_review_queue, {"campaign_id": campaign_id}, ("campaign_id",), read_only=True),
        Tool("academy_quest_propose", "Propose an Academy quest",
             "Add one versioned quest directly to a campaign. A different worker must review it before learners see it.",
             propose_quest, {"campaign_id": campaign_id, "research_task_id": {"type": "integer"},
                             "skill_key": {"type": "string"}, "title": {"type": "string"},
                             "goal": {"type": "string"}, "prerequisites": {"type": "array", "items": {"type": "string"}},
                             "target_mastery": {"type": "integer", "minimum": 1, "maximum": 4},
                             "safety": {"type": "boolean"}, "rubric_version": {"type": "string"},
                             "quest_version": {"type": "integer", "minimum": 1},
                             "lesson": {"type": "string"}, "challenge": {"type": "string"},
                             "simulation": {"type": "string"},
                             "sources": {"type": "array", "items": {"type": "string"}}, "worker_id": worker,
                             "chapter_order": {"type": "integer", "minimum": 0}, "story_beat": {"type": "string"},
                             "structured": {"type": "object", "description": STRUCTURED_HELP}},
             ("campaign_id", "skill_key", "title", "goal", "lesson", "challenge", "simulation", "worker_id")),
        Tool("academy_quest_review", "Review an Academy quest",
             "A different worker accepts or rejects a proposed quest after technical and safety review.", review_quest,
             {"campaign_id": campaign_id, "quest_id": {"type": "integer"}, "worker_id": worker,
              "accepted": {"type": "boolean"}}, ("campaign_id", "quest_id", "worker_id")),
        Tool("academy_evidence_review_queue", "Read learner evidence awaiting review",
             "Read submitted learner evidence with the accepted lesson, exercise, rubric version and sources for independent assessment.",
             read_evidence_queue, {"campaign_id": campaign_id}, ("campaign_id",), read_only=True),
        Tool("academy_evidence_assess", "Assess learner evidence",
             "Independently assess existing learner-submitted evidence. This cannot submit or invent learner evidence.",
             assess_evidence, {"campaign_id": campaign_id, "evidence_id": {"type": "integer"},
                               "worker_id": worker, "mastery": {"type": "integer", "minimum": 0, "maximum": 4},
                               "reason": {"type": "string"}, "rubric_results": {"type": "object"},
                               "misconceptions": {"type": "array", "items": {"type": "string"}},
                               "review_on": {"type": "string"}},
             ("campaign_id", "evidence_id", "worker_id", "mastery", "reason")),
        Tool("academy_reward_events_read", "Read Academy reward events",
             "Read persistent, deduplicated text rewards. A future celebration presenter can consume the same events.",
             read_rewards, {"campaign_id": campaign_id,
                            "after_id": {"type": "integer", "description": "Return events after this id."}},
             ("campaign_id",), read_only=True),
        Tool("academy_agent_work_record", "Record related agent work",
             "Record agent-completed project work separately. It can never change learner mastery or earn learner XP.",
             record_agent_work, {"campaign_id": campaign_id, "skill_id": {"type": "integer"},
                                 "worker_id": worker, "evidence_type": {"type": "string"},
                                 "summary": {"type": "string"}},
             ("campaign_id", "skill_id", "worker_id", "summary")),
    ])
