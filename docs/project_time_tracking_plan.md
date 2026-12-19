# Project time tracking plan

Studio #295 adds lightweight time budgeting to the existing Assistant projects instead of creating a new app. The
storage and rollup helper lives in `apps/assistant/` so the page and connector use the same calculations; another
Assistant surface can reuse it by constructing `TimeStore(db)`.

## Phases

1. **foundation** — Add optional action estimates, append-only user-scoped time logs, validation, and tested rollups.
2. **project-ui** — Put quick estimate/log controls and the remaining/logged/calibration summary on project actions.
3. **board-connector** — Add compact Board totals and backward-compatible connector input/output fields.
4. **diligence-hook** — Support diligence-linked logs and expose average time per completed memo when the diligence
   feature exists. Until its schema lands, the nullable diligence key is deliberately stored without a foreign key.

The timer is browser-local and only submits a log when Stop is tapped. Calibration uses completed actions that have
both an estimate and logged time, and remains hidden until there are at least two such actions.
