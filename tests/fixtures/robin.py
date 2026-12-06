"""Robin: a made-up second person for tests (Studio #55, step 3). Not a real account; never on the live site.

Everything here is invented. Robin has their own assistant name and tone, two apps on, and 40 memory notes.
"""

PERSONA = {
    "name": "Juniper",
    "owner": "Robin",
    "personality": "Personality: calm, brief and dry. No jokes.",
    "reply_rules": "Your reply: one or two plain sentences, no markdown.",
    "apps": ["kitchen", "trainer"],
}

# (kind, text, level)
NOTES = [
    ("about", "Robin keeps bees on a rooftop", "standard"),
    ("about", "Robin is vegetarian and dislikes cilantro", "standard"),
    ("about", "Robin lives in a fourth-floor flat with a small oven", "standard"),
    ("about", "Robin prefers metric units", "standard"),
    ("about", "Robin's sister Wren visits every autumn", "standard"),
    ("about", "Robin reads on the tram before work", "standard"),
    ("about", "Robin is learning to play the cello", "standard"),
    ("about", "Robin grows chillies on the balcony", "standard"),
    ("about", "Robin runs on Tuesday and Thursday mornings", "standard"),
    ("about", "Robin's favourite breakfast is plum porridge", "standard"),
    ("about", "Robin is allergic to walnuts", "private"),
    ("about", "Robin sees a physiotherapist for a sore ankle", "private"),
    ("about", "Robin's spare key is under the blue flowerpot", "restricted"),
    ("about", "Robin's therapist is called Dr Marlow", "restricted"),
    ("ongoing", "Training for a 10 km race in March", "standard"),
    ("ongoing", "Planning a lentil soup week", "standard"),
    ("ongoing", "Saving up for a new cello bow", "standard"),
    ("ongoing", "Repainting the hallway pale green", "standard"),
    ("ongoing", "Building a seed-swap list with neighbours", "standard"),
    ("ongoing", "Trying a sourdough starter named Biscuit", "standard"),
    ("ongoing", "Long run this week is 12 km on Saturday", "standard"),
    ("ongoing", "Looking for a cheaper electricity plan", "private"),
    ("moment", "Made apricot jam with Wren in July", "standard"),
    ("moment", "Cooked a mushroom barley stew that went well", "standard"),
    ("moment", "Ran a 5 km personal best on a rainy morning", "standard"),
    ("moment", "Harvested the first honey of the season", "standard"),
    ("moment", "Tried a pumpkin curry and found it too sweet", "standard"),
    ("moment", "Went to a cello recital at the town hall", "standard"),
    ("moment", "Swapped tomato seedlings with a neighbour", "standard"),
    ("moment", "Baked rye bread for the street picnic", "standard"),
    ("moment", "Skipped a run because of a blister", "standard"),
    ("moment", "Cooked a big batch of chickpea stew for the week", "standard"),
    ("moment", "Fixed the bicycle brake on a Sunday", "standard"),
    ("moment", "Tried oat milk in coffee and disliked it", "standard"),
    ("moment", "Found a good fennel and orange salad", "standard"),
    ("moment", "Walked the river path for two hours", "standard"),
    ("moment", "Met a beekeeper at the market", "standard"),
    ("moment", "Roasted beetroot with thyme", "standard"),
    ("moment", "Had a tooth checked and it was fine", "private"),
    ("moment", "Watched the autumn meteor shower from the roof", "standard"),
]
