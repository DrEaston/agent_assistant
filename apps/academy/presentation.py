"""Plain-data views for Academy pages (Studio #412).

Everything here is deterministic and read-only: it reshapes accepted quest text and campaign records
for display. It never writes, grades, or invents a correct answer. Templates escape every value.
"""

import re
import textwrap

from markupsafe import Markup, escape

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


SLIDE_WORD_LIMIT = 70
MAX_CHIPS = 5


def _words(blocks):
    return sum(len(v.split()) if k == "text" else sum(len(i.split()) for i in v) if k == "list" else 0 for k, v in blocks)


def _segment(slides):
    """Prefer sentence and item boundaries. Only split a single oversize unit by word."""
    out = []
    for s in slides:
        if _words(s["blocks"]) <= SLIDE_WORD_LIMIT:
            out.append(s); continue
        current, count = [], 0
        title = s["title"]
        for kind, value in s["blocks"]:
            if kind == "code":
                current.append((kind, value))
                continue
            units = value if kind == "list" else _SENTENCE.split(value)
            new_block = True
            for unit in units:
                words = unit.split()
                for start in range(0, len(words), SLIDE_WORD_LIMIT):
                    chunk = words[start:start + SLIDE_WORD_LIMIT]
                    if count + len(chunk) > SLIDE_WORD_LIMIT:
                        out.append({"title": title, "blocks": current})
                        title = f"{s['title']} (cont.)"
                        current, count, new_block = [], 0, True
                    piece = " ".join(chunk)
                    if new_block:
                        current.append((kind, [piece] if kind == "list" else piece))
                        new_block = False
                    elif kind == "list":
                        current[-1][1].append(piece)
                    else:
                        current[-1] = (kind, current[-1][1] + " " + piece)
                    count += len(chunk)
        if current:
            out.append({"title": title, "blocks": current})
    return out


def diagram_svg(steps, kind="flow", caption=""):
    """Deterministic inline SVG: boxes joined by arrows (flow), a dated line (timeline) or two columns (compare).
    Every label is escaped; styling is by class so light and dark themes both work. No scripts, no external files."""
    steps = [str(x)[:80] for x in steps if str(x).strip()][:6]
    if len(steps) < 2:
        return Markup("")

    def label(text, x, y, width, cls):
        lines = textwrap.wrap(text, width=width // 7, max_lines=4, placeholder="…")
        top = y + 4 - 7 * (len(lines) - 1)
        return "".join(f'<text class="{cls}" x="{x}" y="{top + 14 * i}" text-anchor="middle">{escape(l)}</text>'
                       for i, l in enumerate(lines))
    n, box_w, gap, h = len(steps), 132, 36, 96
    parts = []
    if kind == "compare":
        half = steps[: (n + 1) // 2], steps[(n + 1) // 2:]
        width = 2 * box_w + gap
        for col, items in enumerate(half):
            x = col * (box_w + gap)
            for row, item in enumerate(items):
                y = row * 80 + 4
                parts.append(f'<rect class="dg-box dg-{"before" if col == 0 else "after"}" x="{x}" y="{y}" width="{box_w}" height="72" rx="8"/>')
                parts.append(label(item, x + box_w // 2, y + 36, box_w, "dg-text"))
        height = len(half[0]) * 80
    else:
        width = n * box_w + (n - 1) * gap
        height = h
        for i, item in enumerate(steps):
            x = i * (box_w + gap)
            parts.append(f'<rect class="dg-box" x="{x}" y="4" width="{box_w}" height="{h - 8}" rx="8"/>')
            if kind == "timeline":
                parts.append(f'<circle class="dg-dot" cx="{x + 14}" cy="18" r="6"/>')
            parts.append(label(item, x + box_w // 2, 54 if kind == "timeline" else 48, box_w, "dg-text"))
            if i < n - 1:
                ax = x + box_w
                parts.append(f'<path class="dg-arrow" d="M{ax + 4} {h // 2} H{ax + gap - 6} M{ax + gap - 12} {h // 2 - 5} L{ax + gap - 5} {h // 2} L{ax + gap - 12} {h // 2 + 5}"/>')
    text = escape(caption or (" / " if kind == "compare" else " then ").join(steps))
    return Markup(f'<figure class="academy-diagram"><svg viewBox="0 0 {width} {height}" role="img" aria-label="{text}" '
                  f'preserveAspectRatio="xMidYMid meet">{"".join(parts)}</svg>'
                  f'<figcaption class="small muted">{text}</figcaption></figure>')


def _auto_steps(scenario, blocks):
    """Steps for a diagram taken only from words already in the reviewed lesson."""
    if scenario:
        return "flow", ["Input: " + scenario["input"], "Seen: " + scenario["observed"], "Cost: " + scenario["consequence"]]
    for kind, value in blocks:
        if kind == "text":
            trace = re.findall(r"\bt\s*=\s*\d[^;\n]*?(?:\.(?=\s)|(?=;|\n|$|\s+(?:at )?t\s*=))", value, re.I)
            if 2 <= len(trace) <= 6:
                return "timeline", trace
    for kind, value in blocks:
        if kind == "list" and 2 <= len(value) <= 6:
            return "flow", value
    return None, []


def _reviewed_contrast(text):
    """Only reuse an explicitly labelled pair. An exercise isn't necessarily a failure."""
    pair = re.search(r"^What actually breaks:[ \t]*(.+)\r?\nWhat stops it:[ \t]*(.+)$", text, re.I | re.M)
    if pair and all(part.strip() for part in pair.groups()):
        return {"breaks": pair[1].strip(), "stops": pair[2].strip()}


def _short(text, limit=70):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "\u2026"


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
    sentences = _SENTENCE.split(lesson.strip() or skill["goal"])
    if not check and not fallback_check:
        fallback_check = {"kind": "reveal", "question": "What was the main idea? Recall it before comparing.",
                          "reveal": sentences[0]}
    hints = list(structured.get("hints") or [])[:3]
    defaults = [f"Goal: {skill['goal']}", "Identify the key observation in the example.",
                "Look back at this part of the lesson: " + sentences[0]]
    if len(sentences) > 1:
        defaults[1] = "Start here: " + sentences[0]
        defaults[2] = "Also check: " + sentences[-1]
    hints.extend(defaults[len(hints):])
    simulation_blocks = _blocks(simulation)
    contrast = structured.get("contrast")
    if not contrast and scenario:
        contrast = {"breaks": f"{scenario['observed']} {scenario['consequence']}", "stops": skill["goal"]}
    if not contrast:
        contrast = _reviewed_contrast(simulation) or _reviewed_contrast(lesson)
    if structured.get("visual"):
        diagram_kind, steps = structured["visual"]["kind"], structured["visual"]["steps"]
    else:
        diagram_kind, steps = _auto_steps(scenario, simulation_blocks + [b for s in slides for b in s["blocks"]])
        if not steps and contrast:
            diagram_kind, steps = "compare", [contrast["breaks"], contrast["stops"]]
        if not steps and simulation.strip() and skill["goal"].strip():
            diagram_kind, steps = "compare", ["Example: " + simulation, "Goal: " + skill["goal"]]
    slides = _segment(slides)
    diagram = diagram_svg([_short(x) for x in steps], diagram_kind or "flow", (structured.get("visual") or {}).get("caption", "")) if steps else None
    epitome = structured.get("epitome") or {"model": skill["goal"], "stakes": (scenario or {}).get("consequence", ""),
                                            "link": ""}
    return {"epitome": epitome, "diagram": diagram, "contrast": contrast, "terms": terms[:MAX_CHIPS], "slides": slides, "scenario": scenario, "check": check, "fallback_check": fallback_check,
            "hints": hints, "challenge_blocks": _blocks(challenge), "simulation_blocks": simulation_blocks,
            "sources": quest.get("sources") or [], "minutes": reading_minutes(lesson)}
