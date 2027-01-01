"""Durable Academy records. Tables are created on first use, after database restore."""

import json


class AcademyStore:
    def __init__(self, database):
        self.db = database

    def _conn(self):
        conn = self.db.connect()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS academy_campaigns (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, project_id TEXT NOT NULL, title TEXT NOT NULL,
          depth TEXT NOT NULL DEFAULT 'working', status TEXT NOT NULL DEFAULT 'draft', UNIQUE(user_id, project_id));
        CREATE TABLE IF NOT EXISTS academy_skills (
          id INTEGER PRIMARY KEY, campaign_id INTEGER NOT NULL, skill_key TEXT NOT NULL, title TEXT NOT NULL,
          goal TEXT NOT NULL, prerequisites TEXT NOT NULL DEFAULT '[]', target_mastery INTEGER NOT NULL DEFAULT 2,
          safety INTEGER NOT NULL DEFAULT 0, rubric_version TEXT NOT NULL, mastery INTEGER NOT NULL DEFAULT 0,
          xp INTEGER NOT NULL DEFAULT 0, UNIQUE(campaign_id, skill_key));
        CREATE TABLE IF NOT EXISTS academy_quests (
          id INTEGER PRIMARY KEY, skill_id INTEGER NOT NULL, finding_id TEXT NOT NULL, finding_version TEXT NOT NULL,
          lesson TEXT NOT NULL, challenge TEXT NOT NULL, simulation TEXT NOT NULL, sources TEXT NOT NULL DEFAULT '[]',
          proposer TEXT NOT NULL, reviewer TEXT NOT NULL DEFAULT '', disposition TEXT NOT NULL DEFAULT 'proposed',
          UNIQUE(skill_id, finding_id, finding_version));
        CREATE TABLE IF NOT EXISTS academy_evidence (
          id INTEGER PRIMARY KEY, skill_id INTEGER NOT NULL, actor_type TEXT NOT NULL, actor_id TEXT NOT NULL,
          evidence_type TEXT NOT NULL, answer TEXT NOT NULL, hints INTEGER NOT NULL DEFAULT 0,
          rubric_results TEXT NOT NULL DEFAULT '{}', misconceptions TEXT NOT NULL DEFAULT '[]',
          assessor TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS academy_mastery_events (
          id INTEGER PRIMARY KEY, skill_id INTEGER NOT NULL, evidence_id INTEGER NOT NULL, old_level INTEGER NOT NULL,
          new_level INTEGER NOT NULL, rubric_version TEXT NOT NULL, reason TEXT NOT NULL,
          created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS academy_reviews (
          id INTEGER PRIMARY KEY, skill_id INTEGER NOT NULL, evidence_id INTEGER NOT NULL,
          suggested_on TEXT NOT NULL, completed INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS academy_reward_events (
          id INTEGER PRIMARY KEY, campaign_id INTEGER NOT NULL, event_key TEXT NOT NULL,
          reward_type TEXT NOT NULL, title TEXT NOT NULL, message TEXT NOT NULL,
          xp INTEGER NOT NULL DEFAULT 0, skill_key TEXT NOT NULL DEFAULT '',
          payload TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
          UNIQUE(campaign_id, event_key));
        CREATE TABLE IF NOT EXISTS academy_assignment_checks (
          user_id INTEGER NOT NULL, class_slug TEXT NOT NULL, assignment_slug TEXT NOT NULL,
          criterion TEXT NOT NULL, PRIMARY KEY(user_id, class_slug, assignment_slug, criterion));
        CREATE TABLE IF NOT EXISTS academy_lesson_feedback (
          id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, target_kind TEXT NOT NULL,
          campaign_id INTEGER, skill_id INTEGER, evidence_id INTEGER,
          class_slug TEXT NOT NULL DEFAULT '', assignment_slug TEXT NOT NULL DEFAULT '',
          category TEXT NOT NULL DEFAULT 'other', summary TEXT NOT NULL,
          what TEXT NOT NULL, done_when TEXT NOT NULL DEFAULT '',
          report_id INTEGER, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
        """)
        self._add_columns(conn)
        return conn

    # Additive presentation fields (Studio #412). Old rows get empty defaults; nothing is rewritten.
    NEW_COLUMNS = {
        "academy_evidence": (("quest_id", "INTEGER"), ("discussion_parent", "INTEGER")),
        "academy_campaigns": (("track", "TEXT NOT NULL DEFAULT ''"), ("summary", "TEXT NOT NULL DEFAULT ''"),
                              ("storyline_json", "TEXT NOT NULL DEFAULT '{}'")),
        "academy_skills": (("chapter_order", "INTEGER NOT NULL DEFAULT 0"), ("story_beat", "TEXT NOT NULL DEFAULT ''")),
        "academy_quests": (("structured_json", "TEXT NOT NULL DEFAULT '{}'"),),
    }

    def _add_columns(self, conn):
        changed = False
        for table, columns in self.NEW_COLUMNS.items():
            have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
            for name, ddl in columns:
                if name not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"); changed = True
        if changed:
            self.db._commit()

    @staticmethod
    def _clean_text(value, limit):
        return value.strip()[:limit] if isinstance(value, str) else ""

    @classmethod
    def clean_structured(cls, value):
        """Keep only well-typed optional teaching sections; anything malformed is dropped."""
        if not isinstance(value, dict):
            return {}
        out = {}
        terms = [{"term": cls._clean_text(t.get("term"), 60), "plain": cls._clean_text(t.get("plain"), 300)}
                 for t in value.get("terms", []) if isinstance(t, dict)] if isinstance(value.get("terms"), list) else []
        terms = [t for t in terms if t["term"] and t["plain"]][:20]
        if terms: out["terms"] = terms
        if isinstance(value.get("slides"), list):
            slides = [{"title": cls._clean_text(x.get("title"), 120), "body": cls._clean_text(x.get("body"), 1500)}
                      for x in value["slides"] if isinstance(x, dict)]
            slides = [x for x in slides if x["body"]][:20]
            if slides: out["slides"] = slides
        if isinstance(value.get("scenario"), dict):
            sc = {k: cls._clean_text(value["scenario"].get(k), 600) for k in ("input", "observed", "consequence")}
            if all(sc.values()): out["scenario"] = sc
        if isinstance(value.get("check"), dict):
            c = value["check"]; options = [cls._clean_text(o, 200) for o in c.get("options", [])] if isinstance(c.get("options"), list) else []
            options = [o for o in options if o][:6]
            answer = c.get("answer")
            if cls._clean_text(c.get("question"), 400) and len(options) >= 2 and isinstance(answer, int) and 0 <= answer < len(options):
                out["check"] = {"question": cls._clean_text(c["question"], 400), "options": options, "answer": answer,
                                "explanation": cls._clean_text(c.get("explanation"), 600)}
        if isinstance(value.get("epitome"), dict):
            ep = {k: cls._clean_text(value["epitome"].get(k), 300) for k in ("model", "stakes", "link")}
            if ep["model"]: out["epitome"] = ep
        if isinstance(value.get("contrast"), dict):
            ct = {k: cls._clean_text(value["contrast"].get(k), 600) for k in ("breaks", "stops")}
            if all(ct.values()): out["contrast"] = ct
        if isinstance(value.get("visual"), dict) and isinstance(value["visual"].get("steps"), list):
            steps = [cls._clean_text(x, 80) for x in value["visual"]["steps"]]
            steps = [x for x in steps if x][:6]
            kind = value["visual"].get("kind") if value["visual"].get("kind") in ("flow", "timeline", "compare") else "flow"
            if len(steps) >= 2: out["visual"] = {"kind": kind, "caption": cls._clean_text(value["visual"].get("caption"), 160), "steps": steps}
        if isinstance(value.get("hints"), list):
            hints = [cls._clean_text(h, 400) for h in value["hints"]]
            hints = [h for h in hints if h][:5]
            if hints: out["hints"] = hints
        rubric = value.get("rubric")
        if isinstance(rubric, dict):
            model = rubric.get("model_answer")
            criteria = rubric.get("criteria")
            if (isinstance(model, str) and model.strip() and len(model) <= 1200
                    and isinstance(criteria, list) and 2 <= len(criteria) <= 6
                    and all(isinstance(x, str) and x.strip() and len(x) <= 240 for x in criteria)):
                checks = [x.strip() for x in criteria]
                if len(set(checks)) == len(checks):
                    out["rubric"] = {"model_answer": model.strip(), "criteria": checks}
        return out

    @staticmethod
    def load_json(text, default):
        try:
            data = json.loads(text or "")
        except (TypeError, ValueError):
            return default
        return data if isinstance(data, type(default)) else default

    def create_campaign(self, user_id, project_id, title, depth="working", track="", summary="", storyline=None):
        conn = self._conn()
        conn.execute("INSERT OR IGNORE INTO academy_campaigns(user_id,project_id,title,depth,track,summary,storyline_json) VALUES(?,?,?,?,?,?,?)",
                     (user_id, project_id, title, depth, self._clean_text(track, 60), self._clean_text(summary, 800),
                      json.dumps(storyline if isinstance(storyline, dict) else {})))
        self.db._commit()
        return dict(conn.execute("SELECT * FROM academy_campaigns WHERE user_id=? AND project_id=?", (user_id, project_id)).fetchone())

    def add_skill(self, campaign_id, key, title, goal, prerequisites=(), target=2, safety=False, rubric_version="1",
                  chapter_order=0, story_beat=""):
        conn = self._conn()
        conn.execute("""INSERT OR IGNORE INTO academy_skills
          (campaign_id,skill_key,title,goal,prerequisites,target_mastery,safety,rubric_version,chapter_order,story_beat)
          VALUES(?,?,?,?,?,?,?,?,?,?)""",
          (campaign_id, key, title, goal, json.dumps(list(prerequisites)), target, int(safety), rubric_version,
           int(chapter_order) if isinstance(chapter_order, int) else 0, self._clean_text(story_beat, 400)))
        self.db._commit()
        return dict(conn.execute("SELECT * FROM academy_skills WHERE campaign_id=? AND skill_key=?", (campaign_id, key)).fetchone())

    def propose_quest(self, skill_id, finding, proposer):
        if finding.get("review_status") != "accepted":
            raise ValueError("Only independently accepted findings can propose quests")
        conn = self._conn()
        conn.execute("""INSERT OR IGNORE INTO academy_quests
          (skill_id,finding_id,finding_version,lesson,challenge,simulation,sources,proposer,structured_json)
          VALUES(?,?,?,?,?,?,?,?,?)""", (skill_id, str(finding["id"]), str(finding.get("version", "1")),
          finding["lesson"], finding["challenge"], finding["simulation"], json.dumps(finding.get("sources", [])), proposer,
          json.dumps(self.clean_structured(finding.get("structured")))))
        self.db._commit()
        return dict(conn.execute("SELECT * FROM academy_quests WHERE skill_id=? AND finding_id=? AND finding_version=?",
                                 (skill_id, str(finding["id"]), str(finding.get("version", "1")))).fetchone())

    def activate_quest(self, quest_id):
        conn = self._conn()
        conn.execute("UPDATE academy_quests SET disposition='accepted' WHERE id=?", (quest_id,))
        self.db._commit()

    def review_quest(self, quest_id, reviewer, accepted=True):
        conn = self._conn(); quest = conn.execute("SELECT * FROM academy_quests WHERE id=?", (quest_id,)).fetchone()
        if not quest or quest["proposer"] == reviewer:
            raise ValueError("Quest activation requires a different reviewer")
        conn.execute("UPDATE academy_quests SET reviewer=?, disposition=? WHERE id=?",
                     (reviewer, "accepted" if accepted else "rejected", quest_id)); self.db._commit()

    def proposed_quests(self, campaign_id):
        rows = self._conn().execute("""SELECT q.*, s.skill_key, s.title AS skill_title, s.goal,
          s.prerequisites, s.target_mastery, s.safety, s.rubric_version
          FROM academy_quests q JOIN academy_skills s ON s.id=q.skill_id
          WHERE s.campaign_id=? AND q.disposition='proposed' ORDER BY q.id""", (campaign_id,)).fetchall()
        result = []
        for row in rows:
            quest = dict(row)
            quest["sources"] = json.loads(quest["sources"])
            quest["prerequisites"] = json.loads(quest["prerequisites"])
            result.append(quest)
        return result

    def record_evidence(self, skill_id, actor_type, actor_id, evidence_type, answer, hints=0, *,
                        quest_id=None, after=None, discussion_parent=None):
        # A rendered form can create only one successor. Check inside the insert
        # so simultaneous taps and a stale Back page cannot create extra XP.
        cur = self._conn().execute("""INSERT INTO academy_evidence
          (skill_id,actor_type,actor_id,evidence_type,answer,hints,quest_id,discussion_parent)
          SELECT ?,?,?,?,?,?,?,? WHERE ? IS NULL OR ? = (
            SELECT COALESCE(MAX(id),0) FROM academy_evidence
            WHERE skill_id=? AND actor_type=? AND actor_id=?)""",
          (skill_id, actor_type, actor_id, evidence_type, answer, hints, quest_id, discussion_parent,
           after, after, skill_id, actor_type, actor_id))
        self.db._commit()
        return cur.lastrowid if cur.rowcount else 0

    def assess(self, evidence_id, assessor, level, reason, rubric_results=None, misconceptions=(), review_on=""):
        conn = self._conn(); evidence = conn.execute("SELECT * FROM academy_evidence WHERE id=?", (evidence_id,)).fetchone()
        if not evidence:
            raise ValueError("That learner evidence was not found")
        skill = conn.execute("SELECT * FROM academy_skills WHERE id=?", (evidence["skill_id"],)).fetchone()
        if evidence["actor_type"] != "learner":
            raise ValueError("Agent work cannot award learner mastery or XP")
        if not assessor.strip() or assessor == evidence["actor_id"]:
            raise ValueError("Mastery requires an independent assessor")
        if evidence["assessor"]:
            raise ValueError("That learner evidence has already been assessed")
        level = max(0, min(4, int(level))); old = skill["mastery"]
        xp_by_type = {"explanation": 5, "challenge": 10, "practical": 15, "review": 5}
        claim = conn.execute(
            "UPDATE academy_evidence SET assessor=?,rubric_results=?,misconceptions=? WHERE id=? AND assessor=''",
            (assessor, json.dumps(rubric_results or {}), json.dumps(list(misconceptions)), evidence_id))
        if claim.rowcount != 1:
            self.db._commit()
            raise ValueError("That learner evidence has already been assessed")
        conn.execute("UPDATE academy_skills SET mastery=?,xp=xp+? WHERE id=?",
                     (level, xp_by_type.get(evidence["evidence_type"], 0), skill["id"]))
        conn.execute("""INSERT INTO academy_mastery_events
          (skill_id,evidence_id,old_level,new_level,rubric_version,reason) VALUES(?,?,?,?,?,?)""",
          (skill["id"], evidence_id, old, level, skill["rubric_version"], reason))
        if review_on: conn.execute("INSERT INTO academy_reviews(skill_id,evidence_id,suggested_on) VALUES(?,?,?)", (skill["id"], evidence_id, review_on))
        xp = xp_by_type.get(evidence["evidence_type"], 0)
        if xp:
            self._emit_reward(conn, skill["campaign_id"], f"evidence:{evidence_id}:xp", "xp",
                              f"+{xp} XP", "Independent review recognized this evidence.",
                              xp=xp, skill_key=skill["skill_key"], payload={"evidence_id": evidence_id})
        if old < skill["target_mastery"] <= level:
            self._emit_reward(conn, skill["campaign_id"], f"skill:{skill['id']}:mastered", "skill_mastered",
                              f"{skill['title']} mastered", "This skill reached its target mastery.",
                              skill_key=skill["skill_key"], payload={"mastery": level})
            candidates = conn.execute("SELECT skill_key,title,prerequisites FROM academy_skills WHERE campaign_id=?",
                                      (skill["campaign_id"],)).fetchall()
            mastery = {row["skill_key"]: row["mastery"] for row in conn.execute(
                "SELECT skill_key,mastery FROM academy_skills WHERE campaign_id=?", (skill["campaign_id"],)).fetchall()}
            for candidate in candidates:
                prerequisites = json.loads(candidate["prerequisites"])
                if skill["skill_key"] in prerequisites and all(mastery.get(key, 0) >= 2 for key in prerequisites):
                    self._emit_reward(conn, skill["campaign_id"], f"skill:{candidate['skill_key']}:unlocked",
                                      "skill_unlocked", f"{candidate['title']} unlocked",
                                      "A new quest is now available.", skill_key=candidate["skill_key"])
            remaining = conn.execute(
                "SELECT COUNT(*) FROM academy_skills WHERE campaign_id=? AND mastery < target_mastery",
                (skill["campaign_id"],)).fetchone()[0]
            if remaining == 0:
                self._emit_reward(conn, skill["campaign_id"], "campaign:complete", "campaign_complete",
                                  "Campaign mastered", "Every required skill reached its target mastery.")
        self.db._commit()
        updated = conn.execute("SELECT mastery,xp FROM academy_skills WHERE id=?", (skill["id"],)).fetchone()
        return dict(updated)

    def _emit_reward(self, conn, campaign_id, event_key, reward_type, title, message,
                     xp=0, skill_key="", payload=None):
        conn.execute("""INSERT OR IGNORE INTO academy_reward_events
          (campaign_id,event_key,reward_type,title,message,xp,skill_key,payload)
          VALUES(?,?,?,?,?,?,?,?)""", (campaign_id, event_key, reward_type, title, message,
          xp, skill_key, json.dumps(payload or {})))

    def reward_events(self, campaign_id, after_id=0):
        rows = self._conn().execute("""SELECT * FROM academy_reward_events
          WHERE campaign_id=? AND id>? ORDER BY id""", (campaign_id, after_id)).fetchall()
        result = []
        for row in rows:
            event = dict(row)
            event["payload"] = json.loads(event["payload"])
            result.append(event)
        return result

    def evidence_review_queue(self, campaign_id):
        rows = self._conn().execute("""SELECT e.id AS evidence_id, e.evidence_type, e.answer, e.hints,
          e.created_at, s.id AS skill_id, s.skill_key, s.title AS skill_title, s.goal,
          s.target_mastery, s.safety, s.rubric_version, q.lesson, q.challenge, q.simulation, q.sources
          FROM academy_evidence e
          JOIN academy_skills s ON s.id=e.skill_id
          LEFT JOIN academy_quests q ON q.skill_id=s.id AND q.id=COALESCE(e.quest_id, (SELECT aq.id FROM academy_quests aq
            WHERE aq.skill_id=s.id AND aq.disposition='accepted' ORDER BY aq.id DESC LIMIT 1))
          WHERE s.campaign_id=? AND e.actor_type='learner' AND e.assessor=''
          ORDER BY e.id""", (campaign_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["sources"] = json.loads(item["sources"] or "[]")
            result.append(item)
        return result

    def record_learner_evidence(self, user_id, campaign_id, skill_id, evidence_type, answer, hints=0, *, after=None):
        """Write evidence only for an available skill with an accepted quest in the learner's own campaign."""
        campaign = self.campaign(user_id, campaign_id)
        skill = next((s for s in campaign["skills"] if s["id"] == skill_id), None) if campaign else None
        if not skill or not skill["available"] or not skill["quest"]:
            return None
        if evidence_type not in {"explanation", "challenge", "practical", "review"}:
            evidence_type = "challenge"
        return self.record_evidence(skill_id, "learner", str(user_id), evidence_type, answer.strip(), max(0, min(int(hints), 20)),
                                    quest_id=skill["quest"]["id"], after=after)

    def submit_discussion(self, user_id, previous, quest_id, replies):
        # Keep the original and learner words readable to manual reviewers too.
        answer = previous["answer"] + "".join("\n\nFollow-up: " + text for text in replies)
        return self.record_evidence(previous["skill_id"], "learner", str(user_id),
                                    previous["evidence_type"], answer, previous["hints"],
                                    quest_id=quest_id, after=previous["id"], discussion_parent=previous["id"])

    def attempts(self, user_id, campaign_id, skill_id):
        return self._conn().execute("""
            SELECT e.id, e.assessor, e.created_at FROM academy_evidence e
            JOIN academy_skills s ON s.id=e.skill_id JOIN academy_campaigns c ON c.id=s.campaign_id
            WHERE c.user_id=? AND c.id=? AND s.id=? AND e.actor_type='learner' AND e.actor_id=?
            ORDER BY e.id DESC""", (user_id, campaign_id, skill_id, str(user_id))).fetchall()

    def attempt_quest(self, skill, evidence):
        """Quest rows are versioned inserts. Only pre-versioning attempts use the latest quest."""
        if evidence["skill_id"] != skill["id"]:
            return None
        if evidence["quest_id"] is None:
            return skill.get("quest")
        row = self._conn().execute(
            "SELECT * FROM academy_quests WHERE id=? AND skill_id=? AND disposition='accepted'",
            (evidence["quest_id"], skill["id"])).fetchone()
        return dict(row) if row else None

    def evidence_for(self, user_id, campaign_id, evidence_id):
        row = self._conn().execute(
            "SELECT e.*, m.old_level, m.new_level, m.reason FROM academy_evidence e JOIN academy_skills s ON s.id=e.skill_id "
            "LEFT JOIN academy_mastery_events m ON m.id=(SELECT MAX(id) FROM academy_mastery_events WHERE evidence_id=e.id) "
            "JOIN academy_campaigns c ON c.id=s.campaign_id WHERE e.id=? AND c.id=? AND c.user_id=? AND e.actor_type='learner' AND e.actor_id=CAST(c.user_id AS TEXT)",
            (evidence_id, campaign_id, user_id)).fetchone()
        if not row:
            return None
        item = dict(row)
        item["rubric_results"] = self.load_json(item["rubric_results"], {})
        item["misconceptions"] = self.load_json(item["misconceptions"], [])
        review = self._conn().execute("SELECT suggested_on FROM academy_reviews WHERE evidence_id=? ORDER BY id DESC LIMIT 1", (evidence_id,)).fetchone()
        item["review_on"] = review["suggested_on"] if review else ""
        item["skill_id"] = row["skill_id"]
        return item

    def campaign(self, user_id, campaign_id):
        conn = self._conn(); campaign = conn.execute("SELECT * FROM academy_campaigns WHERE id=? AND user_id=?", (campaign_id, user_id)).fetchone()
        if not campaign: return None
        result = dict(campaign); result["skills"] = []
        rows = conn.execute("SELECT * FROM academy_skills WHERE campaign_id=? ORDER BY id", (campaign_id,)).fetchall()
        mastered = {row["skill_key"]: row["mastery"] for row in rows}
        for row in rows:
            skill = dict(row); prerequisites = json.loads(skill["prerequisites"])
            skill["prerequisites"] = prerequisites
            skill["pending"] = conn.execute("SELECT id FROM academy_evidence WHERE skill_id=? AND actor_type='learner' AND assessor='' ORDER BY id DESC",
                                            (skill["id"],)).fetchall()
            skill["pending"] = [r["id"] for r in skill["pending"]]
            skill["last_evidence"] = (conn.execute("SELECT MAX(id) FROM academy_evidence WHERE skill_id=? AND actor_type='learner'",
                                                   (skill["id"],)).fetchone()[0] or 0)
            skill["available"] = all(mastered.get(key, 0) >= 2 for key in prerequisites)
            quest = conn.execute("SELECT * FROM academy_quests WHERE skill_id=? AND disposition='accepted' ORDER BY id DESC LIMIT 1", (skill["id"],)).fetchone()
            skill["quest"] = dict(quest) if quest else None
            if skill["quest"]:
                skill["quest"]["sources"] = json.loads(skill["quest"]["sources"])
            result["skills"].append(skill)
        result["coverage"] = sum(s["mastery"] >= s["target_mastery"] for s in result["skills"])
        result["rewards"] = self.reward_events(campaign_id)
        return result

    def assignment_checks(self, user_id):
        rows = self._conn().execute(
            "SELECT class_slug, assignment_slug, criterion FROM academy_assignment_checks WHERE user_id=?",
            (user_id,))
        return {tuple(row) for row in rows}

    def set_assignment_check(self, user_id, class_slug, assignment_slug, criterion, done):
        """Set one check idempotently. Self-checks never award mastery or XP."""
        key = (user_id, class_slug, assignment_slug, criterion)
        if done:
            self._conn().execute(
                """INSERT OR IGNORE INTO academy_assignment_checks
                   (user_id, class_slug, assignment_slug, criterion) VALUES (?, ?, ?, ?)""", key)
        else:
            self._conn().execute(
                """DELETE FROM academy_assignment_checks
                   WHERE user_id=? AND class_slug=? AND assignment_slug=? AND criterion=?""", key)
        self.db._commit()

    def record_lesson_feedback(self, user_id, *, target_kind, summary, what, done_when="",
                               category="other", campaign_id=None, skill_id=None, evidence_id=None,
                               class_slug="", assignment_slug="", report_id=None):
        """Persist owner-scoped Academy lesson improvement feedback linked to an executable Studio report."""
        conn = self._conn()
        cur = conn.execute(
            """INSERT INTO academy_lesson_feedback
               (user_id, target_kind, campaign_id, skill_id, evidence_id, class_slug, assignment_slug,
                category, summary, what, done_when, report_id)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
            (int(user_id), self._clean_text(target_kind, 24) or "chapter",
             int(campaign_id) if campaign_id is not None else None,
             int(skill_id) if skill_id is not None else None,
             int(evidence_id) if evidence_id is not None else None,
             self._clean_text(class_slug, 80), self._clean_text(assignment_slug, 80),
             self._clean_text(category, 32) or "other",
             self._clean_text(summary, 160), self._clean_text(what, 4000),
             self._clean_text(done_when, 2000),
             int(report_id) if report_id is not None else None),
        )
        self.db._commit()
        row = conn.execute("SELECT * FROM academy_lesson_feedback WHERE id=?", (cur.lastrowid,)).fetchone()
        return dict(row)

    def lesson_feedback_for(self, user_id, *, campaign_id=None, skill_id=None, evidence_id=None,
                            class_slug="", assignment_slug="", limit=10):
        """List owner-scoped lesson improvement entries (newest first) for one chapter or class assignment."""
        conn = self._conn()
        clauses = ["user_id=?"]
        params = [int(user_id)]
        if campaign_id is not None:
            clauses.append("campaign_id=?")
            params.append(int(campaign_id))
        if skill_id is not None:
            clauses.append("skill_id=?")
            params.append(int(skill_id))
        if evidence_id is not None:
            clauses.append("evidence_id=?")
            params.append(int(evidence_id))
        if class_slug:
            clauses.append("class_slug=?")
            params.append(str(class_slug).strip())
        if assignment_slug:
            clauses.append("assignment_slug=?")
            params.append(str(assignment_slug).strip())
        params.append(max(1, min(int(limit), 50)))
        rows = conn.execute(
            f"SELECT * FROM academy_lesson_feedback WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?",
            params,
        ).fetchall()
        return [dict(r) for r in rows]
