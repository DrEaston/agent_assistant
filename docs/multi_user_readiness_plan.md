# Multi-user readiness and cross-app permission gate

Studio #142 prepares the existing account model for invited Kitchen and Trainer pilot users. It does not replace
sessions, create a second authentication system, or open public registration.

## Phases

1. **Inventory the boundaries.** Trace the existing session context through web requests, connector calls and
   background work; identify the owner columns and intentional sharing rules for Assistant, Memory, Kitchen and
   Trainer.
2. **Build the regression gate.** Use synthetic users to exercise session lookup, private object IDs, explicit
   shares, edit permissions, revocation, Trainer activities and coach grants. Keep the existing end-to-end Memory
   flow as the connector and encrypted-memory proof.
3. **Close verified gaps.** Add ownership predicates to mutations that previously trusted an object ID after the
   corresponding read path had already become user-scoped. Put the same owner checks in data-layer share helpers so
   routes, connector tools and background callers get one fail-closed rule.
4. **Verify compatibility.** Run the new Studio regression test and the full test suite. Existing single-user calls
   continue to use `current_user_id`; shared recipes remain visible according to their existing visibility setting,
   while private recipes and per-user favorites remain isolated.

## Readiness result

The reusable boundary remains `database.set_current_user_id`: web middleware, connector authentication and jobs set
it before calling shared stores. Another app should use that context plus an owner column, and should expose a
different user's row only through an explicit share/grant table checked by both read and mutation methods.

The audit found and closes two classes of defect: recipe edit helpers and Trainer session mutations accepted a raw
object ID without repeating the ownership check; project/recipe share helpers relied only on route-level checks.
Regression coverage now makes those boundaries, edit-only shares, share revocation, and coach-grant revocation a CI
gate. No real invitations, account changes, data deletion, visual changes, or new infrastructure are included.
