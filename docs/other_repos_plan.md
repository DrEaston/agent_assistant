# Builds and answers in his other repositories (Studio #71)

Curtis (Dec 5, 2026): "I want Dieter to be able to build in those repos, or at least interact with Claude to work on
that. It should be able to answer the recording question from metadata." His research code lives in private GitHub
repos named in each project's `lives_in` (`github:owner/repo`, Studio #70). Today Dieter can't see them and Always
on skips them (`docs/claude_runs.md`, "Projects that live outside Dieter").

## Intake

**Part of what's there**: Assistant (projects, `lives_in` in `apps/assistant/repos.py`) plus the Chat builds
(`core/chat/builds.py`, `.github/workflows/claude-chat.yml`). No new app. The reading part is a small module in
`apps/assistant/` (not `core/`: only Assistant projects use it).

## What he'll see

- Ask Dieter: "which calcium recordings have the least drift and most active cells?" Dieter reads
  `metadata/results.csv` from the project's repo and answers with the numbers, naming the file.
- On a project that lives in one of those repos, **Start now** or answering a question starts a build that runs
  *inside that repository's* GitHub Actions. It opens a pull request there and puts a note on the project, like
  Dieter builds do. The pull request link goes to the private repo (only he can open it).
- Always on picks those projects again once this works (never two builds on one repo at once).
- Nothing from those repos shows in `agent_assistant` or its Actions logs.

## Steps (each one pull request, in this order)

1. **Read access.** `apps/assistant/repo_files.py`: `list_folder(project_or_repo, path)` and `read_file(repo, path)`
   through the GitHub contents API with `DIETER_GITHUB_TOKEN`. Refuses any repo that isn't in some project's
   `lives_in`; text files only, up to about 200 KB; refuses `data/`, `runs/` and weight/binary extensions; never logs
   file contents or paths of private repos (only "read N bytes"). Connector tools `repo_files` and `repo_read` (Claude
   and ChatGPT), and `for_run` gives a build the project's repo and a short file listing. Tests: a repo not in any
   `lives_in` is refused; oversized and binary files are refused; nothing is logged.
2. **Build template.** `templates/claude-build.yml` (same shape as `claude-chat.yml`: input is only the build
   number; reads the build from Dieter with `DIETER_BUILD_TOKEN`; Claude Code; writes `.dieter-reply.json`; sends the
   reply back; transcript not printed) and `scripts/install_claude_build.py`, which Claude runs from his PC: it
   copies the workflow into a target repo and sets that repo's secrets (`CLAUDE_CODE_OAUTH_TOKEN`,
   `DIETER_BUILD_TOKEN`, `DIETER_URL`) with `gh`. The prompt differs from the Dieter one: run the repo's own checks if
   it has any (e.g. pytest); never commit raw data (`data/`, `runs/`, weights); never print file contents into logs;
   leave the pull request open for him unless the repo has tests and they pass (automerge stays Dieter-only for now).
3. **Dispatch to the right repo.** `_dispatch` in `core/chat/builds.py` uses the build's project: if its `lives_in`
   is `github:owner/repo` and the repo has the workflow, dispatch `claude-build.yml` there; otherwise
   `claude-chat.yml` here. Pull request state (`_pr_state`) and the "one build per area" rule use that repo.
   Tests: dispatch goes to the right repo; a project with no installed workflow says so on the project instead of
   failing silently.
4. **Rules and Always on.** `docs/claude_runs.md`: "Work in any repository but this one" becomes "Work only in
   repositories listed in a project's `lives_in`; never his other repos." The `claude-chat.yml` prompt gets the same
   wording. Always on stops skipping `github:` projects whose workflow is installed.

## Decisions for Curtis

1. **The token.** `DIETER_GITHUB_TOKEN` needs those three repos added (Contents read/write, Pull requests
   read/write, Actions read/write, Metadata read). It's his setting to change, not Claude's. Also that token would
   then be able to write to the private repos; Dieter only uses it for the steps above.
2. **Pull requests in those repos.** Recommended: leave them open for him (no automerge) unless the repo has tests
   that pass. Alternative: never merge them at all.
3. **Order.** Recommended: step 1 first (the recording question gets answered from the metadata right away), then
   2 to 4.

## Not in this plan

Other repos of his; reading `data/` or `runs/`; secrets set from Dieter (the install script runs from his PC).
