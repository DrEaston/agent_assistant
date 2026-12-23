import unittest

from apps.issues import merges


class Response:
    def __init__(self, status=200, data=None):
        self.status_code = status
        self._data = data or {}

    def json(self):
        return self._data


class Notifications:
    def __init__(self):
        self.items = []
        self.done_keys = []

    def post(self, user_id, app, key, title, **fields):
        old = next((item for item in self.items if item["key"] == key), None)
        if old:
            old.update(title=title, **fields)
            return old["id"]
        item = dict(id=len(self.items) + 1, user_id=user_id, app=app, key=key, title=title, **fields)
        self.items.append(item)
        return item["id"]

    def posted(self, user_id):
        return [item for item in self.items if item["key"] not in self.done_keys]

    def done(self, user_id, key):
        self.done_keys.append(key)


def held(number=42, conclusion="success"):
    return {"number": number, "title": "Let builds continue (Studio #81)",
            "body": "Adds the missing approval step.", "state": "open", "html_url": "https://example/pr",
            "labels": [{"name": "hold"}], "head": {"sha": "abc", "ref": "chat/work"}, "mergeable": True,
            "_conclusion": conclusion}


class HeldMergeTests(unittest.TestCase):
    def test_finished_build_posts_safety_workflow_pull_before_hold_label_arrives(self):
        notify = Notifications()
        pull = held()
        pull["labels"] = []

        def request(method, path, **kwargs):
            if path == "/pulls/42":
                return Response(data=pull)
            if path == "/pulls/42/files":
                return Response(data=[{"filename": ".github/workflows/deploy.yml"}])
            raise AssertionError((method, path))

        self.assertEqual(merges.sync_pull(notify, 1, 42, request), 1)
        self.assertEqual(notify.items[0]["key"], "merge:42")

    def test_finished_build_ignores_ordinary_and_build_queue_pulls(self):
        notify = Notifications()
        pull = held()
        pull["labels"] = []

        def request(method, path, **kwargs):
            return Response(data=pull if path == "/pulls/42" else [{"filename": "core/chat/builds.py"}])

        self.assertEqual(merges.sync_pull(notify, 1, 42, request), 0)
        self.assertEqual(notify.items, [])

    def test_studio_310_risk_high_waiting_for_automated_review_is_not_his_task(self):
        notify = Notifications()
        pull = held()
        pull["labels"] = [{"name": "risk-high"}]

        def request(method, path, **kwargs):
            if path == "/pulls/711":
                return Response(data=pull)
            if path == "/pulls/711/files":
                return Response(data=[{"filename": "core/chat/builds.py"}])
            raise AssertionError((method, path))

        self.assertEqual(merges.sync_pull(notify, 1, 711, request), 0)
        self.assertEqual(notify.items, [])

    def test_sync_posts_each_hold_with_push_and_closes_stale_items(self):
        notify = Notifications()
        notify.post(1, "studio", "merge:9", "Old", kind="merge", url="/apps/issues/merges/9")
        pull = held()

        def request(method, path, **kwargs):
            if path == "/pulls":
                return Response(data=[pull])
            if path == "/pulls/42":
                return Response(data=pull)
            return Response(data={"number": 9, "state": "closed", "merged": True})

        self.assertEqual(merges.sync(notify, 1, request), 1)
        item = next(item for item in notify.posted(1) if item["key"] == "merge:42")
        self.assertEqual(item["title"], "Held for you: Let builds continue (Studio #81)")
        self.assertEqual(item["url"], "/apps/issues/merges/42")
        self.assertTrue(item["push"])
        self.assertIn("Unblocks #81", item["body"])
        self.assertIn("merge:9", notify.done_keys)

    def test_studio_231_sync_closes_merged_ordinary_ready_to_merge_item(self):
        notify = Notifications()
        notify.post(1, "studio", "merge:8", "Ready", kind="merge", url="https://github.com/example/pull/8")

        def request(method, path, **kwargs):
            if path == "/pulls":
                return Response(data=[])
            return Response(data={"number": 8, "state": "closed", "merged": True})

        merges.sync(notify, 1, request)

        self.assertIn("merge:8", notify.done_keys)

    def test_sync_keeps_an_open_ordinary_ready_to_merge_item(self):
        notify = Notifications()
        notify.post(1, "studio", "merge:8", "Ready", kind="merge", url="https://github.com/example/pull/8")

        def request(method, path, **kwargs):
            if path == "/pulls":
                return Response(data=[])
            return Response(data={"number": 8, "state": "open", "merged": False, "mergeable": True})

        merges.sync(notify, 1, request)

        self.assertNotIn("merge:8", notify.done_keys)

    def test_studio_368_draft_pull_is_not_posted_as_ready_to_merge(self):
        notify = Notifications()
        pull = held()
        pull.update(draft=True, labels=[{"name": "risk-normal"}])

        def request(method, path, **kwargs):
            return Response(data=pull)

        self.assertFalse(merges.post_ready(notify, 1, 42, "Draft change", request=request))
        self.assertEqual([], notify.items)

    def test_studio_368_ready_item_clears_when_pull_returns_to_draft(self):
        notify = Notifications()
        notify.post(1, "studio", "merge:8", "Ready", kind="merge",
                    url="https://github.com/example/pull/8")

        merges.watch(notify, 1, state=lambda number, repo: "ineligible")

        self.assertIn("merge:8", notify.done_keys)

    def test_studio_368_unmergeable_pull_is_not_posted_as_ready(self):
        notify = Notifications()
        pull = held()
        pull.update(mergeable=False, labels=[{"name": "risk-normal"}])

        def request(method, path, **kwargs):
            return Response(data=pull)

        self.assertFalse(merges.post_ready(notify, 1, 42, "Conflicting change", request=request))
        self.assertEqual([], notify.items)

    def test_summary_skips_markdown_heading_and_uses_first_prose_paragraph(self):
        pull = held()
        pull["body"] = ("## What changes for you\n\n"
                        "Always on tries the Codex worker first. Work started by hand still uses Claude.\n\n"
                        "## How to check\n\nTry the next background build.")

        summary = merges._plain_words(pull)

        self.assertTrue(summary.startswith(
            "Always on tries the Codex worker first. Work started by hand still uses Claude."))
        self.assertNotIn("What changes for you", summary)
        self.assertIn("Unblocks #81", summary)

    def test_summary_uses_title_when_body_has_only_headings(self):
        pull = held()
        pull["title"] = "Keep background work moving"
        pull["body"] = "## What changes for you\n\n## How to check"

        self.assertEqual(merges._plain_words(pull), "Keep background work moving")

    def test_studio_085_merge_is_available_only_after_tests_pass(self):
        pull = held(conclusion="failure")

        def request(method, path, **kwargs):
            if path == "/pulls/42":
                return Response(data=pull)
            return Response(data={"workflow_runs": [{"id": 7, "name": "ci", "head_sha": "abc",
                                                       "created_at": "2026-12-07T20:00:00Z",
                                                       "status": "completed", "conclusion": pull["_conclusion"]}]})

        self.assertEqual(merges.detail(42, request)["ci"], "retrying")
        result = merges.merge(42, request)
        self.assertFalse(result["ok"])
        self.assertIn("haven't passed", result["message"])

    def test_missing_ci_run_never_allows_merge(self):
        pull = held()
        calls = []

        def request(method, path, **kwargs):
            calls.append((method, path))
            if path == "/pulls/42":
                return Response(data=pull)
            return Response(data={"workflow_runs": []})

        self.assertEqual(merges.detail(42, request)["ci"], "pending")
        self.assertFalse(merges.merge(42, request)["ok"])
        self.assertNotIn(("PUT", "/pulls/42/merge"), calls)

    def test_startup_failure_is_retried_and_never_allows_merge(self):
        pull = held()
        calls = []

        def request(method, path, **kwargs):
            calls.append((method, path))
            if path == "/pulls/42":
                return Response(data=pull)
            if path == "/actions/runs":
                return Response(data={"workflow_runs": [{"id": 249, "name": "ci", "head_sha": "abc",
                    "created_at": "2026-12-07T20:00:00Z", "status": "completed",
                    "conclusion": "startup_failure"}]})
            return Response(status=201)

        self.assertEqual(merges.detail(42, request)["ci"], "retrying")
        self.assertIn(("POST", "/actions/runs/249/rerun"), calls)
        self.assertFalse(merges.merge(42, request)["ok"])
        self.assertNotIn(("PUT", "/pulls/42/merge"), calls)

    def test_merge_squashes_deletes_branch_and_starts_deploy(self):
        pull = held()
        calls = []

        def request(method, path, **kwargs):
            calls.append((method, path, kwargs.get("json")))
            if path == "/pulls/42":
                return Response(data=pull)
            if path == "/actions/runs":
                return Response(data={"workflow_runs": [{"id": 7, "name": "ci", "head_sha": "abc",
                    "created_at": "2026-12-07T20:00:00Z", "status": "completed",
                    "conclusion": "success"}]})
            if path == "/pulls/42/merge":
                return Response(data={"merged": True})
            return Response(status=204)

        self.assertTrue(merges.merge(42, request)["ok"])
        self.assertIn(("PUT", "/pulls/42/merge", {"merge_method": "squash"}), calls)
        self.assertIn(("DELETE", "/git/refs/heads/chat%2Fwork", None), calls)
        self.assertIn(("POST", "/actions/workflows/deploy.yml/dispatches", {"ref": "main"}), calls)


if __name__ == "__main__":
    unittest.main()
