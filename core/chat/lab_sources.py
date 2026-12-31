"""Owner-scoped references to existing studies. No imported bodies or synthetic runs."""
import re
from urllib.parse import urlencode

SCHEMA = """CREATE TABLE IF NOT EXISTS lab_sources (
    user_id INTEGER NOT NULL, family TEXT NOT NULL, kind TEXT NOT NULL,
    ref INTEGER NOT NULL, project_id INTEGER NOT NULL,
    PRIMARY KEY(user_id, family, kind, ref)
)"""
BRIEF = "https://github.com/DrEaston/agent_assistant/blob/main/docs/model1_denoiser_plan.md"


def subject(body):
    # Restrict inference to the subject heading. A related study cited in the
    # text, an unlabelled summary or a cross-track heading is not an assignment.
    heading = (body or "").strip().partition("\n")[0].casefold()
    calcium = bool(re.search(r"\bcalcium (?:imaging|movies?|denois\w*)\b", heading))
    kiwi = bool(re.search(r"\bkiwi\b", heading) and re.search(r"\b(?:routing|router|tool)\b", heading))
    if calcium != kiwi:
        return "calcium" if calcium else "ask"


def discover(conn, owner, family):
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if "projects" not in tables:
        return
    if family == "calcium" and "assistant_project_home" in tables:
        for row in conn.execute(
                """SELECT p.id, h.lives_in FROM projects p JOIN assistant_project_home h
                   ON p.id=h.project_id AND p.user_id=h.user_id WHERE p.user_id=?""", (owner,)):
            if re.fullmatch(r"github:[\w.-]+/residency-study", row["lives_in"] or "", re.I):
                yield ("study", row["id"], row["id"], "Model 1 study project", f"/projects/{row['id']}")
    if "project_artifacts" in tables:
        for row in conn.execute(
                """SELECT a.id,a.project_id,a.slug,a.title,a.content_markdown FROM project_artifacts a
                   JOIN projects p ON p.id=a.project_id WHERE p.user_id=? AND a.artifact_type='research_review'
                   AND a.status='complete' AND a.title LIKE 'Research Summary%' ORDER BY a.id DESC""", (owner,)):
            if row["slug"] and subject(row["content_markdown"]) == family:
                pid = row["project_id"]
                target = f"/projects/{pid}/research-results?" + urlencode({"run": row["slug"]})
                yield ("summary", row["id"], pid, row["title"], target)


def index(conn, owner, family):
    conn.executemany("INSERT OR IGNORE INTO lab_sources VALUES(?,?,?,?,?)",
                     ((owner, family, kind, ref, pid) for kind, ref, pid, _, _ in discover(conn, owner, family)))


def links(conn, owner, family, track):
    # Derive fresh candidates even before first sync. Stored references alone
    # never authorize a destination that has changed ownership or subject.
    saved = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT kind,ref,project_id FROM lab_sources WHERE user_id=? AND family=?", (owner, family))}
    if family == "calcium":
        yield dict(label="Model 1 study brief (plan only)", url=BRIEF)
    for kind, ref, pid, label, _ in discover(conn, owner, family):
        if saved.get((kind, ref), pid) == pid:
            yield dict(label=label, url=f"/research/{track}/sources/{kind}/{ref}")


def destination(conn, owner, family, kind, ref):
    for source, key, pid, _, url in discover(conn, owner, family):
        if (source, key) == (kind, ref):
            saved = conn.execute("SELECT project_id FROM lab_sources WHERE user_id=? AND family=? "
                                 "AND kind=? AND ref=?", (owner, family, kind, ref)).fetchone()
            if not saved or saved[0] == pid:
                return url
