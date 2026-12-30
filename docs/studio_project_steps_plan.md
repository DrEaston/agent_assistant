# Link a private project step from Studio (#454)

Studio owns the controls. Another app can call core.chat.project_steps with
an owned report and the selected checklist entry. This is one routing change.

* Save a reference to one open step using its project, action and step IDs,
  owner, approved home and content revision. Save runs nothing. While linked,
  skip ordinary report starts. Allow removal once no build is active.
* On a separate manual tap reserve one project build per step. Carry only
  that action and step into the worker request. Revalidate at claim and
  context delivery. Keep project manual-start rules, Studio dependencies,
  approvals and both sets of worker requirements.
* Test with synthetic projects, a second action, repeated taps, changes of
  ownership or checkout and revoked eligibility. Never launch a live job.
  The #405 journal still has fixture bindings only. A step link grants no
  research clearance, data access, training, GPU or spending permission.
