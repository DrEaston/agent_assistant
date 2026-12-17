# Kitchen taste: personal ranking and adaptation (Studio #263)

Phase 1, built in `apps/kitchen/taste.py` and exposed as Kitchen connector tools (no new page, so no appearance change).
No model is called: every score is arithmetic over one cook's own data, so nothing crosses accounts or into a prompt.

- **Explicit facts** (`kitchen_set_taste`): ingredient like / dislike / exclude (hard), cuisine like / dislike,
  equipment, household size. Forgetting one deletes it. Hard exclusions are never traded off against a score and are
  never inferred. Matching is on recipe text, so Dieter says it cannot confirm allergy safety.
- **Feedback** (`kitchen_record_cook_feedback`): cooked, 1-5 rating, a change note, only for a recipe the cook can view.
  Existing favorites are the explicit pin.
- **Ranking** (`kitchen_recommend_recipes`): `MODEL` ("taste-v1") weights rating, repeat successful cooks, favorite,
  ingredient taste, cuisine and context (time, equipment, servings, parsed from recipe text; unknown stays neutral).
  Ratings decay with a 180-day half-life and are shrunk toward neutral with `sum / (evidence + 3)`, so one rating counts
  far less than ten. Each result lists components (value, weight, contribution, explicit or inferred).
- **Inferred** ingredient tastes need 3+ rated recipes, count half, are labelled inferred, and an explicit
  preference replaces them.
- **Adaptation** (`kitchen_adapt_recipe_preview`, `kitchen_save_adapted_variation`): a preview changes nothing; saving
  needs `confirmed=true` and makes a private variation owned by the cook, attributed to the original author.

Phase 2 (meal plans using time, budget, servings and equipment, with feedback loops) is not built; budget has no data yet.
Rating weights are tuned by hand; change `MODEL` and bump its version to retune.
