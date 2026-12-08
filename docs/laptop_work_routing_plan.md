# Route laptop work to Codex (Studio #108)

Part of what's there: Always on, Studio questions, project `lives_in`, and the Codex worker. This is shared
Assistant/build infrastructure, not a new app. It extends the worker that already handles Dieter and approved
GitHub repositories; it does not create another queue or another status for Curtis to manage.

## Outcome

- Work that needs a laptop checkout or a connector-capable Dieter session stays **In progress** and is offered to
  the appropriate worker. It no longer becomes a Curtis task merely because it needs his PC.
- Work is assigned to Curtis only when it needs his judgment or an action only he can take. The task names one
  action and opens the phone page where he can complete it.
- Existing safeguards remain: only repositories named by a project's `lives_in` may be used, Dieter's PC allowlist
  is narrower still, raw/private data never enters build logs or this repository, no paid services are used, and
  agents never push directly to a default branch.

## Status model

`needs_session` currently means both "an agent needs capabilities found on the PC" and "Curtis needs to do
something." Split those meanings without adding a new public status:

1. **Agent work:** keep the report In progress, with a machine-readable execution requirement such as `pc_repo`,
   `dieter_connector`, or both. Always on can pick it when a matching worker checks in.
2. **Curtis work:** create a normal Studio question or project question. Its short action label and destination URL
   are stored with the question, so Now and For you open the exact phone workflow rather than showing a file path or
   a generic laptop instruction.
3. Keep reading old `needs_session` values during rollout. A one-time reconciliation converts eligible old items to
   agent work; any item that truly needs Curtis becomes a concrete question. Do not silently guess when the history
   is ambiguous.

## Worker capabilities and safety

The Codex check-in reports capabilities, initially:

- `dieter_repo`: the existing Dieter checkout;
- `local_repos`: stable repository slugs configured on the PC;
- `dieter_connector`: a device credential that can call the restricted Dieter tools needed by a build.

Dieter returns work only when the requirement is a subset of those capabilities. The server remains authoritative:
the worker cannot request an arbitrary path, and the build response contains a configured repository slug, never a
filesystem path. The PC installation maps the three approved slugs to local checkouts. It refuses every other
`local:` repository, organization-owned work repositories, a missing/dirty checkout when isolation cannot be made,
and any project whose current `lives_in` no longer matches.

For local repositories, the worker creates an isolated worktree from the repository's default branch. The agent may
commit, push a feature branch, and open a pull request when that repository has a GitHub remote; it never pushes the
default branch. If no safe remote exists, it records the commit and an exact next step in Dieter without exporting
repository content. Logs continue to contain build identifiers and outcomes only.

The connector credential is a narrowly scoped device token stored with the existing Windows worker credential, not
in GitHub, the repository, the build payload, or logs. Connector calls are constrained to the build's user and the
report/project being worked. No account, secret, spending, deletion, or cloud-setting action is added.

## Phone decisions

Extend Studio/project questions with optional structured review data and a destination route. The first reusable
review page shows a list of proposed choices, one compact item at a time, with **Keep** and **Change** actions and a
progress count. It stores decisions in Dieter; it does not expose a private repository file or copy that file into
this public repository. Now and For you show the supplied action label (for example, "Check test answers") and link
straight to that page.

This is a shared review primitive so later apps can supply review items without building another task page. A
connector tool creates or updates the review set and reads the completed decisions; the agent working in the local
repository applies the result there.

## Delivery steps

Each step is one pull request. Because steps 1-3 change the build system, every one is labelled `hold` and waits for
Curtis to merge.

1. **Represent executable requirements.** Add additive fields/tables for execution requirements, question action
   labels/destinations, and structured review sets. Stop producing new generic `needs_session` results in build
   replies: agent-only work stays In progress; Curtis work must include a question. Add compatibility tests for old
   rows and picker tests proving PC work never appears in For you.
2. **Match work to worker capabilities.** Extend the Codex check-in and picker to match requirements, `lives_in`,
   worker freshness, and the explicit local-repository allowlist. Add tests for allowed, unknown, changed, and
   organization-owned repositories, plus connector-required work with and without the capability.
3. **Run approved local work safely.** Extend the installer and worker to configure the three approved local
   checkouts, create isolated worktrees, use feature branches, and acquire the scoped Dieter device credential.
   Tests fake git, GitHub, and Dieter and assert that paths/data never reach logs or payloads and default branches
   are never pushed.
4. **Add the reusable phone review page.** Build the shared review route and connector methods, then connect question
   action labels and destination URLs to Now and For you. This is the only user-interface change described here:
   a compact Keep/Change review flow with progress and a completion state. Test authorization, mobile-sized output,
   resumability, edits, and connector round trips.
5. **Reconcile and verify the current queue.** Convert the known eligible items, run one local-repository build and
   one connector-required build end to end, and create the concrete review question for the item that needs Curtis's
   judgment. Verify that agent work remains off his list, the phone link opens the right review, resulting decisions
   return to the originating work, and recent errors stay empty.

## Reuse

Another app supplies an execution requirement when creating work, or creates a structured review set and attaches
its action label/link to a normal question; the shared picker, worker, and phone review flow handle the rest.

## Not in this work

- General remote control of the PC, arbitrary filesystem access, or scanning for repositories.
- Automatic access to repositories that are not both named by `lives_in` and configured in the PC allowlist.
- Paid compute, automatic model downloads outside the separately approved experiment, or changes to account limits.
- Moving private source data into Dieter unless a specific review set needs the minimum proposed choices Curtis will
  see; those review records remain private Dieter data.
