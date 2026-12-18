import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location(
    "refresh_prs", pathlib.Path(__file__).parent.parent / ".github" / "scripts" / "refresh_prs.py")
refresh_prs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh_prs)


def pull(number, state, labels=(), fork=False):
    return {"number": number, "mergeStateStatus": state, "isCrossRepository": fork,
            "headRefName": f"chat-{number}-work", "headRefOid": "old-head",
            "labels": [{"name": name} for name in labels]}


class Recorder:
    def __init__(self, fail_update=False, heads=("refreshed-head",)):
        self.calls = []
        self.fail_update = fail_update
        self.heads = iter(heads)

    def __call__(self, *args):
        self.calls.append(args)
        if args[:2] == ("pr", "view"):
            return 0, next(self.heads) + "\n"
        return (1 if self.fail_update and args[0] == "api" else 0), ""


class RefreshTests(unittest.TestCase):
    def test_clean_behind_branch_is_updated_once(self):
        run = Recorder()
        self.assertEqual(refresh_prs.refresh([pull(5, "BEHIND")], run, can_run_ci=True), {"5": "update"})
        self.assertEqual(len(run.calls), 4)
        self.assertIn("pulls/5/update-branch", run.calls[0][-1])
        self.assertEqual(run.calls[1], ("pr", "view", "5", "--json", "headRefOid", "--jq", ".headRefOid"))
        self.assertEqual(run.calls[2], ("workflow", "run", "risk-label.yml", "--ref", "main",
                                        "-f", "pr=5", "-f", "head_sha=refreshed-head"))
        self.assertEqual(run.calls[3], ("workflow", "run", "ci.yml", "--ref", "chat-5-work"))

    def test_update_waits_until_pr_view_exposes_the_new_exact_head(self):
        run = Recorder(heads=("old-head", "old-head", "new-head"))
        pauses = []
        self.assertEqual(refresh_prs.refresh([pull(5, "BEHIND")], run, can_run_ci=True,
                                             pause=pauses.append), {"5": "update"})
        views = [call for call in run.calls if call[:2] == ("pr", "view")]
        self.assertEqual(len(views), 3)
        self.assertEqual(pauses, [1, 1])
        self.assertIn("head_sha=new-head", run.calls[-2])

    def test_clean_state_but_missing_main_is_updated(self):
        run = Recorder()
        stale = dict(pull(562, "CLEAN"), behindBy=1)
        self.assertEqual(refresh_prs.refresh([stale], run, can_run_ci=True), {"562": "update"})
        self.assertIn("pulls/562/update-branch", run.calls[0][-1])

    def test_behind_by_reads_the_compare_api(self):
        calls = []

        def run(*args):
            calls.append(args)
            return 0, "3\n"
        p = dict(pull(9, "CLEAN"), headRefOid="abc", baseRefName="main")
        self.assertEqual(refresh_prs.behind_by(p, run), 3)
        self.assertIn("compare/main...abc", calls[0][1])
        self.assertEqual(refresh_prs.behind_by(dict(p, isCrossRepository=True), run), 0)
        self.assertEqual(refresh_prs.behind_by(p, lambda *a: (1, "")), 0)

    def test_held_and_draft_pulls_are_refreshed_too(self):
        run = Recorder()
        refresh_prs.refresh([pull(5, "BEHIND", labels=["hold"])], run, can_run_ci=True)
        self.assertEqual(run.calls[0][0], "api")

    def test_without_a_ci_token_a_behind_branch_is_only_flagged(self):
        run = Recorder()
        self.assertEqual(refresh_prs.refresh([pull(5, "BEHIND")], run), {"5": "flag-behind"})
        self.assertFalse(any(call[0] == "api" for call in run.calls))
        self.assertIn("--add-label", run.calls[0])

    def test_conflict_is_flagged_once_not_every_pass(self):
        run = Recorder()
        refresh_prs.refresh([pull(5, "DIRTY")], run, can_run_ci=True)
        self.assertEqual([c[1] for c in run.calls], ["edit", "comment"])
        again = Recorder()
        refresh_prs.refresh([pull(5, "DIRTY", labels=["needs-refresh"])], again, can_run_ci=True)
        self.assertEqual(again.calls, [])

    def test_failed_update_is_treated_as_conflict(self):
        run = Recorder(fail_update=True)
        self.assertEqual(refresh_prs.refresh([pull(5, "BEHIND")], run, can_run_ci=True), {"5": "flag-conflict"})

    def test_current_branch_loses_stale_label_and_forks_are_untouched(self):
        run = Recorder()
        done = refresh_prs.refresh([pull(5, "CLEAN", labels=["needs-refresh"]), pull(6, "BEHIND", fork=True),
                                    pull(7, "UNKNOWN")], run, can_run_ci=True)
        self.assertEqual(done, {"5": "clear"})
        self.assertIn("--remove-label", run.calls[0])


if __name__ == "__main__":
    unittest.main()
