# Today personal command center

Studio #329. Today becomes Curtis's single personal starting point for learning and projects while retaining its
existing daily-life essentials. Studio's Morning Review remains a separate developer-operations page.

## Boundaries

- Read only canonical Assistant projects/actions/ownership and Academy campaigns/quests/mastery; do not copy tasks.
- Opening Today performs no model call and creates no lesson, notification, or project action.
- Only reviewed, accepted Academy quests are presented as ready. Missing material is labelled as unavailable.
- Separate Curtis-actionable work from agent-owned and blocked work. Agent work does not become a personal task.
- Keep Kitchen, Trainer, For you, Chat, and the explicit Studio link.

## Mobile layout

The first card is **Your next move**: at most one ready Academy quest, followed by a short set of user-actionable
project steps. Each row links directly to the canonical quest, action, or project. Academy rows show real mastery,
XP, and duration only when stored. Empty states explain whether learning or project work must be prepared first.
The existing operational Morning Review stays a compact linked card below this personal section.

## Phases

1. **Plan and data contract** (`plan`): agree on the source, ownership, ordering, empty-state, and no-paid-call rules.
2. **Personal priorities** (`priorities`): shape ready Academy quests and Assistant actions into deterministic choices.
3. **Today experience** (`today`): render the approved mobile-first sections while preserving daily essentials.
4. **Regression coverage** (`tests`): cover ordering, ownership, direct links, empty states, mastery, and separation from
   Morning Review.

Another app can reuse the pure `personal_priorities` helper by passing Academy campaign and Assistant panel records;
it does not depend on page rendering or trigger writes.
