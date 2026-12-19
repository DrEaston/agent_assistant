# Morning Review plan (Studio #293)

The Morning Review is a read-only summary of Dieter's existing Studio and build records, plus one additive table
that remembers which product-state prompts Curtis checked. It does not call GitHub, GCP, or an AI while rendering.

1. **morning-data** — shape pending decisions, last-24-hour build results, product check-ins, and pulse data.
2. **morning-view** — add the admin-only Studio route, grouped mobile view, and persistent Checked action.
3. **today-entry** — show a compact Today card only while a decision or overnight change exists.
4. **verification** — cover grouping, empty state, persistence, route security, and design rules.

Another app can reuse the data by calling `StudioStore.morning_review(user_id)` and rendering the returned plain
dictionary without importing Studio templates.
