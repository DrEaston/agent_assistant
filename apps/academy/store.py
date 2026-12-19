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
        """)
        return conn

    def create_campaign(self, user_id, project_id, title, depth="working"):
        conn = self._conn()
        conn.execute("INSERT OR IGNORE INTO academy_campaigns(user_id,project_id,title,depth) VALUES(?,?,?,?)",
                     (user_id, project_id, title, depth))
        self.db._commit()
        return dict(conn.execute("SELECT * FROM academy_campaigns WHERE user_id=? AND project_id=?", (user_id, project_id)).fetchone())

    def add_skill(self, campaign_id, key, title, goal, prerequisites=(), target=2, safety=False, rubric_version="1"):
        conn = self._conn()
        conn.execute("""INSERT OR IGNORE INTO academy_skills
          (campaign_id,skill_key,title,goal,prerequisites,target_mastery,safety,rubric_version) VALUES(?,?,?,?,?,?,?,?)""",
          (campaign_id, key, title, goal, json.dumps(list(prerequisites)), target, int(safety), rubric_version))
        self.db._commit()
        return dict(conn.execute("SELECT * FROM academy_skills WHERE campaign_id=? AND skill_key=?", (campaign_id, key)).fetchone())

    def propose_quest(self, skill_id, finding, proposer):
        if finding.get("review_status") != "accepted":
            raise ValueError("Only independently accepted findings can propose quests")
        conn = self._conn()
        conn.execute("""INSERT OR IGNORE INTO academy_quests
          (skill_id,finding_id,finding_version,lesson,challenge,simulation,sources,proposer)
          VALUES(?,?,?,?,?,?,?,?)""", (skill_id, str(finding["id"]), str(finding.get("version", "1")),
          finding["lesson"], finding["challenge"], finding["simulation"], json.dumps(finding.get("sources", [])), proposer))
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

    def record_evidence(self, skill_id, actor_type, actor_id, evidence_type, answer, hints=0):
        conn = self._conn(); cur = conn.execute("""INSERT INTO academy_evidence
          (skill_id,actor_type,actor_id,evidence_type,answer,hints) VALUES(?,?,?,?,?,?)""",
          (skill_id, actor_type, actor_id, evidence_type, answer, hints)); self.db._commit(); return cur.lastrowid

    def assess(self, evidence_id, assessor, level, reason, rubric_results=None, misconceptions=(), review_on=""):
        conn = self._conn(); evidence = conn.execute("SELECT * FROM academy_evidence WHERE id=?", (evidence_id,)).fetchone()
        if not evidence:
            raise ValueError("That learner evidence was not found")
        skill = conn.execute("SELECT * FROM academy_skills WHERE id=?", (evidence["skill_id"],)).fetchone()
        if evidence["actor_type"] != "learner":
            raise ValueError("Agent work cannot award learner mastery or XP")
        if assessor == evidence["actor_id"]:
            raise ValueError("Mastery requires an independent assessor")
        if evidence["assessor"]:
            raise ValueError("That learner evidence has already been assessed")
        level = max(0, min(4, int(level))); old = skill["mastery"]
        xp_by_type = {"explanation": 5, "challenge": 10, "practical": 15, "review": 5}
        conn.execute("UPDATE academy_evidence SET assessor=?,rubric_results=?,misconceptions=? WHERE id=?",
                     (assessor, json.dumps(rubric_results or {}), json.dumps(list(misconceptions)), evidence_id))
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
          LEFT JOIN academy_quests q ON q.id=(SELECT aq.id FROM academy_quests aq
            WHERE aq.skill_id=s.id AND aq.disposition='accepted' ORDER BY aq.id DESC LIMIT 1)
          WHERE s.campaign_id=? AND e.actor_type='learner' AND e.assessor=''
          ORDER BY e.id""", (campaign_id,)).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["sources"] = json.loads(item["sources"] or "[]")
            result.append(item)
        return result

    def campaign(self, user_id, campaign_id):
        conn = self._conn(); campaign = conn.execute("SELECT * FROM academy_campaigns WHERE id=? AND user_id=?", (campaign_id, user_id)).fetchone()
        if not campaign: return None
        result = dict(campaign); result["skills"] = []
        rows = conn.execute("SELECT * FROM academy_skills WHERE campaign_id=? ORDER BY id", (campaign_id,)).fetchall()
        mastered = {row["skill_key"]: row["mastery"] for row in rows}
        for row in rows:
            skill = dict(row); prerequisites = json.loads(skill["prerequisites"])
            skill["prerequisites"] = prerequisites
            skill["available"] = all(mastered.get(key, 0) >= 2 for key in prerequisites)
            quest = conn.execute("SELECT * FROM academy_quests WHERE skill_id=? AND disposition='accepted' ORDER BY id DESC LIMIT 1", (skill["id"],)).fetchone()
            skill["quest"] = dict(quest) if quest else None
            if skill["quest"]:
                skill["quest"]["sources"] = json.loads(skill["quest"]["sources"])
            result["skills"].append(skill)
        result["coverage"] = sum(s["mastery"] >= s["target_mastery"] for s in result["skills"])
        result["rewards"] = self.reward_events(campaign_id)
        return result
