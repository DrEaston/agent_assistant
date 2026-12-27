# Project discovery plan

Studio #385. This plan keeps the existing Assistant project records and Ask Deeter conversation. It does not add a
second project database, search service, agent, scheduled job, or model call.

## What exists now

- Project URLs and stored IDs are already stable (`/projects/<id>`), but the project list and detail page do not
  present them as P-numbers.
- The Assistant connector already enforces the signed-in user's project visibility and exposes active projects,
  project detail, notes, actions, goals, and blockers to Ask Deeter. It returns direct project URLs. This is the
  retrieval path to improve rather than replace.
- The current project list is one compact active-project list with each project's description, open-action count,
  and next action. Non-active projects are intentionally omitted from that list.
- Projects already have a coarse `project_type` value (`general`, `research`, or `technical`). Treating those values
  as the requested human-facing categories would be misleading: they do not cover Business/Career or Personal.

Before implementation, inspect live P30 and the P24/P26/P31 examples through Dieter's connector, including their
statuses, types, notes, and actions. Record only structural findings in the Studio report; personal project content
must not enter this public repository.

## Product choices

The recommended first version is a grouped overview with four editable categories: Research, Development,
Business/Career, and Personal, plus Other for every uncategorized project. Store the chosen category on the existing
project row. Never infer and save a category silently: existing projects begin in Other until Curtis changes them.
The overview also keeps a one-tap “All” view, so grouping never hides a project.

This choice needs Curtis's approval because it changes the project page layout and saves a new classification. The
alternative is to ship P-numbers and search first and leave the current single list unchanged.

## Phases

### 1. Stable P-numbers and exact lookup (`identifiers`)

- Add one shared formatter/parser so project ID 31 is displayed as `P31` and exact inputs such as `P31`, `p31`, and
  `31` resolve consistently without changing the stored ID.
- Show the P-number on the project list, detail page, Assistant connector results, and Ask Deeter-linked answers.
- Keep Studio report numbers visually and verbally distinct as “Studio #385”.
- Add tests for formatting, exact lookup, ownership isolation, and non-existent IDs.

### 2. Project retrieval through Ask Deeter (`retrieval`)

- Extend the existing read-only Assistant project tools with a bounded search over the signed-in user's existing
  project names, descriptions, statuses, notes, and actions. Reuse the connector's ownership checks and URL builder.
- Rank exact P-number and exact name matches first, then plain-language text matches. Return concise evidence: actual
  status, next open action when present, a direct project link, and which stored fields matched.
- Include non-active projects only when the request is an exact P-number/name or explicitly asks for archived/done
  work. Label their status rather than presenting them as active.
- Update Ask Deeter's tool guidance so it reads the selected project before answering, distinguishes recorded
  decisions from suggestions, cites the matching project/notes/actions in plain language, and says when context is
  missing. This uses the existing conversation model call and adds no scheduled or extra inference call.
- Add tests for the example query shapes, source labels, links, missing context, permissions, and archived behavior.

### 3. Compact organization and filtering (`overview`)

- After Curtis chooses the layout, add an optional category column to the existing projects table with an additive
  default, plus a small edit control on project detail.
- Build the chosen grouped overview from existing active projects. Always include Other, preserve the compact All
  view, and provide local text filtering by P-number, name, description, and next action.
- Use existing design-system components, keep the mobile page dense and readable, and avoid decorative diagrams,
  auto-tagging, related-project generation, merges, moves, archives, or deletions.
- Add route/store/template tests and the design-rules suite.

### 4. Live verification (`verification`)

- Deploy and verify signed-in behavior on mobile-sized pages with P31, P24, P26, and P30: list, detail, exact lookup,
  plain-language search, a research-status question, a missing-context answer, and category correction.
- Verify another user cannot retrieve those projects and that archived projects are absent from ordinary discovery
  but available and clearly labelled through exact or explicit archived search.
- Check recent errors and report what could not be exercised. Reopen the report if any existing project disappears,
  Ask Deeter invents provenance, or a project crosses an ownership boundary.

## Boundaries

Another app can reuse the P-number helper and bounded project-search result shape without importing Assistant pages.
This plan deliberately defers related-project graphs, embeddings, auto-classification, background indexing, and any
new AI provider usage.
