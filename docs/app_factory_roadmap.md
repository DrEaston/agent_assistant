# Opportunistic app-factory roadmap (Studio #241)

December 2026. This is a long-term design direction, not a standalone build program. Dieter should get easier to
extend as real, weekly-used apps are built. There is no bookmark-manager pilot, synthetic app, benchmark campaign,
public release, production-data experiment, permission expansion, or new spending in this roadmap.

## Fit and intake

The factory is a set of reusable contracts inside Dieter, not a product that invents apps from arbitrary briefs.
Every proposed app still passes `docs/mission.md` and `CLAUDE.md`: extend an existing app when the job already fits;
create `apps/<name>/` only for a distinct weekly use; put genuinely cross-app information in `core/`. Integrated
modules use Dieter's shell, identity, storage and deployment. A standalone service must state why those boundaries
are unsuitable and must keep an explicit API, identity, data, deployment and rollback boundary.

Automation is earned opportunistically. When a real app repeats a step, first record the repeated inputs, output and
manual decisions. Generalize only after a second real use proves the contract. Prefer deterministic templates,
validators and checklists; leave naming, appearance, saved data, permissions and destructive actions for explicit
human decisions. A generator must never silently register, deploy or grant itself capabilities.

## What already exists

| Factory concern | Repository evidence | Direction or verified gap |
| --- | --- | --- |
| App boundary and shell | `docs/app_boundaries.md`, `docs/new_app_page_process.md`, `apps/<app>/manifest.py`, `apps/registry.py`, `core/shell/layout.html` | Reuse now. A future scaffold may emit an app folder and manifest, but registry edits remain explicit and reviewed. |
| Shared UI | `core/ui/components.html`, `core/ui/static/dieter.css`, `tests/test_design_rules.py` | Reuse now. Add missing shared components only when a real app needs them; do not generate app-local CSS. |
| Identity and isolation | `database.set_current_user_id`, `docs/multi_user_readiness_plan.md`, connector authorization in `core/connector/authorization.py` | Reuse the current user context, owner columns and explicit grant tables. New stores need fail-closed read and mutation tests. No new auth system or public signup. |
| Data lifecycle | App-local `store.py` modules, additive schema rules in `CLAUDE.md`, `db._commit()` backup trigger | Reuse now. A future store template can encode first-use schema creation and additive changes, but cannot infer data ownership, retention or sharing. |
| MCP surface and permissions | App connector modules, `core/connector/tools.py`, `core/connector/authorization.py` | Reuse registration and authorization patterns. Tool schemas, read/write scope and owner checks stay app-specific and reviewed. |
| Work orchestration | Studio areas in `apps/pipeline.py`, file claims in `docs/build_collision_plan.md`, build lanes and coordination in `docs/agent_coordination_plan.md` | Reuse now. Parallelize only disjoint claimed files; one report/PR owns each coherent change. This roadmap adds no queue. |
| Testing and safety | `tests/test_design_rules.py`, per-report regression dispositions, `docs/regression_testing_plan.md`, `docs/defensive_security_baseline_plan.md` | Keep normal unit, regression, privacy and security gates. Generated code is held to the same tests as handwritten code. |
| Preview, release and rollback | `.github/workflows/preview.yml`, `deploy.yml`, `undo.yml`, `core/preview_links.py`, `core/launch_checklist.py` | Reuse the private PR preview and existing merge/deploy/undo path. A scaffold does not deploy itself. |
| Mobile packaging | Responsive web shell and installable-browser behavior; no supported native packaging contract | Defer. Consider a thin package only when a real app has a phone capability the web app cannot provide. |
| Feedback and evaluation | Studio regressions plus `docs/agent_improvement_plan.md` (#239, incorporating #240) | Feed observed corrections into #239's reviewed evaluation lifecycle. Do not create a factory-specific benchmark or collect production trials here. |

## Relationship to nearby work

- **#236 — multi-user readiness:** owns the reusable identity, ownership, explicit sharing and tenant-isolation
  boundary. This roadmap consumes that contract; it does not build another auth or tenancy layer.
- **#239 — evidence-driven agent improvement:** owns correction-to-evaluation, replay, scorecards and release gates.
  App work may contribute sanitized adapters and deterministic outcome checks after real corrections occur.
- **#240:** is already consolidated into #239. Factory feedback must use that lifecycle instead of creating a second
  evaluation platform.

## Phased adoption during real app work

These are maturity stages, not queued projects. A stage advances only inside an approved real-app report whose work
needs it. No stage authorizes the next one or creates a standalone App Factory build.

1. **`observe` — inventory repetition.** In the next real app, link the files and decisions used for shell, identity,
   store, connector, permissions, tests and release. Record repeated mechanical steps and keep app-specific choices
   separate. Acceptance: the app ships normally and the report identifies evidence for each claimed repetition.
2. **`extract` — share one proven contract.** After the same step appears in two real apps, move the smallest stable
   portion into a shared helper, component, validator or documented template. Another app must be able to use it with
   one import, manifest entry or documented command. Acceptance: both consumers pass regression and isolation tests;
   either can be changed without importing the other's folder.
3. **`scaffold` — generate only deterministic structure.** If repeated setup remains costly, add an idempotent,
   dry-run-first scaffold for app folder, manifest, route/router stub, template, store/test skeleton and connector
   stub. It must show its file plan, refuse collisions, make no registry/permission/deploy decision, and leave a
   reviewable diff. Acceptance is a real app's normal test suite, not a synthetic speed benchmark.
4. **`validate` — enforce cross-cutting contracts.** Add machine checks only for stable rules: manifest schema,
   route ownership, store initialization, owner-scoped reads and writes, connector scope declarations, UI rules,
   regression disposition, preview readiness and rollback metadata. Acceptance: a fixture proves each check fails
   closed and existing apps remain compatible.
5. **`package_if_needed` — preserve explicit deployment boundaries.** For a real standalone or mobile need, reuse
   signed service calls and the existing release controls, document separate identity/data/rollback ownership, and
   add only the packaging demanded by that app. Acceptance includes private preview, permission and isolation tests,
   a rollback drill, and no public release without a separate approval.
6. **`learn` — turn observed corrections into reviewed evaluations.** Send eligible, sanitized real-app corrections
   through #239. Track human interventions and regressions already recorded by Studio; do not claim factory speed,
   quality, reuse or cost improvements without comparable observed evidence and exact denominators.

## Gap rule and stop rules

Do not file implementation work from this roadmap alone. During a real app build, search open reports and the
repository first. A new report is justified only by a reproduced gap, names the real consumer and owning adoption
stage, stays within normal review, and does not interrupt higher-priority work.

Stop automation when a requested choice affects appearance, saved data, identity, sharing, permissions, spending,
external communication, deletion, production access or release scope. Stop and keep the manual path when a proposed
abstraction has only one consumer, hides ownership, crosses app boundaries, weakens regression/security coverage,
needs a synthetic pilot to justify itself, or costs more to understand than the repeated work it replaces.

This roadmap is complete as a design artifact. Its only continuation is opportunistic evidence attached to future
real-app reports; Studio #241 should not remain as a standing implementation queue.
