# Keeping private results out of this repository (Studio #150)

This repository is public. Anything pushed is public at once, on any branch, before any test has run, and it stays
readable in old commits after it's deleted. So private research results and data files have to be stopped **before
the commit**, not in review.

## What checks it

`scripts/check_public_files.py`, in two places:

1. **Before a commit** (the one that protects): `python scripts/check_public_files.py --install`, once per clone. It
   adds the check to that clone's `pre-commit` hook and keeps whatever the hook already does. Worktrees share it.
2. **In the tests** (the backstop): `tests/test_public_repo.py` checks every tracked file, so `ci` fails, and nothing
   merges or deploys, if one gets through. By then it's already on a public branch: see "If something got out".

It prints file names and reasons, never contents.

## What it stops

- Data files by type (databases, tables, recordings, activity files, notebooks, model weights, archives), also when
  renamed, for the kinds with a recognisable first few bytes.
- Anything but code in a folder called `data`, `runs`, `results`, `outputs`, `inventory` or `<name>_results`.
- Anything carrying the mark that generators of private results write into their files. A new generator should do the
  same: see `MARKER` in `apps/trainer/capstone_report.py`.
- JSON with research results or activity streams in it, and SVG charts outside an app's `static/` folder.
- Documents that call themselves internal drafts, or that state a measured result ("recall was ...").

**What it can't do**: read pictures, or recognise every way of writing a result in a sentence. A screenshot, or a
finding described in words, still needs the person or agent committing it to think.

## Where results go instead

`data/` in your clone (ignored by git), or a note on the project in Dieter. `scripts/capstone_report.py` writes to
`data/capstone_results` unless told otherwise.

## If it stops something that's fine to publish

Check the contents, then add the path to `REVIEWED` in the script with the reason, in the same pull request. The mark
on a generated result can't be excused that way.

## If something got out

1. Don't name the file, commit or contents in anything public: no pull request text, commit message or comment.
2. Put what, where (commits, branches, pull request refs) and since when on the Studio report. That's private.
3. Deleting the file in a new commit stops it spreading to new branches, but doesn't take it back.
4. Taking it back means one of: making the repository private, rewriting history and asking GitHub support to clear
   its cached copies and pull request refs, or leaving it. Each is Curtis's decision: ask with `studio_ask`, never do
   it on your own.
