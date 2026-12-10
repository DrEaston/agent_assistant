# Work-conserving multilane scheduling

Studio report #151 (Dec 10, 2026). This is shared Assistant build infrastructure. It reconciles #69 concurrency,
#111 file claims, #119 runner eligibility, #139 intake gates, #140 action eligibility, and #149 worker ownership.

## Outcome

- Studio Now has one preference for every build: **Codex first for everything** or **Claude first**.
- Every dispatch path applies the same eligibility, prerequisite, file-claim, allowance, and lane gates. Preference
  chooses among eligible lanes; it never becomes a dependency or bypasses a hard gate.
- With Codex first, a live capable Codex worker owns eligible Start now, answer, chat, chained, and background work.
  Claude is the fallback when no capable Codex worker is alive. Claude-only work can run beside Codex work.
- Each Codex machine is one lane. Different machines may take independent builds concurrently; one machine never
  owns two builds. Claude keeps its existing concurrency maximum.
- Queue scans skip blocked or ineligible entries and continue to eligible work. Reasons distinguish hard gates,
  unavailable lanes, and temporary claim conflicts; priority never creates a false dependency.

## Phases

1. **Unify runner preference.** Replace the background-only choice with one compatibility-reading setting used by
   Start now, answers, chaining, Always on, draining, and worker check-in.
2. **Fill safe lanes.** Treat live Codex machines as separately owned lanes and scan past work a lane cannot run.
3. **Prove scheduling behavior.** Synthetic tests cover mixed-lane concurrency, claim serialization, prerequisites,
   priority, head-of-line skipping, ownership, and unavailable-lane reasons.

## Reuse and limits

Any work source queues a normal build with requirements and claims; the shared scheduler chooses its lane. This
does not raise concurrency or daily limits, spend money, change account settings, interrupt active work, infer file
claims, or modify merge and deployment safety workflows.
