# Codex builds in his other repositories too (Studio #76)

Part of what's there: the Codex lane (`docs/codex_fallback_plan.md`) and builds in other repos
(`docs/other_repos_plan.md`). No new app.

## What he'll see

With Claude paused and the Codex worker running, answering a question on (or tapping Start now on) a project that
lives in one of his repos (`lives_in`, e.g. the calcium viewer) gets a reply from Codex, a pull request in that repo
if it changes something, and a note on the project. Pull requests there stay open for him. Nothing from those repos
reaches this public repository or the worker's log (the log has build numbers and outcomes only, never a repo name).

## What changed

1. `docs/build_prompt_repo.md`: the prompt for a build in another repo, without naming a model. The same text is in
   `scripts/claude-build.yml`; `tests/test_build_prompt.py` keeps them equal.
2. `core/chat/builds.py`: the picker no longer skips projects with a repo while Claude is paused; the check-in
   (`POST /chat/api/codex/checkin`) now also says which repo the build runs in (`repo`, empty for Dieter's own).
3. `scripts/codex_build_worker.py`: one clone per repo under the worker's folder (`codex-repos/`), a worktree from
   that repo's default branch, Dieter's `dieter_chat.py` and the repo prompt read from Dieter's clone (the other repo
   needs no workflow installed for Codex), the PC's own `gh` sign-in for git and GitHub.

## What only he can do (on the PC)

1. Reinstall the worker so the task runs the new script: `powershell -ExecutionPolicy Bypass -File
   scripts\install_codex_worker.ps1` from an up-to-date checkout of this repo.
2. Check `gh` on that PC can reach the private repos: `gh repo view DrEaston/calcium-explorer` (and the other two).
3. Then try it: with Claude paused, answer a question on the calcium project and watch For you / Now.
