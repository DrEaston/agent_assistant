# Keep builds moving on a smaller plan (Studio #503)

Ship the plan first. Confirm the starting limits and activation date in Studio before
changing automatic routing. Use small pull requests in this order. Keep existing
account settings, spending limits, trial approvals and protected workflows intact.

## 1. Recover the interrupted build and share the queue (overflow)

Target deployment before January 9, 2027. In core/chat/builds.py, _codex_cannot_start
already recognizes a pause. share_backlog can give Claude Code unclaimed, unpinned
Studio reports. It misses the very build that hits the limit because the Codex
failure path pauses the lane and leaves that build failed.

* On a confirmed limit, pause the lane and requeue the same request, preserving its
  place, progress and pull request. Release the old claim and fence late replies.
  Recheck for existing work before restarting. Leave ordinary failures alone.
* Give Antigravity's pull worker and Claude Code's dispatcher the same eligible
  queue. Check the destination at claim time under the reservation lock, including
  capacity, pauses, approval, provider restrictions, pins and file collisions.
  Keep PC, local repository and GPU work on Codex. Keep private work on authorized lanes.
* Record the last transfer day on the build. Apply one move per local day across
  all paths, including today's unconditional returns to Codex. After a second limit
  wait in place. With no destination, retain queue order and let the next regular
  sweep retry silently. Never clear a pause to make room.
* Test a limit mid-build, two competing claimants, stale completion, restricted
  jobs, all lanes paused, automatic restart and a second limit across midnight.

## 2. Count daily starts and enforce the caps (caps)

Add editable daily counts and early activation to the existing Studio build controls.
Proposed automatic start is January 9, 2027 at local midnight. Start with Codex 20,
Antigravity 5, Claude Code 3 and DeepSeek 0. Leave the separate DeepSeek trial alone.
A positive count alone cannot authorize trial graduation or extra spending.

Use one daily count per user and lane from actual start attempts. Preserve the
original queue time separately because dispatch rewrites created_at. Reserve the
last slot atomically with the claim, count retries once per attempt on the actual
lane and release unused reservations on dispatch failure. Start now bypasses
the daily budget only and is counted separately. Feed cap exhaustion into the
same handoff as a pause. No forecasts, usage snapshots or credit polling.

Test activation boundaries, early enablement, edits, zero, concurrent last-slot
claims, manual starts, capped destinations, overflow and next-day recovery.
Turning caps off restores existing capacity checks without disturbing active work.

## 3. Protect useful work and independent review (priority)

With caps active, take breakages in active use first, direct requests second and
other work last. Preserve rank and arrival order within each group. Limit automatic
Studio and build-system work together to floor(Codex cap / 4) starts per day
(five at 20). Only a recorded outage bypasses that share. Test ties and exceptions.

Keep ordinary green-CI merges. Whenever review is required, use the actual builder's
company after handoff and exclude it from review. Wait for an independent reviewer
if none is available. Test a transferred build, unavailable reviewer and changed head.
Preserve all human and risk gates throughout.

## 4. Combine small fixes safely (batch)

Group only compatible open fixes in one area with overlapping files, the same
permissions and a shared test path. Exclude pinned conflicts, pending decisions,
active claims and unrelated changes. Claim the union once. Link one pull request
to each report and verify each acceptance check separately. Test partial completion
and return unfinished fixes to the queue without closing them.

## 5. Report the first week (week)

After seven full active days, post one deduplicated note to #503. Show daily starts
and distinct merges by actual lane, builds without a merge (separate reviews,
answers and pending changes), and median and longest wait from original enqueue
to first start. Include still-queued ages. Test retries, shared pull requests,
empty days and repeated sweeps. Verify deployment and recent errors before closing.
