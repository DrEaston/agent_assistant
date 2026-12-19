"""Risk records and independent reviews for pull requests (Studio #224 phase 2, docs/merge_risk_plan.md).

Each pull request's risk is recorded once per head commit. A high-risk pull request may merge only once an agent from
a different provider than the one that built it has reviewed that exact commit and passed it. A failing review holds
the merge, writes why on the Studio report and tells the builder. Nothing here merges anything: the automerge
workflow asks /chat/api/pr-merge-check (phase 3). Tables are made on first use and only ever added to.
"""

import json
import re
import secrets
import sqlite3
import time

from .store import ROLES, CoordinationStore, Invalid, Refused

LEVELS = ("low", "normal", "high")
VERDICTS = ("pass", "fail")
# Providers are companies: a review only counts when it comes from a different company than the builder.
PROVIDERS = {"claude": "anthropic", "claude_duet": "anthropic", "duet": "anthropic",
             "codex": "openai", "chatgpt": "openai", "gemini": "google"}
LANE_ROLE = {"claude": "claude", "claude_duet": "duet", "codex": "codex"}
OVERDUE = 30 * 60  # one prompt alert when no eligible provider has freed a reviewer (#254)
SHA = re.compile(r"^[0-9a-f]{7,40}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS dieter_pr_risk (
    pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    risk TEXT NOT NULL,
    reasons TEXT DEFAULT '[]',
    report_id INTEGER,
    builder_lane TEXT DEFAULT '',
    diff_fingerprint TEXT DEFAULT '',
    parents TEXT DEFAULT '[]',
    created_at REAL,
    PRIMARY KEY (pr, head_sha)
);
CREATE TABLE IF NOT EXISTS dieter_pr_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    reviewer_role TEXT NOT NULL,
    reviewer_id TEXT DEFAULT '',
    reviewer_provider TEXT DEFAULT '',
    builder_provider TEXT DEFAULT '',
    verdict TEXT NOT NULL,
    checked TEXT DEFAULT '[]',
    notes TEXT DEFAULT '',
    report_id INTEGER,
    created_at REAL
);
CREATE INDEX IF NOT EXISTS dieter_pr_reviews_pr ON dieter_pr_reviews (pr, head_sha, id);
CREATE TABLE IF NOT EXISTS dieter_pr_builder_heads (
    pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    builder_lane TEXT NOT NULL,
    builder_id TEXT NOT NULL,
    report_id INTEGER,
    created_at REAL,
    PRIMARY KEY (pr, head_sha)
);
CREATE TABLE IF NOT EXISTS dieter_pr_head_provenance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    provider TEXT NOT NULL,
    builder_lane TEXT DEFAULT '',
    builder_id TEXT DEFAULT '',
    build_id INTEGER,
    workflow_id INTEGER,
    run_id INTEGER,
    workflow_path TEXT DEFAULT '',
    actor TEXT DEFAULT '',
    evidence_kind TEXT NOT NULL,
    evidence_url TEXT DEFAULT '',
    rejection_code TEXT DEFAULT '',
    verified_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS dieter_pr_head_provenance_unique
ON dieter_pr_head_provenance
   (pr, head_sha, provider, evidence_kind, COALESCE(run_id, 0), COALESCE(build_id, 0));
CREATE TABLE IF NOT EXISTS dieter_pr_review_tasks (
    pr INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    provider TEXT NOT NULL,
    worker_id TEXT DEFAULT '',
    lease_token TEXT DEFAULT '',
    lease_until REAL DEFAULT 0,
    attempts INTEGER DEFAULT 0,
    retry_after REAL DEFAULT 0,
    last_error TEXT DEFAULT '',
    created_at REAL,
    updated_at REAL,
    PRIMARY KEY (pr, head_sha, provider)
);
"""


def _pr(value):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise Invalid("pr must be a pull request number.") from None
    if number <= 0:
        raise Invalid("pr must be a pull request number.")
    return number


def _sha(value):
    sha = str(value or "").strip().lower()
    if not SHA.match(sha):
        raise Invalid("head_sha must be the pull request's head commit (7 to 40 hex characters).")
    return sha


def _text(value, limit):
    return " ".join(str(value or "").split())[:limit]


class PRReviews:
    REVIEW_LEASE_SECONDS = 15 * 60
    REVIEW_SHARE_PERCENT = 10
    REVIEW_MAX_ATTEMPTS = 3
    # Held against the review share from claim until a newer allowance reading shows what the review really used
    # (ChatGPT, review of 38ee6ba): a review that fails, times out or ends on the same cached reading keeps this charge.
    REVIEW_ESTIMATE_PERCENT = 2.0

    def __init__(self, db, clock=None):
        self.db = db
        self.clock = clock or (lambda: time.time())
        self._ready_conn = None

    def _conn(self):
        conn = self.db.connect()
        if self._ready_conn is not conn:
            conn.executescript(SCHEMA)  # IF NOT EXISTS: safe after the live database is restored at startup
            columns = {row[1] for row in conn.execute("PRAGMA table_info(dieter_pr_risk)")}
            if "diff_fingerprint" not in columns:
                conn.execute("ALTER TABLE dieter_pr_risk ADD COLUMN diff_fingerprint TEXT DEFAULT ''")
            if "closed_at" not in columns:
                conn.execute("ALTER TABLE dieter_pr_risk ADD COLUMN closed_at REAL")
            if "parents" not in columns:
                conn.execute("ALTER TABLE dieter_pr_risk ADD COLUMN parents TEXT DEFAULT '[]'")
            task_columns = {row[1] for row in conn.execute("PRAGMA table_info(dieter_pr_review_tasks)")}
            if "start_remaining" not in task_columns:  # allowance reading at claim, for the review share
                conn.execute("ALTER TABLE dieter_pr_review_tasks ADD COLUMN start_remaining REAL")
            if "used_percent" not in task_columns:
                conn.execute("ALTER TABLE dieter_pr_review_tasks ADD COLUMN used_percent REAL DEFAULT 0")
            if "start_observed_at" not in task_columns:  # when the reading at claim was taken
                conn.execute("ALTER TABLE dieter_pr_review_tasks ADD COLUMN start_observed_at REAL")
            if "reserved_percent" not in task_columns:  # the estimate held while a review runs, until settled
                conn.execute("ALTER TABLE dieter_pr_review_tasks ADD COLUMN reserved_percent REAL DEFAULT 0")
            conn.commit()
            self._ready_conn = conn
        return conn

    def builder(self, pr, head_sha=None):
        """(builder_lane, report_id) of the build that opened this pull request, or ('', None).

        The earliest build that names the pull request wins, so a later build that only names it (Codex build 782
        named #590 but pushed nothing) can't flip who built it (Studio #224). A build that failed or was released
        only counts when no other build names the pull request: PR #526's review landed on #217 because a released
        #217 build's reason mentioned it. Without a build, a registration for this exact head counts, or one
        carried across conflict-free merges of main (#565 and #569 after Update branch)."""
        pr = _pr(pr)
        row = None
        for order in ("status='failed', id", "id"):  # the second for a build table without a status
            try:
                row = self._conn().execute(
                    f"SELECT builder_lane, report_id FROM dieter_chat_builds WHERE pull_request=? ORDER BY {order} "
                    "LIMIT 1", (pr,)).fetchone()
                break
            except sqlite3.OperationalError:  # build tables not made yet (a fresh database)
                continue
        if not row:
            registered = self._registration(pr, _sha(head_sha)) if head_sha else None
            return (str(registered["builder_lane"] or ""), registered["report_id"]) if registered else ("", None)
        return str(row["builder_lane"] or ""), row["report_id"]

    def _registration(self, pr, head_sha, parents=None, fingerprint=None, seen=None):
        """The registration for this exact head, or one carried from a parent when this head is a merge of main
        that leaves the pull request's own diff unchanged (same diff fingerprint). Any other new head needs fresh
        evidence."""
        seen = set(seen or ())
        if head_sha in seen:
            return None
        seen.add(head_sha)
        conn = self._conn()
        exact = conn.execute("SELECT builder_lane, report_id FROM dieter_pr_builder_heads WHERE pr=? AND head_sha=?",
                             (pr, head_sha)).fetchone()
        if exact:
            return exact
        if parents is None or fingerprint is None:
            record = self.risk(pr, head_sha)
            if not record:
                return None
            parents, fingerprint = record.get("parents") or [], record.get("diff_fingerprint") or ""
        if not fingerprint or len(parents) < 2:
            return None
        for parent in parents:
            record = self.risk(pr, parent)
            if record and record.get("diff_fingerprint") == fingerprint:
                carried = self._registration(pr, parent, record.get("parents") or [], fingerprint, seen)
                if carried:
                    return carried
        return None

    def register_builder(self, pr, head_sha, builder_role, builder_id, report_id=None, evidence_provider=""):
        """Link an out-of-band pull request to the authenticated agent that opened it.

        Chat builds already have provenance in dieter_chat_builds. This additive record is for scheduled or manual
        agents. The risk gate must already have authenticated this exact pull-request head, and authoritative Chat
        build provenance always wins. Registrations are per head so a later push needs fresh evidence.
        """
        pr, head_sha = _pr(pr), _sha(head_sha)
        role = str(builder_role or "").strip().lower()
        lane = "claude_duet" if role == "duet" else role
        if role not in ROLES or lane not in PROVIDERS:
            raise Invalid(f"builder_role must be one of: {', '.join(ROLES)}.")
        builder_id = _text(builder_id, 100)
        if not builder_id:
            raise Invalid("Register with your worker_id so the builder identity is auditable.")
        if str(evidence_provider or "").strip().lower() != PROVIDERS[lane]:
            raise Refused("The pull request head does not have provider-owned GitHub authorship matching your "
                          "authenticated role, so its builder cannot be registered.")
        if report_id not in (None, ""):
            try:
                report_id = int(report_id)
            except (TypeError, ValueError):
                raise Invalid("report_id must be a Studio report number.") from None
            report = self._conn().execute("SELECT id FROM app_feedback_reports WHERE id=?", (report_id,)).fetchone()
            if not report:
                raise Invalid(f"There's no Studio report {report_id}.")
        else:
            report_id = None
        if not self.risk(pr, head_sha):
            raise Refused(f"Pull request #{pr} head {head_sha[:7]} has not been authenticated by the risk gate.")
        authoritative_lane, _ = self.builder(pr)
        if authoritative_lane and PROVIDERS.get(authoritative_lane) != PROVIDERS[lane]:
            raise Refused(f"Pull request #{pr} is already linked to {authoritative_lane}; authenticated build "
                          "provenance cannot be overridden.")
        existing = self._conn().execute(
            "SELECT * FROM dieter_pr_builder_heads WHERE pr=? AND head_sha=?", (pr, head_sha)).fetchone()
        prior = self._conn().execute(
            "SELECT builder_lane FROM dieter_pr_builder_heads WHERE pr=? ORDER BY created_at DESC LIMIT 1",
            (pr,)).fetchone()
        if prior and PROVIDERS.get(prior["builder_lane"]) != PROVIDERS[lane]:
            raise Refused(f"Pull request #{pr} is already registered to {prior['builder_lane']}; its builder "
                          "provider cannot be changed.")
        if not existing:
            self._conn().execute(
                "INSERT INTO dieter_pr_builder_heads (pr,head_sha,builder_lane,builder_id,report_id,created_at) "
                "VALUES (?,?,?,?,?,?)", (pr, head_sha, lane, builder_id, report_id, self.clock()))
        else:
            self._conn().execute(
                "UPDATE dieter_pr_builder_heads SET builder_id=?, report_id=COALESCE(report_id, ?) "
                "WHERE pr=? AND head_sha=?", (builder_id, report_id, pr, head_sha))
        self._conn().execute(
            "UPDATE dieter_pr_risk SET builder_lane=?, report_id=COALESCE(report_id, ?) "
            "WHERE pr=? AND head_sha=? AND COALESCE(builder_lane, '')=''", (lane, report_id, pr, head_sha))
        self.db._commit()
        return dict(self._conn().execute(
            "SELECT * FROM dieter_pr_builder_heads WHERE pr=? AND head_sha=?", (pr, head_sha)).fetchone())

    def record_provenance(self, pr, head_sha, provider, lane, builder_id, evidence, build_id=None):
        """Append verified exact-head evidence. Conflicts are retained so resolution fails closed."""
        pr, head_sha = _pr(pr), _sha(head_sha)
        provider = str(provider or "").lower()
        if provider not in set(PROVIDERS.values()):
            raise Invalid("provider is not a known builder provider.")
        values = (pr, head_sha, provider, _text(lane, 30), _text(builder_id, 100), build_id,
                  evidence.get("workflow_id"), evidence.get("run_id"), _text(evidence.get("workflow_path"), 200),
                  _text(evidence.get("actor"), 100), _text(evidence.get("kind"), 40),
                  _text(evidence.get("url"), 300), _text(evidence.get("rejection_code"), 80), self.clock())
        self._conn().execute(
            "INSERT OR IGNORE INTO dieter_pr_head_provenance "
            "(pr,head_sha,provider,builder_lane,builder_id,build_id,workflow_id,run_id,workflow_path,actor,"
            "evidence_kind,evidence_url,rejection_code,verified_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", values)
        self.db._commit()
        return self.provenance(pr, head_sha)

    def provenance(self, pr, head_sha):
        rows = self._conn().execute(
            "SELECT * FROM dieter_pr_head_provenance WHERE pr=? AND head_sha=? ORDER BY id",
            (_pr(pr), _sha(head_sha))).fetchall()
        return [dict(row) for row in rows]

    def chat_build(self, pr):
        """Authenticated Chat build metadata for a PR, if this database has one."""
        try:
            row = self._conn().execute(
                "SELECT id,builder_lane,claimed_by_worker,run_url,report_id FROM dieter_chat_builds "
                "WHERE pull_request=? ORDER BY status='failed',id LIMIT 1", (_pr(pr),)).fetchone()
        except sqlite3.OperationalError:
            return None
        return dict(row) if row else None

    def risk(self, pr, sha):
        row = self._conn().execute("SELECT * FROM dieter_pr_risk WHERE pr=? AND head_sha=?",
                                   (_pr(pr), _sha(sha))).fetchone()
        return self._risk_shape(row) if row else None

    @staticmethod
    def _risk_shape(row):
        out = dict(row)
        out["reasons"] = json.loads(out.get("reasons") or "[]")
        out["parents"] = json.loads(out.get("parents") or "[]")
        return out

    def record_risk(self, pr, sha, risk, reasons=None, diff_fingerprint="", parents=None):
        """Record the risk for this head commit once. Returns (record, created)."""
        pr, sha = _pr(pr), _sha(sha)
        risk = str(risk or "").strip().lower()
        if risk not in LEVELS:
            raise Invalid(f"risk must be one of: {', '.join(LEVELS)}.")
        reasons = [_text(item, 300) for item in (reasons or [])[:20] if str(item or "").strip()]
        fingerprint = str(diff_fingerprint or "").strip().lower()
        if fingerprint and not re.fullmatch(r"[0-9a-f]{64}", fingerprint):
            raise Invalid("diff_fingerprint must be a SHA-256 hex digest.")
        parents = [_sha(item) for item in (parents or [])[:3]]
        existing = self.risk(pr, sha)
        if existing:
            # An older recheck can win the race with the exact-head check and leave an incomplete row. Enrich only
            # missing provenance from a later fingerprinted check; recorded evidence is never replaced. A historical
            # builder anchor may also be registered after this complete risk row was written, so retry the carry when
            # its builder is still unknown.
            needs_metadata = fingerprint and not existing.get("diff_fingerprint")
            needs_builder = not existing.get("builder_lane")
            if existing["risk"] == risk and (needs_metadata or needs_builder):
                saved_fingerprint = existing.get("diff_fingerprint") or fingerprint
                saved_parents = existing.get("parents") or parents
                lane, report_id = self.builder(pr, sha)
                if not lane:
                    carried = self._registration(pr, sha, saved_parents, saved_fingerprint)
                    if carried:
                        lane, report_id = str(carried["builder_lane"] or ""), carried["report_id"]
                if needs_metadata:
                    self._conn().execute(
                        "UPDATE dieter_pr_risk SET reasons=?,report_id=?,builder_lane=?,diff_fingerprint=?,parents=? "
                        "WHERE pr=? AND head_sha=? AND diff_fingerprint=''",
                        (json.dumps(reasons), report_id, lane, fingerprint, json.dumps(parents), pr, sha))
                elif lane:
                    self._conn().execute(
                        "UPDATE dieter_pr_risk SET report_id=COALESCE(report_id, ?),builder_lane=? "
                        "WHERE pr=? AND head_sha=? AND COALESCE(builder_lane, '')=''",
                        (report_id, lane, pr, sha))
                if needs_metadata or lane:
                    self.db._commit()
                    existing = self.risk(pr, sha)
            return existing, False
        lane, report_id = self.builder(pr, sha)
        if not lane:
            carried = self._registration(pr, sha, parents, fingerprint)
            if carried:
                lane, report_id = str(carried["builder_lane"] or ""), carried["report_id"]
        before = self._conn().execute("SELECT risk FROM dieter_pr_risk WHERE pr=? ORDER BY created_at DESC LIMIT 1",
                                      (pr,)).fetchone()
        self._conn().execute(
            "INSERT OR IGNORE INTO dieter_pr_risk (pr, head_sha, risk, reasons, report_id, builder_lane, "
            "diff_fingerprint, parents, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (pr, sha, risk, json.dumps(reasons), report_id, lane, fingerprint, json.dumps(parents), self.clock()))
        self.db._commit()
        if report_id and (not before or before["risk"] != risk):  # the report shows each pull request's risk
            why = "; ".join(reasons)[:300]
            self.db.append_app_feedback_report_action(
                report_id, "merge risk", f"Pull request #{pr}: {risk} risk" + (f" ({why})" if why else ""))
        return self.risk(pr, sha), True

    def reviews(self, pr, sha=None):
        sql, args = "SELECT * FROM dieter_pr_reviews WHERE pr=?", [_pr(pr)]
        if sha:
            sql, args = sql + " AND head_sha=?", args + [_sha(sha)]
        rows = self._conn().execute(sql + " ORDER BY id", args).fetchall()
        return [dict(row, checked=json.loads(row["checked"] or "[]")) for row in rows]

    def submit(self, pr, sha, reviewer_role, verdict, checked, notes, reviewer_id="", author_providers=None):
        """An independent review of one head commit. A reviewer from the builder's provider is refused, and so is
        one from any provider whose GitHub account wrote a commit on the pull request (author_providers): a pull
        request written by two companies has no independent reviewer among them, so it fails closed. A failing
        review writes why on the report and tells the builder's role."""
        pr, sha = _pr(pr), _sha(sha)
        reviewer_role = str(reviewer_role or "").strip().lower()
        if reviewer_role not in ROLES:
            raise Invalid(f"reviewer_role must be one of: {', '.join(ROLES)}.")
        verdict = str(verdict or "").strip().lower()
        if verdict not in VERDICTS:
            raise Invalid("verdict must be pass or fail.")
        checked = [_text(item, 300) for item in (checked or [])[:20] if str(item or "").strip()]
        if not checked:
            raise Invalid("Say what you checked (at least one item).")
        notes = str(notes or "").strip()[:4000]
        if not notes:
            raise Invalid("A review needs notes: what you found, or why it passes.")
        lane, report_id = self.builder(pr, sha)
        record = self.risk(pr, sha)
        if record:
            lane = lane or record.get("builder_lane") or ""
            report_id = report_id or record.get("report_id")
        builder_provider = PROVIDERS.get(lane, "")
        reviewer_provider = PROVIDERS[reviewer_role]
        if not builder_provider:
            raise Refused(f"Pull request #{pr} has no known builder provider; an independent review cannot be "
                          "verified until its build is linked.")
        if builder_provider and builder_provider == reviewer_provider:
            raise Refused(f"Pull request #{pr} was built by {lane} ({builder_provider}); a review must come from a "
                          f"different provider than {reviewer_provider}.")
        if author_providers is not None and reviewer_provider in set(author_providers):
            raise Refused(f"Pull request #{pr} has commits written by {reviewer_provider}, so a {reviewer_provider} "
                          "review isn't independent. With commits from more than one company it needs a reviewer "
                          "from a company that wrote none of it.")
        cur = self._conn().execute(
            "INSERT INTO dieter_pr_reviews (pr, head_sha, reviewer_role, reviewer_id, reviewer_provider, "
            "builder_provider, verdict, checked, notes, report_id, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (pr, sha, reviewer_role, _text(reviewer_id, 100), reviewer_provider, builder_provider, verdict,
             json.dumps(checked), notes, report_id, self.clock()))
        self._conn().execute(
            "UPDATE dieter_pr_review_tasks SET lease_until=0,updated_at=? WHERE pr=? AND head_sha=? AND provider=?",
            (self.clock(), pr, sha, reviewer_provider))
        self.db._commit()
        review_id = cur.lastrowid
        if verdict == "fail":
            summary = f"Held: review by {reviewer_role} of pull request #{pr} ({sha[:7]}) found: {_text(notes, 400)}"
            if report_id:
                self.db.append_app_feedback_report_action(report_id, "review held merge", summary)
            CoordinationStore(self.db).post(
                reviewer_role, LANE_ROLE.get(lane, "all"), "message", f"Review held pull request #{pr}",
                body=summary, severity="high", related_report_id=report_id,
                evidence=[f"https://github.com/DrEaston/agent_assistant/pull/{pr}"],
                dedup_key=f"pr-review:{pr}:{sha}:{review_id}", sender_id=_text(reviewer_id, 100))
        return next(item for item in self.reviews(pr, sha) if item["id"] == review_id)

    def check(self, pr, sha, risk, reasons=None, diff_fingerprint="", parents=None):
        """May this head commit merge? low and normal: yes. high: only with a passing independent review of this
        exact commit, and no failing review of it."""
        record, _ = self.record_risk(pr, sha, risk, reasons, diff_fingerprint, parents)
        out = {"pr": record["pr"], "head_sha": record["head_sha"], "risk": record["risk"],
               "reasons": record["reasons"], "builder_lane": record["builder_lane"], "report_id": record["report_id"],
               "overdue": False}
        if record["risk"] != "high":
            return dict(out, ok=True, reason=f"{record['risk']} risk: merges on green")
        reviews = self.reviews(record["pr"], record["head_sha"])
        failed = [item for item in reviews if item["verdict"] == "fail"]
        if failed:
            return dict(out, ok=False, reason=f"held: review by {failed[-1]['reviewer_role']} failed",
                        review=failed[-1])
        passed = [item for item in reviews if item["verdict"] == "pass"]
        if passed:
            return dict(out, ok=True, reason=f"high risk: passed review by {passed[-1]['reviewer_role']}",
                        review=passed[-1])
        inherited = self._inherited_pass(record)
        if inherited:
            inherited = dict(inherited)
            inherited["checked"] = json.loads(inherited.get("checked") or "[]")
            return dict(out, ok=True, reason=f"high risk: unchanged after merging main; passed review by "
                        f"{inherited['reviewer_role']}", review=inherited,
                        inherited_from=inherited["head_sha"])
        waited = self.clock() - (record["created_at"] or self.clock())
        return dict(out, ok=False, reason="high risk: waiting for an independent review", overdue=waited >= OVERDUE)

    def _inherited_pass(self, record):
        """Carry a pass only to a merge commit whose parent was reviewed and whose PR diff is unchanged."""
        fingerprint = record.get("diff_fingerprint") or ""
        parents = record.get("parents") or []
        if not fingerprint or len(parents) < 2:
            return None
        placeholders = ",".join("?" for _ in parents)
        return self._conn().execute(
            "SELECT v.* FROM dieter_pr_reviews v JOIN dieter_pr_risk r "
            "ON r.pr=v.pr AND r.head_sha=v.head_sha WHERE v.pr=? AND v.verdict='pass' "
            f"AND v.head_sha IN ({placeholders}) AND r.diff_fingerprint=? "
            "AND NOT EXISTS (SELECT 1 FROM dieter_pr_reviews failed "
            "WHERE failed.pr=v.pr AND failed.head_sha=v.head_sha AND failed.verdict='fail') "
            "ORDER BY v.id DESC LIMIT 1",
            [record["pr"], *parents, fingerprint]).fetchone()

    def queue(self, limit=20):
        """High-risk head commits with no review yet, oldest first, with who may review them."""
        rows = self._conn().execute(
            "SELECT r.* FROM dieter_pr_risk r WHERE r.risk='high' AND NOT EXISTS (SELECT 1 FROM dieter_pr_reviews v "
            "WHERE v.pr=r.pr AND v.head_sha=r.head_sha) AND r.closed_at IS NULL AND r.created_at = (SELECT MAX(created_at) FROM "
            "dieter_pr_risk x WHERE x.pr=r.pr) ORDER BY r.created_at LIMIT ?", (max(1, min(int(limit), 100)),))
        out = []
        for row in rows:
            item = self._risk_shape(row)
            provider = PROVIDERS.get(item["builder_lane"], "")
            item["may_review"] = [role for role in ROLES if provider and PROVIDERS[role] != provider]
            item["waiting_minutes"] = int((self.clock() - (item["created_at"] or self.clock())) / 60)
            out.append(item)
        return out

    def mark_closed(self, pr):
        """Remove a merged or closed pull request from the review line."""
        self._conn().execute("UPDATE dieter_pr_risk SET closed_at=? WHERE pr=? AND closed_at IS NULL",
                             (self.clock(), _pr(pr)))
        self.db._commit()

    def drop_closed(self, items, is_open):
        kept, state = [], {}
        for item in items:
            if item["pr"] not in state:
                state[item["pr"]] = is_open(item["pr"])
                if state[item["pr"]] is False:
                    self.mark_closed(item["pr"])
            if state[item["pr"]] is not False:
                kept.append(item)
        return kept

    def routed_queue(self, available_roles, limit=20):
        """Claimable judgment jobs, routed away from the builder; ChatGPT remains first choice when available."""
        available = [role for role in ("chatgpt", "codex", "claude", "duet", "gemini")
                     if role in set(available_roles or ())]
        out = []
        for item in self.queue(limit):
            eligible = [role for role in available if role in item["may_review"]]
            out.append(dict(item, eligible_reviewers=eligible,
                            recommended_reviewer=eligible[0] if eligible else None))
        return out

    def claim(self, reviewer_role, worker_id, allowance, authors=None, is_open=None):
        """Atomically lease review work independently of coding slots.

        The adapter supplies the provider allowance readback. Unknown/stale readings, personal-reserve room,
        and a review share already at 10% all fail closed, counting the estimate this review would hold. authors,
        when given, reads which providers wrote a pull request's commits (pr_review_connector._author_providers): a
        head whose authorship can't be read, or that this provider wrote part of, is skipped without counting an
        attempt, since submit would refuse its review.
        """
        role = str(reviewer_role or "").strip().lower()
        if role not in ROLES:
            raise Invalid(f"reviewer_role must be one of: {', '.join(ROLES)}.")
        worker_id = _text(worker_id, 100)
        if not worker_id:
            raise Invalid("Claim with worker_id so the review lease is auditable.")
        allowance = allowance or {}
        if allowance.get("availability") != "current":
            return {"task": None, "reason": "review allowance is unknown or stale"}
        try:
            remaining = float(allowance["remaining_percent"])
            reserve = float(allowance.get("reserve_percent") or 0)
            used = float(allowance.get("review_used_percent") or 0)
            observed_at = float(allowance.get("observed_at") or 0) or None
        except (KeyError, TypeError, ValueError):
            return {"task": None, "reason": "review allowance is unknown or stale"}
        estimate = self.REVIEW_ESTIMATE_PERCENT
        if remaining - estimate <= reserve:
            return {"task": None, "reason": "the personal allowance reserve is protected"}
        if used + estimate > self.REVIEW_SHARE_PERCENT:
            return {"task": None, "reason": "the 10% review allowance share is in use"}
        provider, now = PROVIDERS[role], self.clock()
        candidates, skipped = [], []
        busy = self._conn().execute("SELECT 1 FROM dieter_pr_review_tasks WHERE provider=? AND lease_until>? LIMIT 1",
                                    (provider, now)).fetchone()
        # GitHub is read here, before the write lock is taken, and only until the first head this role may take; the
        # locked pass below checks the lease and backoff again.
        for item in ([] if busy else self.queue(100)):
            if role not in item["may_review"]:
                continue
            if is_open is not None and is_open(item["pr"]) is False:
                self.mark_closed(item["pr"])
                continue
            if authors is not None:
                task = self._conn().execute(
                    "SELECT attempts, retry_after FROM dieter_pr_review_tasks WHERE pr=? AND head_sha=? AND provider=?",
                    (item["pr"], item["head_sha"], provider)).fetchone()
                if task and (task["attempts"] >= self.REVIEW_MAX_ATTEMPTS or task["retry_after"] > now):
                    candidates.append(item)  # the locked pass names why it's skipped
                    continue
                written_by = authors(item["pr"], item["head_sha"])
                if written_by is None:
                    skipped.append(f"#{item['pr']}: couldn't read who wrote its commits")
                    continue
                if provider in written_by:
                    skipped.append(f"#{item['pr']}: {provider} wrote part of it")
                    continue
                candidates.append(item)
                break
            candidates.append(item)
        conn = self._conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            active = conn.execute(
                "SELECT * FROM dieter_pr_review_tasks WHERE provider=? AND lease_until>? LIMIT 1",
                (provider, now)).fetchone()
            if active:
                conn.rollback()
                if active["worker_id"] == worker_id:
                    return {"task": dict(active), "reason": "existing review lease"}
                return {"task": None, "reason": "one reviewer is already active for this provider"}
            eligible, row = None, None
            for item in candidates:  # skip a head in backoff or at its retry limit; offer the next one
                task = conn.execute(
                    "SELECT * FROM dieter_pr_review_tasks WHERE pr=? AND head_sha=? AND provider=?",
                    (item["pr"], item["head_sha"], provider)).fetchone()
                if task and task["attempts"] >= self.REVIEW_MAX_ATTEMPTS:
                    skipped.append(f"#{item['pr']}: review retry limit reached")
                elif task and task["retry_after"] > now:
                    skipped.append(f"#{item['pr']}: review retry backoff")
                else:
                    eligible, row = item, task
                    break
            if not eligible:
                conn.rollback()
                if skipped:
                    return {"task": None, "reason": "; ".join(skipped), "skipped": skipped}
                return {"task": None, "reason": "no eligible independent review is waiting"}
            token = secrets.token_urlsafe(24)
            attempts = int(row["attempts"] or 0) + 1 if row else 1
            conn.execute(
                "INSERT INTO dieter_pr_review_tasks (pr,head_sha,provider,worker_id,lease_token,lease_until,attempts,"
                "retry_after,last_error,created_at,updated_at,start_remaining,start_observed_at,reserved_percent) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(pr,head_sha,provider) DO UPDATE SET worker_id=excluded.worker_id,"
                "lease_token=excluded.lease_token,lease_until=excluded.lease_until,attempts=excluded.attempts,"
                "updated_at=excluded.updated_at,start_remaining=excluded.start_remaining,"
                "start_observed_at=excluded.start_observed_at,"
                # an earlier attempt that was never settled (its worker vanished) keeps its estimate as spent
                "used_percent=COALESCE(dieter_pr_review_tasks.used_percent,0)"
                "+COALESCE(dieter_pr_review_tasks.reserved_percent,0),reserved_percent=excluded.reserved_percent",
                (eligible["pr"], eligible["head_sha"], provider, worker_id, token,
                 now + self.REVIEW_LEASE_SECONDS, attempts, 0, "", now, now, remaining, observed_at,
                 self.REVIEW_ESTIMATE_PERCENT))
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        task = dict(conn.execute("SELECT * FROM dieter_pr_review_tasks WHERE pr=? AND head_sha=? AND provider=?",
                                 (eligible["pr"], eligible["head_sha"], provider)).fetchone())
        return {"task": dict(task, risk_reasons=eligible["reasons"], report_id=eligible["report_id"]),
                "reason": "review leased"}

    def renew(self, reviewer_role, pr, head_sha, worker_id, lease_token):
        provider, now = PROVIDERS.get(str(reviewer_role or "").lower()), self.clock()
        if not provider:
            return False
        changed = self._conn().execute(
            "UPDATE dieter_pr_review_tasks SET lease_until=?,updated_at=? WHERE pr=? AND head_sha=? AND provider=? "
            "AND worker_id=? AND lease_token=? AND lease_until>?",
            (now + self.REVIEW_LEASE_SECONDS, now, _pr(pr), _sha(head_sha), provider,
             _text(worker_id, 100), str(lease_token or ""), now)).rowcount
        if changed:
            self.db._commit()
        return bool(changed)

    def release(self, reviewer_role, pr, head_sha, worker_id, lease_token, error="", allowance=None):
        """Release an owned task with bounded exponential backoff; exact-head changes naturally leave the queue. A
        failed or timed-out review still used allowance, so it is settled against the share like a finished one."""
        provider, now = PROVIDERS.get(str(reviewer_role or "").lower()), self.clock()
        row = self._conn().execute(
            "SELECT * FROM dieter_pr_review_tasks WHERE pr=? AND head_sha=? AND provider=? AND worker_id=? "
            "AND lease_token=?", (_pr(pr), _sha(head_sha), provider, _text(worker_id, 100),
                                  str(lease_token or ""))).fetchone()
        if not row:
            return False
        self._settle(row, allowance)
        backoff = min(60 * (2 ** max(0, int(row["attempts"]) - 1)), 15 * 60)
        self._conn().execute(
            "UPDATE dieter_pr_review_tasks SET worker_id='',lease_token='',lease_until=0,retry_after=?,last_error=?,"
            "updated_at=? WHERE pr=? AND head_sha=? AND provider=?",
            (now + backoff, _text(error, 300), now, _pr(pr), _sha(head_sha), provider))
        self.db._commit()
        return True

    def finish(self, reviewer_role, pr, head_sha, worker_id, lease_token, allowance=None):
        """A review agent exited cleanly. It counts only when a review of this exact head from this provider was
        recorded; otherwise the task goes back with backoff, as a failure would. Either way its usage is settled
        against the review share (_settle)."""
        provider, now = PROVIDERS.get(str(reviewer_role or "").lower()), self.clock()
        if not provider:
            return {"recorded": False, "released": False}
        pr, head_sha = _pr(pr), _sha(head_sha)
        row = self._conn().execute(
            "SELECT * FROM dieter_pr_review_tasks WHERE pr=? AND head_sha=? AND provider=? AND worker_id=? "
            "AND lease_token=?", (pr, head_sha, provider, _text(worker_id, 100), str(lease_token or ""))).fetchone()
        if not row:
            return {"recorded": False, "released": False}
        self._settle(row, allowance)
        recorded = any(item["reviewer_provider"] == provider for item in self.reviews(pr, head_sha))
        if recorded:
            return {"recorded": True, "released": False}
        released = self.release(reviewer_role, pr, head_sha, worker_id, lease_token,
                                "review agent exited without recording a review")
        return {"recorded": False, "released": released}

    def _settle(self, row, allowance=None):
        """Turn a running review's held estimate into what it used. Only an allowance reading taken after the claim's
        reading can show that; the drop it shows counts (it also includes coding slots running alongside, so it errs
        high). With no newer reading (the same cached reading, unknown or stale) the estimate stays as the charge, so
        a review is never counted as free."""
        if row["start_remaining"] is None and not (row["reserved_percent"] or 0):
            return 0.0  # already settled
        allowance = allowance or {}
        charge = float(row["reserved_percent"] or 0) or self.REVIEW_ESTIMATE_PERCENT
        try:
            observed = float(allowance.get("observed_at") or 0)
            fresher = (allowance.get("availability") == "current" and row["start_remaining"] is not None
                       and row["start_observed_at"] is not None and observed > float(row["start_observed_at"]))
            if fresher:
                charge = max(0.0, float(row["start_remaining"]) - float(allowance["remaining_percent"]))
        except (KeyError, TypeError, ValueError):
            pass
        self._conn().execute(
            "UPDATE dieter_pr_review_tasks SET used_percent=COALESCE(used_percent,0)+?,reserved_percent=0,"
            "start_remaining=NULL,start_observed_at=NULL,updated_at=? WHERE pr=? AND head_sha=? AND provider=?",
            (charge, self.clock(), row["pr"], row["head_sha"], row["provider"]))
        self.db._commit()
        return charge

    def review_used_percent(self, reviewer_role, since):
        """Share of the provider's allowance spent on reviews since a time (the allowance window's start), counting
        the estimate held by reviews that are running or were never settled."""
        provider = PROVIDERS.get(str(reviewer_role or "").lower())
        if not provider:
            return 0.0
        row = self._conn().execute(
            "SELECT COALESCE(SUM(COALESCE(used_percent,0)+COALESCE(reserved_percent,0)),0) AS used "
            "FROM dieter_pr_review_tasks WHERE provider=? AND updated_at>=?",
            (provider, float(since or 0))).fetchone()
        return float(row["used"] or 0)

    def capacity(self, reviewer_role):
        provider, now = PROVIDERS.get(str(reviewer_role or "").lower()), self.clock()
        active = self._conn().execute(
            "SELECT pr,head_sha,worker_id,lease_until,attempts FROM dieter_pr_review_tasks "
            "WHERE provider=? AND lease_until>? LIMIT 1", (provider, now)).fetchone() if provider else None
        waiting = sum(1 for item in self.queue(100) if str(reviewer_role or "").lower() in item["may_review"])
        return {"provider": provider, "waiting": waiting, "active": dict(active) if active else None,
                "lease_minutes": self.REVIEW_LEASE_SECONDS // 60,
                "share_percent": self.REVIEW_SHARE_PERCENT}
