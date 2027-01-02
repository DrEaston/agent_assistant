import json
import unittest
from unittest.mock import Mock, call, patch

from fastapi import Request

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

    def test_closed_pull_refresh_skips_ci_and_rerun(self):
        def request(method, path, **kwargs):
            self.assertEqual((method, path), ("GET", "/pulls/42"))
            return Response(data=dict(held(), state="closed"))

        self.assertEqual(merges.detail(42, request)["ci"], "none")

    def test_studio_399_inline_merge_uses_one_connection_without_redirect_or_refetch(self):
        from apps.issues import routes
        from core.notify import routes as notify

        request = Request({"type": "http", "query_string": b"", "headers": [(b"accept", b"application/json")]})
        with (patch.object(routes, "admin") as admin, patch.object(routes, "_user_id", return_value=1),
              patch.object(notify, "store") as store, patch.object(routes, "answer_merge_questions") as answer,
              patch.object(merges.httpx, "Client") as client):
            send = client.return_value.__enter__.return_value.request
            send.side_effect = [
                Response(data=held()),
                Response(data={"workflow_runs": [{"name": "ci", "head_sha": "abc", "status": "completed",
                                                  "conclusion": "success"}]}),
                Response(data={"merged": True}), Response(204), Response(204),
            ]
            response = routes.held_merge_action(42, request)
            admin.assert_called_once_with(request)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(json.loads(response.body)["ok"])
            client.assert_called_once()
            self.assertEqual([call.args[0] for call in send.call_args_list], ["GET", "GET", "PUT", "DELETE", "POST"])
            store.return_value.done.assert_called_once_with(1, merges.key(42))
            answer.assert_called_once_with(42)

    def test_merge_failure_inline_and_plain_form(self):
        from apps.issues import routes

        result = {"ok": False, "message": "Still running"}
        with (patch.object(routes, "admin"), patch.object(merges, "merge", return_value=result),
              patch.object(routes, "answer_merge_questions") as answer):
            for accept in (b"application/json", b"text/html"):
                request = Request({"type": "http", "query_string": b"", "headers": [(b"accept", accept)]})
                response = routes.held_merge_action(42, request)
                if accept == b"application/json":
                    self.assertEqual(json.loads(response.body), result)
                else:
                    self.assertEqual(response.status_code, 303)
                    self.assertIn("message=Still%20running", response.headers["location"])
            answer.assert_not_called()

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
        self.assertIn(("POST", "/actions/workflows/deploy.yml/dispatches",
                       {"ref": "main", "inputs": {"skip_eligible": "true"}}), calls)

    def merge_with_deploy_checks(self, *responses):
        request = Mock(side_effect=[
            Response(data=held()),
            Response(data={"workflow_runs": [{"name": "ci", "head_sha": "abc", "status": "completed",
                                               "conclusion": "success"}]}),
            Response(data={"merged": True, "sha": "  " + "b" * 40 + "  "}),
            Response(204),  # branch deletion
            *responses,
        ])
        with patch("time.sleep"):
            result = merges.merge(42, request)
        self.assertEqual(result, {"ok": True, "message": "Merged. Dieter started the deploy."})
        self.assertEqual(request.call_args_list[3], call("DELETE", "/git/refs/heads/chat%2Fwork", repo=merges.REPO))
        return request.call_args_list[4:]

    def test_studio_522_existing_deploy_for_merge_commit_skips_dispatch(self):
        for status in ("queued", "in_progress", "completed"):
            with self.subTest(status=status):
                run = {"head_sha": "b" * 40, "status": status}
                calls = self.merge_with_deploy_checks(Response(data={"workflow_runs": [run]}))
                self.assertEqual(calls, [
                    call("GET", "/actions/workflows/deploy.yml/runs", repo=merges.REPO, timeout=2,
                         params={"branch": "main", "head_sha": "b" * 40, "per_page": 1}),
                ])

    def test_studio_522_push_deploy_appears_on_retry(self):
        calls = self.merge_with_deploy_checks(
            Response(data={"workflow_runs": []}),
            Response(data={"workflow_runs": [{"head_sha": "b" * 40}]}),
        )
        self.assertEqual([item.args[0] for item in calls], ["GET", "GET"])

    def test_studio_522_missing_or_unconfirmed_deploy_dispatches_skip_eligible(self):
        empty = Response(data={"workflow_runs": []})
        other = Response(data={"workflow_runs": [{"head_sha": "c" * 40}]})
        for checks in ((empty, empty), (other, other), (Response(503),), (merges.httpx.ReadTimeout("timeout"),)):
            with self.subTest(checks=checks):
                calls = self.merge_with_deploy_checks(*checks, Response(204))
                self.assertEqual(calls[-1], call("POST", "/actions/workflows/deploy.yml/dispatches",
                                 repo=merges.REPO, json={"ref": "main", "inputs": {"skip_eligible": "true"}}))


if __name__ == "__main__":
    unittest.main()
