# Agent-owned report follow-ups

Studio report #372 closes the gap between a build saying an agent has the next step and the existing scheduler
noticing it. The scheduler already chains a report after a merged pull request; this change reuses that path rather
than adding another picker.

## Decisions

- A build reports `next_owner: agent`, `curtis`, or `external`. The scheduler does not infer ownership from prose.
- `agent` may chain as soon as the reply and report status are saved. A pull request still has to merge first.
- Existing report gates remain authoritative: open questions, report dependencies, status, lane selection, file
  claims and runner capabilities.
- Eight automatic follow-ups per report in 24 hours is the hard loop cap. At the cap Dieter posts one deduplicated
  To do naming the report and the cap; a later manual action can resume it.

## Phases

1. `signal`: persist the explicit next owner from a build reply.
2. `schedule`: extend report chaining to agent-owned replies and retain all existing gates.
3. `guard`: cap consecutive automatic follow-ups and surface one To do at the cap.
4. `verify`: cover agent, Curtis, dependency, question, pull-request and cap behavior with unit tests.

