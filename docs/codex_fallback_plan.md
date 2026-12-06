# Codex carries on Dieter's builds when the Claude plan is out

Curtis (Dec 5, 2026): "dieter is supposed to contain all he needs to continue his work regardless of model." Today
every build Dieter starts (Chat, Start now, Always on) runs Claude Code in the `claude-chat` GitHub workflow. When the
Claude plan's usage limit is reached, `core/chat/builds.py` pauses everything until the reset. He also has a ChatGPT
subscription, which Codex can use. `AGENTS.md` (PR #174) already lets Codex work the queue by hand; this plan makes it
automatic.

## Intake

**Part of what's there**: the Chat builds (`core/chat/builds.py`, `core/chat/routes.py`,
`.github/workflows/claude-chat.yml`, `.github/scripts/dieter_chat.py`). No new app.

## What he'll see

- When Claude hits its limit, Now says "Claude paused until ~14:00 - Codex is building" instead of only "Paused".
  Builds keep going, one at a time, on Codex.
- A build's conversation says which model did it ("Built by Codex"). Pull requests, tests, merging and deploys are
  the same as now.
- If Codex's own limit is reached too, or the PC running it is off, builds wait as they do today, and Now says why.
- When Claude's plan resets, builds go back to Claude.

## Where Codex runs (decision 1)

The ChatGPT sign-in lives in `~/.codex/auth.json`, and its tokens refresh as they're used. That decides the options:

| | **A. A small worker on his PC** (recommended) | B. GitHub's runners, sign-in stored as a secret | C. His PC as a GitHub runner |
|---|---|---|---|
| How | A script on the PC asks Dieter for builds waiting on Codex and runs `codex exec` in its own clone | The workflow restores `auth.json` from a secret, runs Codex, then writes the refreshed file back to the secret | GitHub sends the job to a runner installed on the PC |
| Needs the PC on | Yes | No | Yes |
| Risk | Low: the PC only pulls work from Dieter; nothing on GitHub can make it run code | The stored sign-in breaks if a save-back fails or two runs refresh at once (OpenAI calls this "advanced"); needs a token that can write secrets | GitHub warns against self-hosted runners on public repos: a stranger's pull request could run code on the PC |
| Work | Medium | Medium | Low at first, more to lock down |

Recommended: **A**. It's how OpenAI suggests using a ChatGPT sign-in for unattended work (a machine that keeps its
own `CODEX_HOME`), and it never exposes the PC to the public repository.

## Other decisions

2. **When Codex builds**: only while Claude is paused (recommended), or always share the work between the two.
3. **Codex's limit reached too**: pause like Claude does, until its reset (recommended).
4. **PC off while Claude is paused**: builds wait (recommended), or he gets a nudge on Now after an hour.

## Steps (each one pull request, in this order)

1. **One build prompt for any model.** Move the prompt out of `claude-chat.yml` into `docs/build_prompt.md`. The
   workflow tells Claude to follow it; Codex gets the same file. It says "you", not "Claude Code". No behaviour change.
   Test: the workflow's prompt names the file, and the file has the reply format `dieter_chat.py` reads.
2. **A Codex lane in Dieter.** `core/chat/builds.py`: a `model` column on builds (default `claude`, additive). While
   `paused_until` is in the future and a Codex worker checked in during the last 5 minutes, `drain` marks the next
   ready build `codex` and leaves it queued instead of dispatching the workflow. New routes, all checked with
   `DIETER_BUILD_TOKEN`: `POST /chat/api/codex/checkin` (worker alive, returns the next build number or nothing) and
   the same `GET`/`POST /chat/api/builds/{id}` the workflow uses. Codex's own limit pauses only the Codex lane
   (`codex_paused_until`). Now shows the lines above. Tests: a paused Claude plus a live worker hands builds to
   Codex, one at a time; no worker means they wait; Codex's limit pauses only its lane; Claude's reset sends new
   builds back to Claude.
3. **The worker.** `scripts/codex_build_worker.py` (standard library only), run from a scheduled task at sign-in:
   every minute, check in; with a build, make a fresh worktree from `origin/main` in its own clone (never his working
   folder), run `dieter_chat.py fetch`, then `codex exec` with `docs/build_prompt.md` and no approval prompts inside
   that worktree, then `dieter_chat.py reply` (with Codex's output, so the limit check works for Codex's wording too).
   Removes the worktree afterwards. Never prints the conversation or Codex's transcript. Logs to
   `%LOCALAPPDATA%\Dieter\codex-worker.log` (build numbers and outcomes only). `scripts/install_codex_worker.ps1` sets
   up the scheduled task and asks for `DIETER_BUILD_TOKEN` once (kept in the Windows credential store).
   Tests: the worker's command lines and clean-up with Codex and Dieter faked.
4. **Turn it on and try it.** Install the worker on the PC from a local session, set the Claude lane paused for one
   test build, and check that it opens a pull request that merges and deploys. Then check Now, and resume Claude.

Steps 1, 2 and 3 are built (#181, #182, #183, and the worker pull request); step 4 needs a session on his PC. Steps 2 and 3 change `core/chat/builds.py`, as Studio #71 step 3 (dispatch to other repos) does: this goes after it.

## Never

- Codex gets the same rules as Claude (`CLAUDE.md`, `docs/build_prompt.md`): public repo, nothing personal in code or
  pull requests, no spending, no secrets or cloud settings, never push to `main`.
- The ChatGPT sign-in never leaves the PC and never goes into the repository, a log or a GitHub secret (unless he
  picks option B).
- No paid OpenAI API key: Codex uses his ChatGPT subscription only.
