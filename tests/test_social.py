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


class SocialStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.db = Database(str(Path(self.tmp.name) / "social.db"))
        self.db.init()
        self.store = SocialStore(self.db)

    def tearDown(self):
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

    def test_studio_237_weekly_generation_is_idempotent_provider_neutral_and_notifies(self):
        candidates = [
            Candidate("running", "Completed a permitted run summary.", "coros", "/trainer/log", "Training log"),
            Candidate("milestone", "Completed a checked Dieter milestone.", "studio", "/studio/237", "Studio #237"),
        ]
        provider = FakeProvider([
            {"caption": "A sourced running update.", "claim_indexes": [0]},
            {"caption": "A sourced Dieter update.", "claim_indexes": [0]},
        ])
        notify = NotifyStore(self.db)
        service = WeeklyDraftService(self.store, provider, lambda _user, _week: candidates, notify)
        first = service.run(1, "2026-12-14")
        second = service.run(1, "2026-12-14")
        self.assertEqual(2, len(first))
        self.assertEqual({draft["id"] for draft in first}, {draft["id"] for draft in second})
        self.assertEqual(2, len(provider.calls))
        self.assertEqual("Social Studio drafts are ready", notify.item(1, "social-week:2026-12-14")["title"])

    def test_studio_327_week_key_uses_phoenix_date_at_sunday_utc_boundary(self):
        from apps.social.clock import today

        with patch.dict(os.environ, {"APP_TIMEZONE": "America/Phoenix"}):
            sunday = today(datetime(2026, 12, 21, 3, 28, tzinfo=timezone.utc))
            monday = today(datetime(2026, 12, 21, 7, 1, tzinfo=timezone.utc))

        self.assertEqual("2026-12-20", sunday.isoformat())
        self.assertEqual("2026-12-14", self.store.week_key(sunday))
        self.assertEqual("2026-12-21", monday.isoformat())
        self.assertEqual("2026-12-21", self.store.week_key(monday))

    def test_studio_328_weekly_runs_share_one_review_queue_notification(self):
        candidates = [Candidate("running", "A permitted run.", "coros", "/trainer/log", "Training log")]
        provider = FakeProvider([
            {"caption": "First week.", "claim_indexes": [0]},
            {"caption": "Second week.", "claim_indexes": [0]},
        ])
        notify = NotifyStore(self.db)
        service = WeeklyDraftService(self.store, provider, lambda _user, _week: candidates, notify)

        service.run(1, "2026-12-14")
        service.run(1, "2026-12-21")

        self.assertEqual([item["key"] for item in notify.posted(1)], ["social-week:2026-12-21"])
        self.assertEqual([item["key"] for item in notify.to_push()], ["social-week:2026-12-21"])
        self.assertEqual([item["key"] for item in notify.recent(1)], ["social-week:2026-12-14"])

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
        candidate = Candidate("running", "A permitted fact.", "coros", "/trainer/log", "Training log")
        provider = FakeProvider([{"caption": "Unsupported prose.", "claim_indexes": []}])
        WeeklyDraftService(self.store, provider, lambda _user, _week: [candidate]).run(1, "2026-12-14")
        skips = self.store.skips(1)
        self.assertEqual({"running", "milestone"}, {skip["kind"] for skip in skips})
        self.assertTrue(all(skip["reason"] for skip in skips))
        self.store.add_style_preference(1, "Keep captions matter-of-fact")
        self.assertEqual(["Keep captions matter-of-fact"], self.store.style_preferences(1))

    def test_studio_327_empty_sources_retry_and_existing_draft_clears_old_skip_without_provider_call(self):
        provider = FakeProvider([{"caption": "Recent sourced run.", "claim_indexes": [0]}])
        service = WeeklyDraftService(self.store, provider, lambda _user, _week: [])
        self.assertEqual([], service.run(1, "2026-12-14"))
        self.assertTrue(all("Waiting" in skip["reason"] for skip in self.store.skips(1)))

        candidate = Candidate("running", "A permitted run.", "coros", "/trainer/log", "COROS training log")
        service.candidates = lambda _user, _week: [candidate]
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
               VALUES ('coros', 'owned-run', 1, 'Run', '2026-12-15T14:00:00Z', 5000, 1500),
                      ('strava', 'restricted-run', 1, 'Run', '2026-12-16T14:00:00Z', 10000, 3000)""")
        conn.execute(
            """INSERT INTO app_feedback_reports
               (title, raw_feedback, status, user_id, updated_at)
               VALUES ('Shipped a Dieter improvement', 'test', 'done', 1, '2026-12-17 12:00:00'),
                      ('Still being built', 'test', 'in_progress', 1, '2026-12-17 12:00:00')""")
        self.db._commit()

        fixed_today = lambda: date(2026, 12, 21)
        candidates = WeeklyCandidates(self.db, today_fn=fixed_today)(1, "2026-12-14")

        self.assertEqual({"running", "milestone"}, {candidate.kind for candidate in candidates})
        self.assertEqual(["coros", "studio"], [candidate.source_kind for candidate in candidates])
        self.assertNotIn("restricted-run", " ".join(candidate.source_url for candidate in candidates))
        self.assertTrue(all(candidate.source_url.startswith("/") for candidate in candidates))

        provider = FakeProvider([
            {"caption": "A sourced owned-run update.", "claim_indexes": [0]},
            {"caption": "A sourced Dieter milestone.", "claim_indexes": [0]},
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

        self.assertEqual({"/apps/trainer/run/first-day", "/apps/trainer/run/last-day"}, urls)
        self.assertEqual({"coros", "zepp"}, source_kinds)
        validate_claims([Claim("A Zepp run", "zepp", "/apps/trainer/run/last-day", "Zepp training log")])


if __name__ == "__main__":
    unittest.main()
