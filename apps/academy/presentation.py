"""Plain-data views for Academy pages (Studio #412).

Everything here is deterministic and read-only: it reshapes accepted quest text and campaign records
for display. It never writes, grades, or invents a correct answer. Templates escape every value.
"""

import re

from .store import AcademyStore

TRACKS = ("AI Security & Safety", "Machine Learning & Neuroscience", "Systems & Hardware", "Other")
_TRACK_WORDS = (
    ("AI Security & Safety", ("security", "safety", "ssrf", "iam", "idor", "injection", "threat", "attack", "vulnerab", "secure", "auth", "coded systems")),
    ("Machine Learning & Neuroscience", ("denois", "calcium", "neuro", "model", "machine learning", "noise2self", "psnr", "training", "network", "imaging", "ai ")),
    ("Systems & Hardware", ("porsche", "hardware", "engine", "vehicle", "roof", "sensor", "firmware", "circuit", "control", "embedded", "system")),
)
WORDS_PER_MINUTE = 200

GLOSSARY = {
    "ssrf": "Server-side request forgery: tricking a server into making a web request on the attacker's behalf.",
    "iam": "Identity and access management: the rules for who may do what in a system.",
    "idor": "Insecure direct object reference: changing an ID in a link to reach someone else's data.",
    "rls": "Row-level security: database rules that decide which rows each user may see.",
    "noise2self": "A way to train a denoiser using only noisy images, by hiding some pixels and predicting them from the rest.",
    "mse": "Mean squared error: the average of the squared differences between a prediction and the truth. Lower is better.",
    "psnr": "Peak signal-to-noise ratio: a score of how close an image is to a clean one. Higher is better.",
    "closed-loop": "A control setup that measures its own output and adjusts the input to correct errors.",
    "feedback": "Using a measurement of what a system did to adjust what it does next.",
    "prompt injection": "Hidden instructions in text an AI reads that try to make it ignore its real instructions.",
    "denoiser": "A model that removes random noise from a signal or image to recover what is underneath.",
    "mastery": "Your reviewed level in a skill, from 0 to 4. Only an independent review changes it.",
}


def _slug(text):
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def track_for(campaign):
    saved = (campaign.get("track") or "").strip()
    if saved:
        return saved
    text = " ".join([campaign.get("title") or ""] + [s.get("goal") or "" for s in campaign.get("skills", [])] +
                    [s.get("title") or "" for s in campaign.get("skills", [])]).lower() + " "
    for track, words in _TRACK_WORDS:
        if any(w in text for w in words):
            return track
    return "Other"


def reading_minutes(text):
    words = len((text or "").split())
    return max(1, round(words / WORDS_PER_MINUTE)) if words else 0


def ordered_chapters(campaign):
    """Skills in prerequisite order; chapter_order then id break ties. Cycles and missing keys stay unlocked-by-record
    (available is never changed here); skills that cannot be ordered are appended in stable order."""
    skills = sorted(campaign.get("skills", []), key=lambda s: (s.get("chapter_order") or 0, s["id"]))
    by_key = {s["skill_key"]: s for s in skills}
    placed, order, remaining = set(), [], list(skills)
    while remaining:
        ready = [s for s in remaining if all(k in placed or k not in by_key for k in s["prerequisites"])]
        if not ready:
            ready = [remaining[0]]  # cycle: keep going in stable order without touching availability
        nxt = ready[0]
        order.append(nxt); placed.add(nxt["skill_key"]); remaining.remove(nxt)
    chapters = []
    for number, skill in enumerate(order, 1):
        links = [by_key[k] for k in skill["prerequisites"] if k in by_key]
        missing = [k for k in skill["prerequisites"] if k not in by_key]
        unmet = [p for p in links if p["mastery"] < 2]
        chapters.append({
            "number": number, "skill": skill, "id": skill["id"], "title": skill["title"], "goal": skill["goal"],
            "beat": skill.get("story_beat") or "",
            "builds_on": [{"title": p["title"], "goal": p["goal"], "number": None} for p in links],
            "starting_point": not skill["prerequisites"],
            "unmet": [p["title"] for p in unmet], "missing": missing,
            "accepted": bool(skill.get("quest")),
            "pending_review": bool(skill.get("pending")),
            "mastered": skill["mastery"] >= skill["target_mastery"],
            "minutes": reading_minutes(" ".join(filter(None, [(skill.get("quest") or {}).get("lesson"),
                                                              (skill.get("quest") or {}).get("challenge")]))),
        })
    number_of = {c["skill"]["skill_key"]: c["number"] for c in chapters}
    for c in chapters:
        for link, p in zip(c["builds_on"], [k for k in c["skill"]["prerequisites"] if k in number_of]):
            link["number"] = number_of[p]
    return chapters


def resume_target(campaign):
    """First available accepted chapter below its mastery target, in chapter order."""
    for c in ordered_chapters(campaign):
        s = c["skill"]
        if s["available"] and c["accepted"] and s["mastery"] < s["target_mastery"]:
            return c
    return None


def summarize(campaign):
    chapters = ordered_chapters(campaign)
    skills = campaign.get("skills", [])
    mastered = sum(1 for c in chapters if c["mastered"])
    last = max([s.get("last_evidence", 0) for s in skills] or [0])
    return {
        "id": campaign["id"], "title": campaign["title"], "track": track_for(campaign), "depth": campaign.get("depth", "working"),
        "chapters": len(chapters), "mastered": mastered, "xp": sum(s["xp"] for s in skills),
        "percent": round(100 * mastered / len(chapters)) if chapters else 0,
        "minutes": sum(c["minutes"] for c in chapters), "complete": bool(chapters) and mastered == len(chapters),
        "resume": resume_target(campaign), "last_evidence": last,
        "pending": [(s["id"], eid) for s in skills for eid in s.get("pending", [])],
        "summary": campaign.get("summary") or "",
    }


def catalog(campaigns):
    cards = [summarize(c) for c in campaigns]
    present = {c["track"] for c in cards}
    tracks = [t for t in TRACKS if t in present] + sorted(present - set(TRACKS))
    active = [c for c in cards if c["resume"]]
    # Existing evidence recency first, then stable id order.
    active.sort(key=lambda c: (-c["last_evidence"], c["id"]))
    return {"cards": cards, "tracks": tracks, "continue": active[0] if active else None}


def mission(campaign):
    summary = campaign.get("summary") or ""
    storyline = AcademyStore.load_json(campaign.get("storyline_json"), {})
    chapters = ordered_chapters(campaign)
    if not summary:
        summary = f"{campaign['title']}: " + "; ".join(c["goal"] for c in chapters if c["goal"])[:400] if chapters else campaign["title"]
    return {"summary": summary, "storyline": str(storyline.get("story") or storyline.get("brief") or "")[:800],
            "chapters": chapters, "summary_card": summarize(campaign)}


# ---------- lesson player ----------

_FENCE = re.compile(r"```[a-zA-Z0-9_-]*\n(.*?)```", re.S)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


def _blocks(text):
    """Split into ordered blocks: ('code', str) | ('list', [str]) | ('text', str). Keeps order."""
    out, pos = [], 0
    for m in _FENCE.finditer(text or ""):
        out += _text_blocks(text[pos:m.start()]); out.append(("code", m.group(1).rstrip())); pos = m.end()
    return out + _text_blocks((text or "")[pos:])


def _text_blocks(chunk):
    out = []
    for para in re.split(r"\n\s*\n", chunk.strip()):
        para = para.strip()
        if not para:
            continue
        lines = para.splitlines()
        if all(re.match(r"\s*([-*]|\d+[.)])\s+", ln) for ln in lines):
            out.append(("list", [re.sub(r"^\s*([-*]|\d+[.)])\s+", "", ln) for ln in lines]))
        else:
            out.append(("text", " ".join(ln.strip() for ln in lines)))
    return out


def _slides_from_text(text, per_slide=3):
    slides, current, count = [], [], 0

    def flush():
        nonlocal current, count
        if current:
            slides.append({"title": "", "blocks": current}); current, count = [], 0
    for kind, value in _blocks(text):
        if kind == "text":
            sentences = [s for s in _SENTENCE.split(value) if s]
            for i in range(0, len(sentences), per_slide):
                flush(); current.append(("text", " ".join(sentences[i:i + per_slide]))); count = 1
                if i + per_slide < len(sentences): flush()
        else:
            if count >= 2: flush()
            current.append((kind, value)); count += 1
    flush()
    return slides


def _term_in(term, text):
    return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.I) is not None


def lesson_view(skill):
    """Build the player's data from the accepted quest. Returns None without an accepted quest."""
    quest = skill.get("quest")
    if not quest:
        return None
    structured = AcademyStore.clean_structured(AcademyStore.load_json(quest.get("structured_json"), {}))
    lesson, challenge, simulation = quest["lesson"], quest["challenge"], quest["simulation"]
    everything = " ".join([skill["title"], skill["goal"], lesson, challenge, simulation])
    terms, seen = [], set()
    for t in structured.get("terms", []):
        terms.append({"term": t["term"], "plain": t["plain"]}); seen.add(t["term"].lower())
    for key in sorted(GLOSSARY, key=len, reverse=True):
        if key not in seen and _term_in(key, everything) and not any(key in s for s in seen):
            terms.append({"term": "Noise2Self" if key == "noise2self" else (key.upper() if len(key) <= 5 else key), "plain": GLOSSARY[key]}); seen.add(key)
    if structured.get("slides"):
        slides = [{"title": s["title"], "blocks": _text_blocks(s["body"]) or [("text", s["body"])]} for s in structured["slides"]]
    else:
        slides = _slides_from_text(lesson)
    if not slides:
        slides = [{"title": "", "blocks": [("text", lesson or skill["goal"])]}]
    for i, s in enumerate(slides, 1):
        s["title"] = s["title"] or f"Idea {i}"
    scenario = structured.get("scenario")
    check = structured.get("check")
    fallback_check = None
    if not check and terms:
        t = terms[0]
        fallback_check = {"kind": "reveal", "question": f"In your own words, what does \"{t['term']}\" mean here? Then compare.",
                          "reveal": t["plain"]}
    hints = list(structured.get("hints") or [])
    if not hints:
        sentences = [s for s in _SENTENCE.split(lesson or "") if s]
        hints = [f"Goal: {skill['goal']}"]
        if sentences: hints.append("Look back at this part of the lesson: " + sentences[0])
        if len(sentences) > 1: hints.append("Also check: " + sentences[-1])
    return {"terms": terms, "slides": slides, "scenario": scenario, "check": check, "fallback_check": fallback_check,
            "hints": hints, "challenge_blocks": _blocks(challenge), "simulation_blocks": _blocks(simulation),
            "sources": quest.get("sources") or [], "minutes": reading_minutes(lesson)}
