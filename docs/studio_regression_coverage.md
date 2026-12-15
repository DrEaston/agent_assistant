# Studio regression coverage

Every audited Studio report has its own small file, `tests/studio_reports/NNN.json` (the report number,
zero-padded to three digits), holding its disposition:

- `"kind": "test"` with `"tests"`: the report-numbered `test_studio_NNN_...` tests that protect it.
- `"kind": "not_testable"` with `"reason"` and `"replacement_check"`: why it can't be automated and what to check instead.
- `"kind": "not_behavior"` with `"reason"`: nothing to protect (a plan, a question, a duplicate).

A report with a file counts as audited and complete, so there is no shared list to edit, and builds in different
areas never touch the same file (Studio #194). Studio won't mark a report done until its file is deployed.

The full table isn't committed. Print it from the files:

```
python scripts/studio_regression_coverage.py
python scripts/studio_regression_coverage.py --completed
```

`tests/test_studio_regression_coverage.py` checks every file and that no report migrated from the old shared
lists (`tests/studio_regressions.json` and `tests/studio_completed_reports.json`, 184 reports, Dec 13, 2026) has lost its file.
