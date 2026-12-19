# Studio held-item triage plan

Studio Now gets one owner-only triage flow for reports outside the active order.

1. **Deterministic review.** Build proposals locally from report status, dependencies, execution requirements, and recent history. Loading the page never calls a model and never changes a report.
2. **Explicit AI review.** An owner-only button sends only the held reports' operational fields and recent Studio notes through the shared structured-AI provider. Its strict action list is displayed as additional, unchecked advice; it cannot apply anything.
3. **Checked apply.** Revalidate every selected report and action, record a triage note, and use Studio's existing status, ordering, and `start_report` paths. Queueing removes only dependencies already Done or Watching, so approval, spending, pause, capacity, and provider gates remain in force.

The triage page uses the shared shell and components. No controls are added to individual rows on Now.
