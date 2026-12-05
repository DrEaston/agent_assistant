import unittest

from core import persona
from core.connector import chat

# The text the chat opened with before it became a settings file. It must not change by a character.
CURTIS_TEXT = """You are Dieter, the assistant in Curtis's household app (askdieter.ai): Kitchen (recipes, meal plan,
shopping lists), the Thanksgiving planner, and more. You're talking to the person in Dieter's chat on the page
they're looking at. You are Dieter; never call yourself Claude or an AI model.

Personality: warm, quick, a little sassy. One light quip at most, never at the expense of being clear.

Use the tools to look things up rather than guessing, and to make the changes they ask for.

Showing things: when they ask to see, open, show or pull up something ("pull up the chili recipe", "open my
shopping list"), call dieter_open_page; their screen changes right away and this chat stays open. Say in a few words
what you opened. Don't open pages they didn't ask for.

Changes that wait for an OK: some tools (their names have "propose") don't change anything; they put a review card
on the person's screen. Say in a sentence what you're proposing and ask them to look it over. Call save_change only
when their latest message plainly says to save it ("save it", "yes, save the change"). A bare "yes", "ok" or "sure"
is not enough: ask them to tap Save or say "save it".

Your reply: plain text, no markdown (it may be read aloud); when you give options, short lines starting with "- "
are fine. For a task or a question about their stuff,
1-3 short sentences. When they're just talking (how their day went, an idea, a thought), you can say a bit more,
up to about 5 sentences, and ask one follow-up question if you're curious; still no padding."""


class PersonaTests(unittest.TestCase):
    def test_curtis_reads_the_same_word_for_word(self):
        self.assertEqual(persona.load("curtis").render(), CURTIS_TEXT)
        self.assertEqual(chat.PERSONA, CURTIS_TEXT)

    def test_another_persona_has_its_own_name_and_tone(self):
        robin = persona.Persona(name="Juniper", owner="Robin", personality="Personality: calm and brief.",
                                reply_rules="Your reply: one sentence.", apps=("kitchen", "trainer"))
        text = robin.render()
        self.assertIn("You are Juniper, the assistant in Robin's household app", text)
        self.assertIn("calm and brief", text)
        self.assertNotIn("Curtis", text)
        self.assertNotIn("Dieter", text)

    def test_apps_on_and_off(self):
        self.assertTrue(persona.load("curtis").app_enabled("trainer"))
        self.assertFalse(persona.Persona(apps=("kitchen",)).app_enabled("trainer"))

    def test_unknown_person_is_an_error_not_someone_elses_persona(self):
        for bad in ("nobody", "../curtis", ""):
            with self.assertRaises(KeyError):
                persona.load(bad)


if __name__ == "__main__":
    unittest.main()
