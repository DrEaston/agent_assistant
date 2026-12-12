"""Studio intake: shared request boilerplate is not a duplicate, and an area is not a dependency (Studio #167)."""

import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from apps.issues import intake
from apps.issues.store import StudioStore
from core.chat import lanes
from core.chat.builds import Builds
from core.chat.store import ChatStore
from core.usage_monitor import UsageMonitor
from database import Database, reset_current_user_id, set_current_user_id

# A synthetic stand-in for the constraints paragraph an assistant repeated on every request in one batch.
SHARED_DETAILS = ("Backlog intake only. Follow current Studio coordination and autonomy policies; deduplicate against "
                  "existing reports before implementation. No manual runner assignment or immediate dispatch. "
                  "Preserve existing privacy and cost controls.")

BATCH = [
    ("Memory retrieval regression suite",
     "Measure whether the assistant retrieves the right memories and respects corrections.",
     "Synthetic fixtures cover retrieval, stale facts, corrections and irrelevant context with repeatable scores."),
    ("Gemini development lane feasibility",
     "Investigate supported Gemini CLI automation using an existing subscription entitlement.",
     "Document supported noninteractive auth, quota, isolation and cost controls."),
    ("Strava onboarding check",
     "Check that a new athlete can connect Strava and see their first runs.",
     "A synthetic athlete completes onboarding and their first week appears."),
    ("Trainer history coverage report",
     "Show which weeks of training history are missing from each source.",
     "Coverage lists gaps per source and month for a synthetic history."),
    ("Imaging dataset inventory",
     "List the calcium imaging sessions available for research, with sizes and formats.",
     "An inventory page shows each session folder, its size and file format."),
    ("Cross-app context for Ask Dieter",
     "Let the chat use Kitchen, Trainer and Assistant context together when answering.",
     "A question about dinner and tomorrow's workout gets one combined answer."),
    ("Memory consolidation",
     "Merge near-identical saved notes and archive outdated ones on a schedule.",
     "Duplicate notes collapse into one and outdated notes move to an archive list."),
    ("Feedback buttons on answers",
     "Add a thumbs up or down on chat answers so bad answers are captured.",
     "A thumbs down saves the answer and the question for later review."),
    ("Local evaluation data set",
     "Build a held-out evaluation set for the local model experiments.",
     "A versioned split exists with counts per task type and no leakage."),
    ("Backlog health summary",
     "Summarize stale, blocked and duplicate Studio reports weekly.",
     "A weekly summary lists blocked reports with how long each has waited."),
    ("Regression verification after deploys",
     "After each deploy, rerun the regression tests against the live site.",
     "Each deploy shows which regression checks passed live."),
    ("Connector capability discovery",
     "Let agents ask which tools and permissions each connector offers.",
     "An agent lists available tools with their read or write permission."),
]


def templated(what, done, details=SHARED_DETAILS, who="ChatGPT"):
    return (f"Sent by {who} for Curtis.\n\n## What he wants\n{what}\n\n## How he'll know it works\n{done}\n\n"
            f"## Details (data, examples, constraints)\n{details}")


class Studio167IntakeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-167.db"))
        self.db.init()
        self.user = set_current_user_id(1)
        self.store = StudioStore(self.db)

    def tearDown(self):
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, title, detail, area):
        return self.db.add_app_feedback_report(title=title, area=area, page_url="", page_title="",
                                               reporter_name="ChatGPT (for Curtis)", reporter_email="",
                                               raw_feedback=detail)

    def file(self, title, detail, area="Assistant", **options):
        full = f"[ChatGPT] {title}"
        return intake.file_request(self.store, title=full, detail=detail, area=area, source="chatgpt",
                                   create=lambda: self.add(full, detail, area), **options)

    def test_studio_167_replayed_batch_accepts_distinct_requests_sharing_boilerplate(self):
        results = [self.file(title, templated(what, done)) for title, what, done in BATCH]
        rejected = [(title, r.get("matches")) for (title, _w, _d), r in zip(BATCH, results) if not r["created"]]
        self.assertEqual(rejected, [])
        self.assertEqual(len(self.store.reports("active")), len(BATCH))

    def test_studio_167_genuine_duplicates_are_still_caught(self):
        first = self.file(*BATCH[0][:1], templated(*BATCH[0][1:]))["report_id"]
        # The same request sent again.
        again = self.file(BATCH[0][0], templated(*BATCH[0][1:]))
        self.assertFalse(again["created"])
        self.assertEqual([m["id"] for m in again["matches"]], [first])
        # Same work under a new title, with different constraints.
        retitled = self.file("Memory recall scoring tests",
                             templated(BATCH[0][1], BATCH[0][2], details="Use only synthetic fixtures."))
        self.assertFalse(retitled["created"])
        self.assertEqual([m["id"] for m in retitled["matches"]], [first])
        # A plain (untemplated) report Curtis wrote is still matched on its words.
        plain = self.add("Shopping list loses checked items", "Checked items on the shopping list come back unchecked "
                         "after the page reloads on my phone", "Kitchen")
        repeat = self.file("Checked shopping items reappear",
                           templated("Checked items on the shopping list come back unchecked after the page reloads.",
                                     "Reloading the shopping list keeps checked items checked."), area="Kitchen")
        self.assertFalse(repeat["created"])
        self.assertEqual([m["id"] for m in repeat["matches"]], [plain])

    def test_studio_167_shared_constraints_alone_never_match(self):
        self.file(*BATCH[0][:1], templated(*BATCH[0][1:]))
        reason = intake._match_reason("[ChatGPT] Anything else", templated("Something unrelated.", "It works."),
                                      self.store.reports("active")[0])
        self.assertEqual(reason, "")

    def test_studio_167_same_area_is_not_a_dependency(self):
        blocked_elsewhere = self.add("Research roadmap waiting on a GPU", "Long-running research", "Assistant")
        filed = self.file(BATCH[2][0], templated(*BATCH[2][1:]))
        self.assertTrue(filed["created"])
        self.assertEqual(filed["after"], [])
        self.assertIn(blocked_elsewhere, filed["same_area"])
        report = self.store.report(filed["report_id"])
        self.assertEqual(report["after"], [])
        self.assertEqual(report["blocked_by"], [])
        # A reason to run in parallel is recorded, never an error.
        other = self.file(BATCH[3][0], templated(*BATCH[3][1:]), parallel_ok="Different module.")
        self.assertTrue(other["created"])
        # An explicit, concrete prerequisite still orders work.
        self.store.set_order(other["report_id"], after=[filed["report_id"]])
        self.assertEqual(self.store.report(other["report_id"])["blocked_by"], [filed["report_id"]])


class Studio167DuetReachTests(unittest.TestCase):
    """Eligible intake work reaches the Claude Duet lane by itself, with no manual dispatch."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "studio-167-duet.db"))
        self.db.init()
        self.user = set_current_user_id(1)
        self.env = mock.patch.dict(os.environ, {"DIETER_GITHUB_TOKEN": "gh", "DIETER_BUILD_TOKEN": "secret"})
        self.env.start()
        self.chats = ChatStore(self.db)
        self.sent = []
        self.builds = Builds(self.db, self.chats, dispatch=self.sent.append, pr_state=lambda _work: "open")
        self.studio = StudioStore(self.db)

    def tearDown(self):
        self.env.stop()
        reset_current_user_id(self.user)
        if self.db.conn:
            self.db.conn.close()
        self.tmp.cleanup()

    def add(self, title, detail, area):
        cur = self.db.connect().execute(
            "INSERT INTO app_feedback_reports (title,raw_feedback,user_id,area) VALUES (?,?,1,?)",
            (title, detail, area))
        self.db._commit()
        return cur.lastrowid

    def test_studio_167_filed_request_beside_unfinished_area_work_reaches_duet(self):
        now = time.time()
        UsageMonitor(self.db).record_snapshot(1, {
            "provider": "anthropic", "source_kind": "connector_agent", "product": "claude_duet",
            "usage_kind": "credit_spend", "product_pool": "Claude Duet credit", "period_kind": "credits",
            "spend_amount": 2, "currency": "USD", "availability": "current", "observed_at": now,
            "reset_at": now + 86400})
        # Unfinished Assistant work that is not running (as when it waits on a GPU).
        self.add("Research roadmap waiting on a GPU", "Long-running research", "Assistant")
        title = "[ChatGPT] " + BATCH[2][0]
        detail = templated(*BATCH[2][1:])
        filed = intake.file_request(self.studio, title=title, detail=detail, area="Assistant", source="chatgpt",
                                    create=lambda: self.add(title, detail, "Assistant"))
        ready = [{"id": r["id"], "area": r["area"]} for r in self.studio.reports("active")
                 if r["id"] == filed["report_id"] and not r["blocked_by"]]
        self.assertEqual([r["id"] for r in ready], [filed["report_id"]])

        def start_report(report_id):
            build = self.builds.start(self.chats.create("Work")["id"], "work", report_id=report_id,
                                      area="Assistant", idle=True)
            return build["status"] in {"queued", "starting", "working"}

        self.assertEqual(self.builds.idle_pick(1, ready, start_report, [], lambda *_args: False), 1)
        row = self.builds._latest_for("report_id", filed["report_id"])
        self.assertEqual((row["status"], row["builder_lane"]), ("queued", lanes.CLAUDE_DUET))
        claimed = self.builds.duet_claim("duet-test-worker")
        self.assertEqual((claimed["id"], claimed["claimed_by_worker"]), (row["id"], "duet-test-worker"))


if __name__ == "__main__":
    unittest.main()
