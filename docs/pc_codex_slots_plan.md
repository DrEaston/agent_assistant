# Two Codex builds at once on one PC

Studio report #175 (Dec 12, 2026), a follow-up to #151. Curtis asked (through ChatGPT) for more than one Codex build
to run at the same time on his laptop when independent eligible work is waiting. This is a Curtis-directed
intervention in Experiment 001. It changes shared build infrastructure (the `build-scheduler` area) and the PC
worker; it spends no money, changes no page and stops no running build.

## What happens now

- **One lane per machine.** The worker (`scripts/codex_build_worker.py`) checks in with `worker_id` set to the PC's
  host name. `codex_checkin()` in `core/chat/builds.py` returns nothing while that `worker_id` has a build starting
  or working ("one lane per machine"). #151 made this the rule on purpose: different machines may build at once,
  one machine never owns two builds.
- **One process per machine.** The worker holds a localhost port (47653) so a second copy stops at once, keeps one
  clone (`codex-clone`) and one "build active" marker, and runs builds one after another.
- **The picker fills one Codex build at a time.** `_codex_busy()` says Codex is busy when any Codex build is queued
  or active, so the idle picker never queues a second Codex build while one runs, whichever machine runs it.
- **What already isolates builds.** Each build has its own worktree (`codex-build-<n>`) and branch, its own
  heartbeat, the shared reservation lock (`_reserve_codex_build`), and the same gates as every lane: requirements,
  approvals, project/chat/repository/area conflicts and file claims (`_blocked`, `claim_blockers`). The `automerge`
  workflow only merges a pull request whose branch is current with `main`.

## Design

Treat a slot, not a machine, as the lane, and keep a bounded number of slots per machine.

1. **Slot identity.** A worker with slots checks in once per slot as `<host>/slot-<n>` (n from 1). The server stores
   the machine and slot as their own columns on `dieter_codex_workers` (additive, default: the whole `worker_id` is
   the machine and the slot is 1), so an existing single-slot worker keeps working unchanged. Leases, heartbeats and
   `claimed_by_worker` already key on `worker_id`, so each slot fences its own build: a slot whose build went stale
   (no heartbeat for `STALE_SECONDS`) loses it exactly as a machine does today, and a restarted slot takes only new
   work.
2. **Bounded capacity.** A machine may run at most `min(slots it reports, the Codex slots setting,
   CODEX_SLOTS_MAX = 2)` builds. The setting (`codex_slots_per_machine`) defaults to 1, so nothing changes until it
   is raised. A slot's check-in reserves a build only while its machine is under that limit, inside the same
   reservation lock, so two slots checking in at the same moment can't pass the limit or take the same build.
3. **Allowance gate.** A second slot only takes work while Codex isn't paused (`codex_paused_until`) and the latest
   Codex usage reading is current and shows room in the week (used share no higher than the share of the week
   gone, the same pace rule Claude uses). An unknown, stale or tight reading drops the machine to one slot. This
   reuses the readings the worker already sends (`collect_usage`); step 2 checks which fields they carry and adds
   no paid call.
4. **Picker counts free slots.** `_codex_busy()` becomes "queued plus active Codex builds already fill every free
   live slot". The picker then queues one eligible build per free slot, still skipping anything blocked (#151's
   head-of-line rule), and still leaving the Duet reservation on its own lane (#169).
5. **Conflicts stay hard gates.** Two slots never take builds on the same project, conversation, repository,
   Studio area or claimed files; approvals and execution requirements are rechecked at reservation time as now.
   Work that conflicts waits; the slot stays idle and says why.
6. **Idle reasons you can see.** `assistant_codex_status` gains a `slots` list per machine: which build each slot
   holds, or why it is idle (no eligible work, blocked by another build's files or area, allowance, the slots
   setting, or the worker reports one slot).
7. **The worker runs slots side by side.** `DIETER_CODEX_SLOTS` (1 or 2, default 1) makes one worker process run
   that many slot loops in threads. The single-instance port still guards the machine. Each slot has its own clone
   (`codex-clone-slot-<n>`, so two `git fetch` or `worktree add` calls never fight over one clone's lock), its own
   active-build marker and its own `worker_id` on every call it makes for its build. Usage readings stay once per
   machine.

## Steps

1. **Plan** (this document).
2. **Server slots.** Additive columns, slot-aware check-in and reservation, the capacity limit and allowance gate,
   free-slot counting in the picker, and idle reasons in `assistant_codex_status`. Regression tests (Studio #175):
   two slots claiming at once take two different builds; a third slot or a full machine takes nothing; the
   setting at 1 keeps today's one-build behaviour; a stale slot loses its lease and the other slot is unaffected;
   conflicting area/files/project and unapproved work are skipped while later eligible work starts; a tight or
   unknown allowance reading leaves the second slot idle with that reason; a Duet reservation doesn't use a slot.
   Built in Dieter build 463 (`tests/test_studio_175.py`). Concurrent check-ins are tested inside the reservation
   boundary, where every gate is rechecked under one lock.
3. **Worker slots.** `DIETER_CODEX_SLOTS`, slot threads, per-slot clone, marker and `worker_id`, and the installer
   passing the setting through. Tests with a fake runner: two slots never share a clone or worktree, each heartbeat
   carries its own slot id, and one slot's crash doesn't stop the other.
   Built in Dieter build 465 (`tests/test_codex_worker.py`, `CodexSlotWorkerTests`): the installer takes `-Slots 2`,
   and a one-slot worker checks in exactly as before.
4. **Install and show it working (on his PC).** Re-run `install_codex_worker.ps1` with two slots (the worker is a
   copied file, so a merge alone doesn't update it), raise the slots setting to 2, and watch two independent
   eligible builds run together, with the slot list showing both. This needs a session on his PC; the cloud lanes
   can't install it.
   Since Studio #200 the worker follows the slots setting itself: every check-in returns it, and between builds the
   worker saves it and restarts with that many slots. A worker installed before #192's self-update needs one
   reinstall to get this; after that, merges and slot changes reach the PC with no one there.

## Not in this

More than two slots, a slot count chosen from the PC's CPU or memory, running two builds in one repository or
area at once, changing Claude's or Duet's capacity, or any spending. Merge and deploy workflows don't change.
