"""Narrow connector tools for building and checking reviewed Academy campaigns."""

import json

from core.connector.tools import Tool, ToolError, ToolSet, site_url, whole_number
from database import get_current_user_id

from . import classes as academy_classes
from .store import AcademyStore
from .grader import material


_state = {"db": None, "research": None, "report_filer": None}

FEEDBACK_CATEGORIES = ("clarity", "challenge", "assignment", "examples", "hints", "rubric", "accuracy", "pacing", "other")
REPORT_PRIORITIES = ("low", "normal", "high")

CHAT_SAFE_TOOLS = frozenset({
    "academy_campaign_read",
    "academy_lesson_read",
    "academy_evidence_read",
    "academy_reward_events_read",
    "academy_report_lesson_improvement",
    "academy_feedback_record",
    "academy_feedback_list",
})

CHAT_NOTES = """Academy (lessons, class assignment mockups, and reviews on /academy*):
- Before discussing a question or recording feedback, call academy_lesson_read with the current page's campaign_id + skill_id
  (or class_slug + assignment_slug on /academy/classes/... pages). On a review page, call academy_evidence_read too.
- Help talk through confusing wording, concepts, examples, or assignment rubrics. Never award mastery, change XP, or invent grades.
- Discuss freely. Only when explicitly asked to save chapter or review feedback, call academy_feedback_record.
  Include evidence_id for review feedback. Only when asked to file a Studio change, call
  academy_report_lesson_improvement to turn their input directly into an executable Studio report (with a short summary, clear
  what-to-change description, and concrete done_when verification criteria). Reply concisely with the created Studio report # and link."""


def configure(database, research_records=None, report_filer=None):
    _state.update(db=database, research=research_records, report_filer=report_filer)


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
    campaign = _campaign(args.get("campaign_id"))
    for skill in campaign["skills"]:
        quest = skill["quest"]
        if quest:
            data = AcademyStore.load_json(quest["structured_json"], {})
            quest["structured_json"] = json.dumps(_strip_private_rubric(data))
    return {"campaign": campaign}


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


def _strip_private_rubric(structured):
    if not isinstance(structured, dict):
        return {}
    cleaned = dict(structured)
    if isinstance(cleaned.get("rubric"), dict):
        rubric = dict(cleaned["rubric"])
        rubric.pop("model_answer", None)
        cleaned["rubric"] = rubric
    return cleaned


def read_lesson(args):
    """Read either an owned live campaign chapter or a mocked-up class assignment safely for chat."""
    uid = get_current_user_id()
    class_slug = str(args.get("class_slug") or "").strip()
    assignment_slug = str(args.get("assignment_slug") or "").strip()
    if class_slug:
        course, assignment, prev_item, next_item = academy_classes.get_assignment(class_slug, assignment_slug)
        if not course or not assignment:
            raise ToolError("That Academy class assignment wasn't found.")
        reports = _store().lesson_feedback_for(uid, class_slug=class_slug, assignment_slug=assignment_slug)
        return {
            "kind": "assignment",
            "class": {"slug": course["slug"], "title": course["title"], "track": course["track"], "status": course["status"]},
            "assignment": assignment,
            "previous": prev_item["slug"] if prev_item else "",
            "next": next_item["slug"] if next_item else "",
            "lesson_reports": reports,
            "page": site_url(f"/academy/classes/{course['slug']}/assignment/{assignment['slug']}"),
        }
    campaign = _campaign(args.get("campaign_id"))
    skill_id = whole_number(args.get("skill_id"), "skill_id")
    skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None)
    if not skill:
        raise ToolError("That chapter wasn't found in this campaign.")
    quest = dict(skill["quest"]) if skill.get("quest") else None
    structured = {}
    if quest:
        structured = _strip_private_rubric(AcademyStore.load_json(quest.get("structured_json"), {}))
        quest.pop("structured_json", None)
    reports = _store().lesson_feedback_for(uid, campaign_id=campaign["id"], skill_id=skill_id)
    return {
        "kind": "chapter",
        "campaign": {"id": campaign["id"], "title": campaign["title"], "depth": campaign.get("depth", "working")},
        "skill": {
            "id": skill["id"], "skill_key": skill["skill_key"], "title": skill["title"], "goal": skill["goal"],
            "mastery": skill["mastery"], "target_mastery": skill["target_mastery"],
            "available": skill["available"], "prerequisites": skill["prerequisites"],
        },
        "quest": quest,
        "structured": structured,
        "lesson_reports": reports,
        "page": site_url(f"/academy/{campaign['id']}/chapter/{skill['id']}"),
    }


def read_evidence(args):
    """Read one owned learner evidence submission and its chapter context."""
    campaign = _campaign(args.get("campaign_id"))
    evidence_id = whole_number(args.get("evidence_id"), "evidence_id")
    evidence = _store().evidence_for(get_current_user_id(), campaign["id"], evidence_id)
    if not evidence:
        raise ToolError("That Academy evidence record wasn't found.")
    skill = next((s for s in campaign["skills"] if s["id"] == evidence["skill_id"]), None)
    quest = _store().attempt_quest(skill, evidence)
    context = material(campaign["id"], quest)
    return {
        "chapter": context if evidence["assessor"] else _strip_private_rubric(context),
        "campaign_id": campaign["id"],
        "campaign_title": campaign["title"],
        "skill": {"id": skill["id"], "title": skill["title"], "goal": skill["goal"]} if skill else None,
        "evidence": evidence,
        "page": site_url(f"/academy/{campaign['id']}/review/{evidence_id}"),
    }


def record_feedback(args):
    campaign = _campaign(args.get("campaign_id"))
    skill_id = whole_number(args.get("skill_id"), "skill_id")
    uid = get_current_user_id()
    if not any(s["id"] == skill_id for s in campaign["skills"]):
        raise ToolError("That chapter wasn't found in this campaign.")
    evidence_id = None
    if args.get("evidence_id") is not None:
        evidence_id = whole_number(args["evidence_id"], "evidence_id")
        evidence = _store().evidence_for(uid, campaign["id"], evidence_id)
        if not evidence or evidence["skill_id"] != skill_id:
            raise ToolError("That attempt does not belong to this chapter.")
    text = AcademyStore._clean_text(args.get("feedback"), 4000)
    category = args.get("category") or "other"
    if not text or category not in FEEDBACK_CATEGORIES:
        raise ToolError("Supply feedback and a valid category.")
    return _store().record_lesson_feedback(
        uid, target_kind="review" if evidence_id else "chapter", summary=text[:120], what=text,
        campaign_id=campaign["id"], skill_id=skill_id, evidence_id=evidence_id, category=category)


def list_feedback(args):
    campaign = _campaign(args.get("campaign_id"))
    return {"feedback": _store().lesson_feedback_for(get_current_user_id(), campaign_id=campaign["id"], limit=50)}


def report_lesson_improvement(args):
    """Turn learner input from Academy lesson chat into an executable Studio report linked to the lesson."""
    uid = get_current_user_id()
    summary = " ".join(str(args.get("summary") or "").split())[:120]
    what = str(args.get("what") or "").strip()[:4000]
    if not summary:
        raise ToolError("Give a short summary of the lesson improvement.")
    if not what:
        raise ToolError("Describe what needs to improve in the lesson.")
    category = str(args.get("category") or "other").strip().lower()
    if category not in FEEDBACK_CATEGORIES:
        category = "other"
    priority = str(args.get("priority") or "normal").strip().lower()
    if priority not in REPORT_PRIORITIES:
        raise ToolError(f"priority is one of: {', '.join(REPORT_PRIORITIES)}.")

    class_slug = str(args.get("class_slug") or "").strip()
    assignment_slug = str(args.get("assignment_slug") or "").strip()
    campaign_id = None
    skill_id = None
    evidence_id = None
    target_kind = "chapter"

    if class_slug:
        target_kind = "assignment"
        course, assignment, _, _ = academy_classes.get_assignment(class_slug, assignment_slug)
        if not course or not assignment:
            raise ToolError("That Academy class assignment wasn't found.")
        page_url = f"/academy/classes/{course['slug']}/assignment/{assignment['slug']}"
        target_label = f"{course['title']} — Assignment {assignment['number']}: {assignment['title']}"
        done_when = str(args.get("done_when") or "").strip()[:2000] or (
            f"1) Update assignment `{assignment['slug']}` in `apps/academy/content/classes_catalog.json` to address: "
            f"{summary}. 2) Verify `{page_url}` renders the improved brief/deliverable/rubric cleanly and Academy + "
            f"design/public checks pass."
        )
        details = "\n".join([
            f"- Source: Academy in-lesson chat (`{page_url}`)",
            f"- Target: Class mockup `{course['slug']}` ({course['title']}), Assignment #{assignment['number']} `{assignment['slug']}` ({assignment['title']})",
            f"- Category: `{category}`",
            f"- File to edit: `apps/academy/content/classes_catalog.json` (and `apps/academy/templates/academy_assignment.html` if UI changes are requested)",
            f"- Current objective: {assignment.get('objective', '')}",
            f"- Current deliverable: {assignment.get('deliverable', '')}",
            "- Current rubric criteria:",
            *[f"  - {item}" for item in (assignment.get("rubric") or [])],
            "- Verification: run `python -m unittest tests.test_academy_classes_and_chat tests.test_academy_redesign tests.test_design_rules` and `python scripts/check_public_files.py`.",
        ])
    else:
        campaign = _campaign(args.get("campaign_id"))
        campaign_id = campaign["id"]
        skill_id = whole_number(args.get("skill_id"), "skill_id")
        skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None)
        if not skill:
            raise ToolError("That chapter wasn't found in this campaign.")
        if args.get("evidence_id") is not None:
            evidence_id = whole_number(args.get("evidence_id"), "evidence_id")
            ev = _store().evidence_for(uid, campaign_id, evidence_id)
            if not ev or ev["skill_id"] != skill_id:
                raise ToolError("That evidence record doesn't belong to this chapter.")
        page_url = (f"/academy/{campaign_id}/review/{evidence_id}" if evidence_id
                    else f"/academy/{campaign_id}/chapter/{skill_id}")
        target_label = f"{campaign['title']} — {skill['title']}"
        quest = skill.get("quest") or {}
        done_when = str(args.get("done_when") or "").strip()[:2000] or (
            f"1) Update chapter `{skill['skill_key']}` (`{skill['title']}`) in campaign #{campaign_id} to address: "
            f"{summary} (via revised content + independent review boundary). 2) Verify `{page_url}` reflects the "
            f"improvement and Academy + pedagogy/design tests pass."
        )
        details = "\n".join([
            f"- Source: Academy in-lesson chat (`{page_url}`)",
            f"- Target: Campaign #{campaign_id} ({campaign['title']}), Skill #{skill_id} (`{skill['skill_key']}`: {skill['title']})",
            f"- Quest revision: id={quest.get('id') or 'none'}, finding={quest.get('finding_id') or 'none'} v{quest.get('finding_version') or 'none'}",
            f"- Related evidence: #{evidence_id}" if evidence_id else "- Related evidence: none",
            f"- Category: `{category}`",
            f"- Current goal: {skill.get('goal', '')}",
            f"- Current challenge: {(quest.get('challenge') or '')[:500]}",
            "- Implementation notes: update the chapter's source content (e.g. `apps/academy/content/`) and/or lesson presentation templates while preserving Academy's independent-review and mastery boundaries.",
            "- Verification: run `python -m unittest tests.test_academy_redesign tests.test_academy_pedagogy tests.test_academy_security_campaign tests.test_design_rules` and `python scripts/check_public_files.py`.",
        ])

    title = f"[Academy] {target_label[:60]}: {summary}"[:120]
    raw_feedback = "\n".join([
        "Filed from Academy in-lesson chat for Curtis.",
        "",
        "## What he wants",
        what,
        "",
        "## How he'll know it works",
        done_when,
        "",
        "## Details (data, examples, constraints)",
        details,
    ])

    db = _state["db"]
    user = db.get_user_by_id(uid)
    reporter = (dict(user).get("display_name") or dict(user).get("name") or "Curtis") if user else "Curtis"

    def create_report():
        return db.add_app_feedback_report(
            title=title,
            area="Academy",
            page_url=page_url[:300],
            page_title=f"Academy: {target_label[:80]}",
            reporter_name=f"Academy Chat (for {reporter})",
            reporter_email="",
            raw_feedback=raw_feedback,
        )

    filer = _state.get("report_filer")
    if filer is not None:
        try:
            result = filer(
                db=db,
                title=title,
                detail=raw_feedback,
                area="Academy",
                source="academy_chat",
                priority=priority,
                create=create_report,
                add_to=args.get("add_to"),
                new_anyway=args.get("new_anyway") or "",
            )
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
    else:
        rid = create_report()
        result = {"created": True, "report_id": rid, "matches": [], "after": [], "message": "Sent to Dieter Studio."}

    report_id = result.get("report_id") or result.get("merged_into")

    feedback = None
    if report_id is not None:
        feedback = _store().record_lesson_feedback(
            uid,
            target_kind=target_kind,
            campaign_id=campaign_id,
            skill_id=skill_id,
            evidence_id=evidence_id,
            class_slug=class_slug,
            assignment_slug=assignment_slug,
            category=category,
            summary=summary,
            what=what,
            done_when=done_when,
            report_id=report_id,
        )

    response = dict(result)
    if report_id is not None:
        response["report_id"] = report_id
        response["url"] = site_url(f"/apps/issues/{report_id}")
    if feedback is not None:
        response["feedback_id"] = feedback["id"]
    response["target"] = target_label
    return response


STRUCTURED_HELP = (
    "Sort the topic into six evidence-based slots (docs/academy_pedagogy_guide.md); shown only after independent review. "
    "epitome {model: one-sentence mental model, stakes: what goes wrong, link: tie to the prior chapter}; "
    "terms [3-5 {term, plain}] shown before slide 1; "
    "slides [{title, body}] one idea each, 70 words or fewer; "
    "visual {kind: flow|timeline|compare, steps: [2-6 short labels], caption} drawn as an inline diagram; "
    "contrast {breaks: what actually breaks, stops: what stops it}; "
    "check {question, options, answer, explanation} instant-feedback retrieval check; hints [3 hints, gentlest first]; scenario {input, observed, consequence}. "
    "Optional rubric {model_answer (1-1200 characters), criteria (2-6 distinct checks of 1-240 characters each)}.")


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
        Tool("academy_lesson_read", "Read an Academy chapter or class assignment",
             "Read the current user's accepted chapter (campaign_id + skill_id) or a mocked-up class assignment "
             "(class_slug + assignment_slug), including any lesson improvement reports already filed.",
             read_lesson, {
                 "campaign_id": campaign_id,
                 "skill_id": {"type": "integer", "description": "Chapter/skill ID from the page URL."},
                 "class_slug": {"type": "string", "description": "Mocked-up class slug from /academy/classes/<slug>."},
                 "assignment_slug": {"type": "string", "description": "Assignment slug from /assignment/<slug>."},
             }, (), read_only=True),
        Tool("academy_evidence_read", "Read an Academy evidence submission",
             "Read one owned learner evidence submission and its chapter context on a review page.",
             read_evidence, {
                 "campaign_id": campaign_id,
                 "evidence_id": {"type": "integer", "description": "Evidence ID from the review page URL."},
             }, ("campaign_id", "evidence_id"), read_only=True),
        Tool("academy_feedback_record", "Save Academy feedback",
             "Only on explicit request, save a chapter or review comment without filing a Studio report.",
             record_feedback, {"campaign_id": campaign_id, "skill_id": {"type": "integer"},
                               "evidence_id": {"type": "integer"}, "feedback": {"type": "string"},
                               "category": {"type": "string", "enum": list(FEEDBACK_CATEGORIES)}},
             ("campaign_id", "skill_id", "feedback")),
        Tool("academy_feedback_list", "Read Academy feedback", "Read the latest 50 campaign comments.",
             list_feedback, {"campaign_id": campaign_id}, ("campaign_id",), read_only=True),
        Tool("academy_report_lesson_improvement", "Turn lesson feedback into an executable Studio report",
             "File an executable Studio report in the Academy area from the learner's input on how a chapter or "
             "class assignment needs to improve. Links the Studio report back to the lesson page. Cannot award mastery.",
             report_lesson_improvement, {
                 "campaign_id": campaign_id,
                 "skill_id": {"type": "integer", "description": "For live campaign chapters."},
                 "evidence_id": {"type": "integer", "description": "Optional evidence ID when filing from a review page."},
                 "class_slug": {"type": "string", "description": "For class assignment mockups."},
                 "assignment_slug": {"type": "string", "description": "For class assignment mockups."},
                 "summary": {"type": "string", "description": "Short crisp title for the improvement."},
                 "what": {"type": "string", "description": "Exactly what the learner wants changed in the lesson/assignment."},
                 "done_when": {"type": "string", "description": "Concrete verification checks proving the improvement is done."},
                 "category": {"type": "string", "enum": list(FEEDBACK_CATEGORIES)},
                 "priority": {"type": "string", "enum": list(REPORT_PRIORITIES)},
                 "add_to": {"type": "integer", "description": "Optional duplicate candidate Studio report ID to append to."},
                 "new_anyway": {"type": "string", "description": "Optional one-line reason if distinct from a matching report."},
             }, ("summary", "what")),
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
