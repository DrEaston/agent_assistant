# What Dieter is for

**Dieter is Curtis's own assistant: one place where his projects, plans, training, kitchen and memory live, so any
AI (Claude, ChatGPT, Codex, or one day a model of his own) can pick up where the last one left off, while he stays
in charge of what it knows and does.**

Draft, Dec 7, 2026, for Curtis to edit. When a new idea comes in (from him, Claude, ChatGPT or a Studio report),
check it against this page first. If it doesn't fit, say so, and either change the idea or change this page on
purpose. Don't let it drift.

## Who it's for

- **Now:** Curtis, plus the people he invites into one app (the household in Kitchen, a coach and athletes in Trainer).
- **Not yet:** anyone else running their own Dieter. The groundwork (memory kept per person, the invented second
  user "Robin") stays, but onboarding other people isn't a goal until he decides it is
  (`docs/personal_ai_framework_plan.md` lists what that would take).

## What it does

1. **Remembers.** Memory notes, the Logbook (checked facts), and Media (pictures). They're his: private levels are
   enforced by Dieter, not by the model, and he can see, correct, export and delete them.
2. **Keeps work moving.** Projects, to-dos, the homepage list of what's due, Studio and Always on, so work carries
   on between conversations and between AIs, and only stops when it needs him.
3. **Runs daily life.** Kitchen (recipes, meal plan, shopping) and Trainer (runs, speed, coach) are the apps he
   uses. A new app earns its place by being used every week.
4. **Builds itself.** Claude and Codex change Dieter's code through Studio, in small pull requests. Anything that
   changes how Dieter builds itself waits for his OK.

## Principles

- **Any model.** Nothing important depends on one AI company. Memory and state live in Dieter, not in a chat
  history, and swapping the model is a setting.
- **He stays in charge.** AIs propose; anything that spends money, deletes data, changes how a page looks or
  changes the build system waits for him. Questions to him stand alone: what's going on, why, and what each
  answer leads to.
- **Small apps, shared core.** Pieces more than one app needs go in `core/`. An app stays in its own folder.
- **Collect the data now, do the research later.** Log decisions, corrections and outcomes with where they came
  from, so a Dieter-owned memory or planning model can learn from them one day (Studio #81–#84). Training those
  models is long-term research for later; his research time now goes elsewhere.
- **Finish or retire.** Archive what's done (Thanksgiving 2026), park what's dormant, and delete dead code rather
  than letting it pile up.

## Not now

- A public launch, or other people's own Dieters.
- General model training and production routing changes. The narrow exception for training is
  [Kiwi's offline tool-routing study](local_model_plan.md#kiwi-studio-123), subject to Studio's resource checks.
- New apps that aren't used weekly. Music is dormant: keep it or remove it, his call.

## A one-line description for other people

"Dieter is my personal assistant: an app that holds my projects, plans, training and memory, so whichever AI I'm
talking to (Claude, ChatGPT or another) knows the context and can do real work, with me approving what matters."
