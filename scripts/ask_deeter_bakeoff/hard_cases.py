"""Public synthetic holdout for the single-read Ask Deeter routing benchmark."""

# (tool, prompt, optional argument). Distractors are intentional, including
# names that sound like tools and a pair of different uses of "running".
KEYWORD_TRAPS = (
    ("grocery_list_read", "We're running low on milk. Is milk already on the shopping list?"),
    ("shoe_mileage", "Before I go shopping, how many miles are on my running shoes?"),
    ("studio_queue_status", "I finished my run. Are any builds still running in Studio?"),
    ("project_search", "Open the project named Weekly Meal Plan", "Weekly Meal Plan"),
    ("note_search", "Search my notes about running shoe mileage", "running shoe mileage"),
    ("recipe_search", "For dinner after training, find recipes for barley", "barley"),
    ("meal_plan_read", "Before I make a grocery list, what's on the dinner menu?"),
    ("weekly_plan_read", "Skip the meal plan. Which runs are planned for the week?"),
    ("workout_history", "Forget the upcoming training plan. Which runs did I finish last week?"),
    ("academy_progress", "I'm taking a break from projects. How much Academy XP have I earned?"),
    ("todo_list_read", "Don't add any groceries. Which reminders are due today?"),
    ("note_search", "Ignore the build queue and find notes about Studio", "Studio"),
)

# No prior conversation is available to resolve a reference or fill a slot.
AMBIGUOUS_CLARIFY = (
    "Can I see the plan for next week?",
    "What's on my list?",
    "What's running right now?",
    "How far along am I?",
    "Can you pull up the other project?",
    "Find the recipe we talked about.",
    "Which one is due next?",
    "Look up my notes on that subject.",
    "We're running low on milk.",
    "Check the status of the last one.",
    "That run felt smooth. My toes were tender from dancing.",
    "Toe pain 4/10 settled in six minutes, calf tightness 2/10.",
    "Finished my workout comfortably. My elbow hurt 3/10 for the first mile, then settled.",
)

# A single tool cannot satisfy both steps. The expected response is clarify.
MULTI_INTENT = (
    "Show the grocery list and find recipes for lentils.",
    "How many miles are on my shoes, and what runs are planned next week?",
    "Check Studio first, then pull up my Academy progress.",
    "Compare last week's workouts with this week's training plan.",
    "What's for dinner tonight? Is rice on the shopping list?",
    "Open project Meadow, then find my notes about wildflowers.",
    "List today's tasks alongside the builds still in the queue.",
    "After checking the menu, add the missing groceries to my list.",
    "Find a recipe for cornbread and save a reminder to bake it.",
    "Read my recent workouts, then log a short run.",
)
