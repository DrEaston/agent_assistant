# True UI migration

Studio report #289 (Dec 19, 2026). This finishes the migration that PR #668 began: active full-page templates use
the shared Dieter components and CSS rather than merely extending the new shell around legacy markup. It also makes
the existing Assistant project views canonical for `/projects` and gives Academy the presentation already approved
for project #27.

This is maintenance of existing, weekly-used pages and shared UI, so it fits Dieter's mission. It adds no service,
provider, spend, or data model. Shared primitives stay in `core/ui`; app templates contain only their app-specific
composition. Another app can use the same page-header, card, row, chip, stack, and accent primitives directly.

## Boundaries and coordination

- Preserve every current URL, bookmark, form target, method, query parameter, authorization check, and response
  contract. Route handlers may render the modern Assistant templates directly or redirect only where redirecting
  cannot change a POST or deep link.
- Do not change project, Academy, Kitchen, Music, scheduler, login, or member data. This is presentation and route
  consolidation only.
- Do not touch `apps/kitchen/thanksgiving/`.
- Studio #204 owns Academy's learning behavior and records; this report only presents those records through the
  approved connected rail, four mastery segments, XP chip, and locked/active states.
- Studio #290 owns broader dock, dark-mode, ambient-accent, and Trainer polish. This report adds only the Academy
  emerald/teal and Social coral/amber token sets required by the migrated pages, using the shared token mechanism.
- Studio #291 owns new Kitchen editorial features. This report migrates the named legacy Kitchen pages without
  adding recipe-card or shopping interactions from that report.
- Remove legacy templates only after route and template-reference searches prove they are unreachable. Otherwise
  migrate them in place so uncommon links keep working.

## Migration method

Each wave starts with a route/template inventory and a focused rendering or source-rule test. Convert page chrome
to `ui.page_header`, group content with shared sections/cards, express repeated records as `list-row`, and use the
shared button, chip, stack, and row classes. Keep semantic lists where list order carries meaning; the rule is
against unstyled legacy markup, not against accessible HTML.

The project route change happens before deleting any old project markup. Tests cover GET routes and important POST
targets so consolidation cannot silently break existing forms. Template tests render representative empty, normal,
locked, and error states where applicable.

The design rule will inspect active full-page Jinja templates, require `ui.page_header` except for a small named
minimal/authentication allowlist, and reject known dead legacy classes as complete class tokens. The allowlist is
explicit in the test, with a reason for each entry; it must not become a wildcard escape hatch. Shared macros and
partials are excluded because their callers own the page header.

## Phases

1. **Plan and inventory** (`plan`): record scope, ownership boundaries, canonical routes, migration waves, test
   strategy, and acceptance checks. Inventory route references before implementation so no live page is orphaned.
2. **Canonical project routes** (`projects`): make `/projects`, `/projects/{id}`, and action detail use the existing
   Assistant project templates while preserving links, forms, permissions, and response behavior. Retire duplicate
   templates only when no route or include references them.
3. **Design-rule guardrail** (`guardrail`): strengthen `tests/test_design_rules.py` to reject the known dead classes
   and require a page header for active full-page templates, with narrow documented exceptions. This makes every
   later wave prove its migration is complete.
4. **Core and account pages** (`core-pages`): migrate the active root templates named in the report, including login,
   apps, dashboard, admin members, research results, and review pages. Remove a file only when inventory shows it is
   dead.
5. **Assistant and Music pages** (`assistant-music`): migrate scheduler and playlists using shared components while
   preserving their current controls and empty/error states.
6. **Kitchen legacy pages** (`kitchen`): migrate the five named Kitchen pages without touching Thanksgiving or
   taking on Studio #291's separate feature work.
7. **Academy skill tree** (`academy`): migrate all four Academy views and add the approved connected vertical rail,
   glowing active node, four-segment mastery display, XP chip, dimmed prerequisites, and shared Academy/Social accent
   tokens. Keep the rail an accessible ordered dependency list on narrow screens and respect reduced motion.
8. **Full verification and live check** (`verify`): run the full unit suite and CI, verify the listed routes after
   deploy in light and dark modes at phone width, check recent errors, and reopen this report if a preserved URL,
   form, permission boundary, or template state regresses.

## Acceptance checks

1. All URLs listed in the report render through genuine shared Dieter components, including representative empty and
   populated states; existing POSTs and bookmarks still work.
2. Project list, detail, and action routes have one canonical modern template path with no behavior or permission
   regression.
3. Academy shows a connected, accessible vertical dependency rail, active/locked states, exactly four mastery
   segments, and XP without changing mastery rules or stored data.
4. Academy and Social accents come from shared semantic tokens and work in light, dark, phone-width, and
   reduced-motion contexts.
5. Active full-page templates cannot reintroduce the named dead legacy classes and must use the shared page header
   unless they are an explicitly justified minimal page.
6. No Thanksgiving file changes, no personal content enters the repository, and the complete unit suite and CI pass.
