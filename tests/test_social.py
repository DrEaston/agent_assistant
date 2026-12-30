import tempfile
import unittest
import os
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

from apps.social.store import SocialStore
from apps.social.generation import Candidate, WeeklyDraftService
from apps.social.sources import WeeklyCandidates
from core.ai import FakeProvider
from core.notify.store import NotifyStore
from core.sourced_drafts import Claim, DraftValidationError, validate_claims
from core.social_graphics import render_claim_graphic
from database import Database


RUNS = [
    Candidate("running", "Ran 3 miles on May 5, 2026.", "coros", "/apps/trainer/run/12", "Training log"),
    Candidate("running", "Ran 5 miles on May 8, 2026.", "zepp", "/apps/trainer/log", "Training log"),
]
RUN_ANSWER = {"caption": "I ran 3 miles on May 5 and 5 miles on May 8. Where I stopped the first time, "
                         "I was just over halfway through the second run.", "claim_indexes": [0, 1]}


class SocialStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "social.db"))
        self.db.init()
        self.store = SocialStore(self.db)

    def tearDown(self):
        self.db.connect().close()
        self.tmp.cleanup()

    def test_studio_237_manual_week_has_two_independent_sourced_drafts(self):
        drafts = self.store.create_fixture_week(1, "2026-12-14")
        self.assertEqual({"running", "milestone"}, {draft["kind"] for draft in drafts})
        self.assertTrue(all(draft["claims"][0]["source_url"].startswith("/") for draft in drafts))
        self.assertEqual(2, len(self.store.create_fixture_week(1, "2026-12-14")))
        self.assertEqual(2, len(self.store.queue(1)))

    def test_studio_237_edits_and_review_transitions_are_durable(self):
        draft = self.store.create_fixture_week(1, "2026-12-14")[0]
        draft = self.store.edit(1, draft["id"], "Current reviewed caption")
        self.assertEqual("editing", draft["status"])
        self.assertEqual("approved", self.store.transition(1, draft["id"], "approve")["status"])
        copied = self.store.transition(1, draft["id"], "copy")
        self.assertEqual("Current reviewed caption", copied["caption"])
        rejected = self.store.transition(1, draft["id"], "reject")
        with self.assertRaises(DraftValidationError):
            self.store.transition(1, rejected["id"], "approve")
        self.assertEqual("editing", self.store.transition(1, rejected["id"], "edit")["status"])

    def test_studio_237_rejects_restricted_external_or_unsourced_claims(self):
        bad = (
            Claim("A Strava result", "strava", "/apps/trainer", "Workout"),
            Claim("An external claim", "project", "https://example.com", "Website"),
        )
        for claim in bad:
            with self.subTest(claim=claim):
                with self.assertRaises(DraftValidationError):
                    validate_claims([claim])
        with self.assertRaises(DraftValidationError):
            validate_claims([])

    def test_studio_237_attached_assets_keep_alt_text_and_graphics_use_claims(self):
        draft = self.store.create_fixture_week(1, "2026-12-14")[0]
        saved = self.store.attach_media(1, draft["id"], "med-approved", "Runner on a track")
        self.assertEqual((saved["assets"][0]["media_id"], saved["assets"][0]["alt_text"]),
                         ("med-approved", "Runner on a track"))
        graphic = render_claim_graphic(draft["kind_label"], [claim["claim_text"] for claim in draft["claims"]])
        self.assertTrue(graphic.startswith(b"\x89PNG"))
        with self.assertRaises(ValueError):
            render_claim_graphic("No facts", [])

    def test_studio_237_weekly_generation_is_idempotent_provider_neutral_without_alerts(self):
        candidates = [
            *RUNS,
            Candidate("milestone", "Compare microscope images side by side", "studio", "/studio/237", "Studio #237"),
        ]
        provider = FakeProvider([
            RUN_ANSWER,
            {"caption": "Spot the difference? I can put two microscope images side by side now.", "claim_indexes": [0]},
        ])
        notify = NotifyStore(self.db)
        service = WeeklyDraftService(self.store, provider, lambda _user, _week: candidates, notify)
        first = service.run(1, "2026-12-14")
        second = service.run(1, "2026-12-14")
        self.assertEqual(2, len(first))
        self.assertEqual({draft["id"] for draft in first}, {draft["id"] for draft in second})
        self.assertEqual(2, len(provider.calls))
        self.assertEqual([], notify.posted(1))

    def test_studio_327_week_key_uses_phoenix_date_at_sunday_utc_boundary(self):
        from apps.social.clock import today

        with patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            sunday = today(datetime(2026, 12, 21, 3, 28, tzinfo=timezone.utc))
            monday = today(datetime(2026, 12, 21, 7, 1, tzinfo=timezone.utc))

        self.assertEqual("2026-12-20", sunday.isoformat())
        self.assertEqual("2026-12-14", self.store.week_key(sunday))
        self.assertEqual("2026-12-21", monday.isoformat())
        self.assertEqual("2026-12-21", self.store.week_key(monday))

    def test_studio_328_weekly_runs_retire_only_owners_old_alerts(self):
        notify = NotifyStore(self.db)
        for user in (1, 2):
            notify.post(user, "social", "social-week:2026-04-27", "Old", kind="review", push=True)
        service = WeeklyDraftService(self.store, FakeProvider([RUN_ANSWER]), lambda *_: RUNS, notify)
        service.run(1, "2026-05-04")
        self.assertEqual([], service.run(1, "2026-05-11"))
        self.assertEqual([], notify.posted(1))
        self.assertEqual(1, len(notify.posted(2)))
        self.assertFalse(any(row["user_id"] == 1 for row in notify.to_push()))
        self.assertEqual(1, len(notify.recent(1)))

    def test_studio_328_review_queue_closes_only_after_all_drafts_are_resolved(self):
        drafts = self.store.create_fixture_week(1, "2026-12-14")
        self.assertEqual(2, len(self.store.pending_review(1)))
        self.store.transition(1, drafts[0]["id"], "reject")
        self.assertEqual(1, len(self.store.pending_review(1)))
        approved = self.store.transition(1, drafts[1]["id"], "approve")
        self.assertEqual(1, len(self.store.pending_review(1)))
        self.store.transition(1, approved["id"], "copy")
        self.assertEqual([], self.store.pending_review(1))

    def test_studio_237_unsafe_generation_becomes_visible_skip_and_style_is_explicit(self):
        candidates = RUNS
        provider = FakeProvider([{"caption": "Unsupported prose.", "claim_indexes": []}])
        WeeklyDraftService(self.store, provider, lambda _user, _week: candidates).run(1, "2026-12-14")
        skips = self.store.skips(1)
        self.assertEqual({"running", "milestone"}, {skip["kind"] for skip in skips})
        self.assertTrue(all(skip["reason"] for skip in skips))
        self.store.add_style_preference(1, "Keep captions matter-of-fact")
        self.assertEqual(["Keep captions matter-of-fact"], self.store.style_preferences(1))

    def test_studio_327_empty_sources_retry_and_existing_draft_clears_old_skip_without_provider_call(self):
        provider = FakeProvider([RUN_ANSWER])
        service = WeeklyDraftService(self.store, provider, lambda _user, _week: [])
        self.assertEqual([], service.run(1, "2026-12-14"))
        self.assertTrue(all("Waiting" in skip["reason"] for skip in self.store.skips(1)))

        candidates = RUNS
        service.candidates = lambda _user, _week: candidates
        made = service.run(1, "2026-12-14")
        calls_after_draft = len(provider.calls)
        self.store.skip(1, "2026-12-14", "running", "Old message")
        again = service.run(1, "2026-12-14")

        self.assertEqual(made[0]["id"], again[0]["id"])
        self.assertEqual(calls_after_draft, len(provider.calls))
        self.assertNotIn("running", {skip["kind"] for skip in self.store.skips(1)})

    def test_studio_327_manual_action_runs_genuine_source_service(self):
        from apps.social import routes

        service = Mock()
        with patch.object(routes, "_admin"), patch.object(routes, "_draft_service", return_value=service), \
             patch.object(routes, "get_current_user_id", return_value=7):
            response = routes.draft_week(Mock())

        service.run.assert_called_once_with(7)
        self.assertEqual(303, response.status_code)

    def test_studio_237_weekly_candidates_use_owned_runs_and_completed_milestones_only(self):
        conn = self.db.connect()
        conn.execute(
            """INSERT INTO trainer_imported_workouts
               (source, external_id, user_id, activity_type, started_at, distance_meters, moving_time_seconds)
               VALUES ('coros', '123', 1, 'Run', '2026-12-15T14:00:00Z', 5000, 1500),
                      ('coros', '124', 1, 'Run', '2026-12-16T14:00:00Z', 8047, 2400),
                      ('strava', 'restricted-run', 1, 'Run', '2026-12-16T14:00:00Z', 10000, 3000)""")
        conn.execute(
            """INSERT INTO app_feedback_reports
               (title, raw_feedback, status, user_id, updated_at)
               VALUES ('Show recipe adjustments beside the original', 'test', 'done', 1, '2026-12-17 12:00:00'),
                      ('Still being built', 'test', 'in_progress', 1, '2026-12-17 12:00:00')""")
        self.db._commit()

        fixed_today = lambda: date(2026, 12, 21)
        candidates = WeeklyCandidates(self.db, today_fn=fixed_today)(1, "2026-12-14")

        self.assertEqual({"running", "milestone"}, {candidate.kind for candidate in candidates})
        self.assertEqual(["coros", "coros", "studio"], [candidate.source_kind for candidate in candidates])
        self.assertNotIn("restricted-run", " ".join(candidate.source_url for candidate in candidates))
        self.assertTrue(all(candidate.source_url.startswith("/") for candidate in candidates))

        provider = FakeProvider([
            {"caption": "I went from 3.11 miles on Dec 15 to 5 miles on Dec 16.", "claim_indexes": [1, 0]},
            {"caption": "How much did I change? I can see my recipe adjustments beside the original.", "claim_indexes": [0]},
        ])
        drafts = WeeklyDraftService(
            self.store, provider, WeeklyCandidates(self.db, today_fn=fixed_today)
        ).run(1, "2026-12-14")
        self.assertEqual({"running", "milestone"}, {draft["kind"] for draft in drafts})
        self.assertEqual(2, len(provider.calls))

    def test_studio_327_running_candidates_use_previous_seven_completed_local_days(self):
        conn = self.db.connect()
        conn.execute(
            """INSERT INTO trainer_imported_workouts
               (source, external_id, user_id, activity_type, started_at, distance_meters, moving_time_seconds)
               VALUES ('coros', 'old-edge', 1, 'Run', '2026-12-12T23:59:59', 1000, 300),
                      ('coros', 'first-day', 1, 'Run', '2026-12-13T00:00:00', 2000, 600),
                      ('zepp', 'last-day', 1, 'TrailRun', '2026-12-19T23:59:59', 3000, 900),
                      ('coros', 'today', 1, 'Run', '2026-12-20T00:00:00', 4000, 1200),
                      ('strava', 'restricted', 1, 'Run', '2026-12-18T12:00:00', 5000, 1500)""")
        self.db._commit()

        candidates = WeeklyCandidates(self.db, today_fn=lambda: date(2026, 12, 20))(1, "2026-12-14")
        urls = {candidate.source_url for candidate in candidates if candidate.kind == "running"}
        source_kinds = {candidate.source_kind for candidate in candidates if candidate.kind == "running"}

        self.assertEqual({"/apps/trainer/log?year=2026"}, urls)
        self.assertEqual({"coros", "zepp"}, source_kinds)
        validate_claims([Claim("A Zepp run", "zepp", "/apps/trainer/run/last-day", "Zepp training log")])


    def test_studio_449_local_offsets_and_miles_before_selection(self):
        with patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            self.db.connect().executemany(
                """INSERT INTO trainer_imported_workouts
                   (source, external_id, user_id, activity_type, started_at, distance_meters, moving_time_seconds)
                   VALUES ('coros', ?, 1, 'Run', ?, ?, 1800)""",
                [("1", "2026-01-01T06:59:59Z", 1000), ("2", "2026-01-01T07:00:00Z", 3218.688),
                 ("3", "2026-01-08T06:59:59Z", 8046.72), ("4", "2026-01-08T07:00:00Z", 9000)])
            facts = WeeklyCandidates(self.db, lambda: date(2026, 1, 8))(1, "2026-01-05")
            self.assertEqual({"Ran 2 miles on Jan 1, 2026.", "Ran 5 miles on Jan 7, 2026."},
                             {c.text for c in facts})
            self.assertIn("Jan 01, 2026", facts[0].source_label)
            self.assertIn("Jan 07, 2026", facts[0].source_label)

    def test_studio_449_graphic_uses_actual_run_order_and_relative_distance(self):
        from io import BytesIO
        from PIL import Image

        graphic = render_claim_graphic("Running", [r.text for r in reversed(RUNS)])
        with Image.open(BytesIO(graphic)) as image:
            self.assertEqual(image.getpixel((150, 498)), image.getpixel((600, 498)))
            self.assertNotEqual(image.getpixel((800, 498)), image.getpixel((800, 788)))
            self.assertEqual(image.getpixel((150, 498)), image.getpixel((800, 788)))

    def test_studio_449_skip_bad_or_duplicate_stories_without_repeat_calls(self):
        for index, answer in enumerate([
            dict(RUN_ANSWER, claim_indexes=[-1, 0]), dict(RUN_ANSWER, claim_indexes=[1, 1]),
            dict(RUN_ANSWER, claim_indexes=[0]), dict(RUN_ANSWER, caption="This week " + RUN_ANSWER["caption"]),
            dict(RUN_ANSWER, caption="A personal record! " + RUN_ANSWER["caption"]),
            dict(RUN_ANSWER, caption="I ran 400 miles. " + RUN_ANSWER["caption"]),
            dict(RUN_ANSWER, caption="I ran 5 miles on May 5 and 3 miles on May 8."),
            dict(RUN_ANSWER, caption="I doubled my distance. " + RUN_ANSWER["caption"]),
            {"caption": "", "claim_indexes": []},
        ]):
            with self.subTest(answer=answer):
                provider = FakeProvider([answer])
                service = WeeklyDraftService(self.store, provider, lambda *_: RUNS)
                for _ in range(2):
                    self.assertEqual([], service.run(1, str(index)))
                self.assertEqual(1, len(provider.calls))
        provider = FakeProvider([RUN_ANSWER])
        service = WeeklyDraftService(self.store, provider, lambda *_: RUNS[:1])
        self.assertEqual([], service.run(1, "2026-05-04"))
        self.assertFalse(provider.calls)
        service.candidates = lambda *_: RUNS
        draft, = service.run(1, "2026-05-04")
        self.assertEqual("proposed", draft["status"])
        self.store.edit(1, draft["id"], "My own wording")
        self.assertEqual("My own wording", service.run(1, "2026-05-04")[0]["caption"])
        self.assertEqual([], service.run(1, "2026-05-11"))
        self.assertEqual(1, len(provider.calls))

    def test_studio_449_private_and_internal_sources_never_reach_provider(self):
        self.db.connect().executemany(
            """INSERT INTO app_feedback_reports (title, raw_feedback, status, user_id, updated_at)
               VALUES (?, 'private body', 'done', 1, '2026-05-05 16:00:00')""",
            [(t,) for t in ["[Claude] Compare microscope images side by side", "Fix pipeline.yml",
                            "Update access token", "Studio #123", "Refactor code", "New password",
                            "Show Jane Doe's appointment in Phoenix", "Reduce build log noise",
                            "Show build logs", "Show running routes around Portland"]])
        facts = list(WeeklyCandidates(self.db, lambda: date(2026, 5, 6))(1, "2026-05-04"))
        self.assertEqual(["Compare microscope images side by side"], [c.text for c in facts])
        self.assertTrue(facts[0].source_url.startswith("/apps/issues/"))
        facts.extend([Candidate("milestone", "Restricted", "strava", "/log", "Log"),
                      Candidate("milestone", "External", "project", "https://example.org", "Page")])
        caption = ("Which details changed between shots? I can put two microscope images side by side "
                   "instead of flipping back and forth.")
        provider = FakeProvider([{"caption": caption, "claim_indexes": [0]}])
        service = WeeklyDraftService(self.store, provider, lambda *_: facts)
        draft, = service.run(1, "2026-05-04")
        self.assertEqual(caption, draft["caption"])
        for excluded in ("Restricted", "External", "private body", "/apps/", "Claude", "Studio #"):
            self.assertNotIn(excluded, provider.calls[0]["message"])
        unsupported = FakeProvider([{"caption": "I can compare microscope images and identify new species.",
                                     "claim_indexes": [0]}])
        self.assertEqual([], WeeklyDraftService(self.store, unsupported, lambda *_: facts).run(2, "2026-05-04"))


    def test_studio_449_owner_launcher_and_private_preview(self):
        from apps.launcher import today
        from apps.social import routes
        from core import ui

        request = Mock()
        request.state.current_user = {"role": "admin"}
        user = {"user_name": "", "now": datetime(2026, 5, 10)}
        self.assertNotIn("/apps/social", today.render(**user).body.decode())
        owner = today.render(**user, studio={"open": 0}).body.decode()
        self.assertIn('data-app="social"', owner)
        self.assertIn('class="tile accent-today" href="/apps/social"', owner)
        token = ui.set_visible_apps({"trainer"})
        try:
            self.assertNotIn("/apps/social", today.render(**user, studio={}).body.decode())
        finally:
            ui.reset_visible_apps(token)

        draft, = WeeklyDraftService(self.store, FakeProvider([RUN_ANSWER]), lambda *_: RUNS).run(1, "2026-05-04")
        self.assertNotIn(draft["caption"], owner)
        self.store.attach_media(1, draft["id"], "photo1", "Mountain trail")
        media = Mock()
        media.social_items.return_value = [{"id": "photo1", "title": "Trail"}]
        with patch.object(routes, "_admin") as admin, patch.object(routes, "_store", return_value=self.store), \
             patch.object(routes, "get_current_user_id", return_value=1), \
             patch.object(routes.media_connector, "store", return_value=media):
            page = routes.queue(request).body.decode()
            admin.assert_called_once_with(request)
            self.assertIn("Suggested posts", page)
            self.assertIn('class="post-caption">' + draft["caption"], page)
            self.assertIn('class="post-editor" id="edit-1" hidden', page)
            self.assertIn("Check sources (2)", page)
            self.assertIn("Nothing gets published", page)
            self.assertIn("/media/photo1/file", page)
            self.assertNotIn("Week of", page)
            self.assertNotIn("Copy caption", page)
            media.social_items.return_value = []
            self.assertNotIn("/media/photo1/file", routes.queue(request).body.decode())
            routes.act(request, draft["id"], "approve")
            self.assertIn("Copy caption", routes.queue(request).body.decode())
            self.assertEqual(draft["caption"], routes.approved_caption(request, draft["id"]).body.decode())
            self.assertEqual(draft["caption"], routes.act(request, draft["id"], "copy").body.decode())
            self.assertIn("Copied and discarded (1)", routes.queue(request).body.decode())
            routes.act(request, draft["id"], "reject")
            with self.assertRaises(routes.HTTPException) as stale:
                routes.approved_caption(request, draft["id"])
            self.assertEqual(409, stale.exception.status_code)
            self.assertFalse(any("publish" in route.path for route in routes.router.routes))

    def test_studio_449_style_updates_are_explicit_and_owner_scoped(self):
        for user_id in (1, 2):
            self.store.add_style_preference(user_id, "Keep it short")
        self.store.add_style_preference(1, "Use plain language", "Keep it short")
        self.assertEqual(["Keep it short"], self.store.style_preferences(2))
        self.assertEqual(["Use plain language"], self.store.style_preferences(1))


if __name__ == "__main__":
    unittest.main()
